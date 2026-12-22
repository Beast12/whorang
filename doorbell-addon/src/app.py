"""Main FastAPI application for the WhoRang doorbell addon."""

import asyncio
import json
import os
import socket
from datetime import datetime
from typing import Any, List, Optional

import requests
import structlog
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import BaseHTTPMiddleware

from .config import settings
from .database import db
from .face_recognition_service import (
    face_recognition_service,
    is_usable_face,
    load_embedding,
    pick_best_face,
    pick_face_for_person,
    serialize_embedding,
)
from .ha_camera import ha_camera_manager
from .ha_integration import ha_integration
from .ha_trigger import trigger_listener
from .ring_pipeline import reserve_ring_slot, reset_ring_debounce, run_ring_pipeline
from .utils import (
    HomeAssistantAPI,
    classify_notify_service,
    create_placeholder_image,
    ensure_directories,
    get_storage_usage,
    notification_manager,
    sanitize_filename,
)

logger = structlog.get_logger()


class IngressAuthMiddleware(BaseHTTPMiddleware):
    """Middleware to handle Home Assistant ingress authentication."""

    async def dispatch(self, request: Request, call_next):
        api_docs_paths = (
            "/api/docs",
            "/api/redoc",
            "/api/openapi.json",
            "/docs",
            "/redoc",
            "/openapi.json",
        )
        if (
            request.url.path.startswith(api_docs_paths)
            or request.url.path in api_docs_paths
        ):
            return await call_next(request)

        headers = dict(request.headers)
        ingress_headers = {
            k: v
            for k, v in headers.items()
            if "ingress" in k.lower() or "x-" in k.lower()
        }
        if ingress_headers:
            logger.debug("Ingress headers received", headers=ingress_headers)

        has_ingress_session = (
            "x-ingress-path" in headers
            or "x-hassio-key" in headers
            or "authorization" in headers
            or request.url.path.startswith("/api/hassio_ingress/")
        )

        response = await call_next(request)

        if has_ingress_session:
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Allow-Methods"] = (
                "GET, POST, PUT, DELETE, OPTIONS"
            )
            response.headers["Access-Control-Allow-Headers"] = "*"
            response.headers["Access-Control-Allow-Credentials"] = "true"

        return response


app = FastAPI(
    title="WhoRang Doorbell API",
    description="Doorbell event history with image capture and weather integration.",
    version=settings.app_version,
    docs_url=None,
    redoc_url=None,
    openapi_url="/openapi.json",
)

app.add_middleware(IngressAuthMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="/app/web/static"), name="static")
templates = Jinja2Templates(directory="/app/web/templates")
templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else []


async def _sensor_refresh_loop():
    """Periodically re-push all HA sensor states so they survive HA restarts."""
    while True:
        await asyncio.sleep(300)  # every 5 minutes
        try:
            await ha_integration.update_sensors()
        except Exception as e:
            logger.warning("Periodic sensor refresh failed", error=str(e))


@app.on_event("startup")
async def startup_event():
    """Initialize the application on startup."""
    logger.info("Starting WhoRang doorbell addon", version=settings.app_version)
    ensure_directories()
    reset_ring_debounce()
    await ha_integration.initialize()
    trigger_listener.start()
    asyncio.create_task(_sensor_refresh_loop())
    if settings.face_recognition_enabled:
        asyncio.create_task(face_recognition_service.initialize())
    logger.info("WhoRang addon ready - waiting for doorbell ring events")


@app.on_event("shutdown")
async def shutdown_event():
    """Clean up on shutdown."""
    logger.info("Shutting down WhoRang doorbell addon")
    await trigger_listener.stop()
    db.cleanup_old_events()


# ── Web pages ────────────────────────────────────────────────────────────────


def _integration_status() -> dict:
    """Build a JSON-serialisable integration/setup status snapshot."""
    camera_configured = settings.camera_configured
    trigger_configured = bool(settings.trigger_entity)
    return {
        "supervisor_token_available": bool(settings.supervisor_token or settings.hassio_token),
        "ha_token_available": bool(settings.ha_token),
        "camera_configured": camera_configured,
        "trigger_configured": trigger_configured,
        "trigger_entity": settings.trigger_entity,
        "auto_trigger_enabled": settings.auto_trigger_enabled,
        "trigger_listener": trigger_listener.status(),
        "public_image_configured": bool(settings.public_image_path),
        "suggested_public_image_path": settings.suggested_public_image_path,
        "notifications_configured": bool(
            settings.ha_notify_services or settings.notification_webhook
        ),
        "ai_description_configured": bool(
            settings.llmvision_enabled
            and settings.llmvision_provider
            and settings.public_image_path
        ),
        "setup_ready": camera_configured and trigger_configured,
    }


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    """Main dashboard page."""
    recent_events = db.get_doorbell_events(limit=10)
    storage_info = get_storage_usage()
    setup_status = _integration_status()
    show_setup = not recent_events or not setup_status["camera_configured"]

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "recent_events": recent_events,
            "storage_info": storage_info,
            "settings": settings,
            "setup_status": setup_status,
            "show_setup": show_setup,
        },
    )


@app.get("/gallery", response_class=HTMLResponse)
async def gallery(request: Request):
    """Image gallery page."""
    events = db.get_doorbell_events(limit=100)

    return templates.TemplateResponse(
        request,
        "gallery.html",
        {
            "events": events,
            "settings": settings,
        },
    )


@app.get("/persons", response_class=HTMLResponse)
async def persons_page(request: Request):
    """Known persons page."""
    persons = db.get_persons()
    return templates.TemplateResponse(
        request,
        "persons.html",
        {"persons": persons, "settings": settings},
    )


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    """Settings page."""
    storage_info = get_storage_usage()

    return templates.TemplateResponse(
        request,
        "settings.html",
        {"settings": settings, "storage_info": storage_info},
    )


@app.api_route(
    "/docs",
    methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    response_class=HTMLResponse,
)
async def api_documentation():
    """API documentation page."""
    return HTMLResponse(
        """<!DOCTYPE html>
<html>
<head>
    <title>WhoRang API Documentation</title>
    <style>
        body { font-family: Arial, sans-serif; margin: 40px; background: #f5f5f5; }
        .container { max-width: 1000px; margin: 0 auto; background: white; padding: 30px;
                     border-radius: 8px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); }
        h1 { color: #2c3e50; border-bottom: 3px solid #3498db; padding-bottom: 10px; }
        h2 { color: #34495e; margin-top: 30px; }
        .endpoint { background: #ecf0f1; padding: 15px; margin: 10px 0; border-radius: 5px;
                    border-left: 4px solid #3498db; }
        .method { display: inline-block; padding: 4px 8px; border-radius: 3px; color: white;
                  font-weight: bold; margin-right: 10px; }
        .get { background: #27ae60; }
        .post { background: #e74c3c; }
        code { background: #f8f9fa; padding: 2px 6px; border-radius: 3px; }
        .description { margin-top: 8px; color: #7f8c8d; }
    </style>
</head>
<body>
<div class="container">
    <h1>🚪 WhoRang Doorbell API</h1>

    <h2>System</h2>
    <div class="endpoint">
        <span class="method get">GET</span><code>/health</code>
        <div class="description">Health check</div>
    </div>
    <div class="endpoint">
        <span class="method get">GET</span><code>/api/stats</code>
        <div class="description">System statistics</div>
    </div>

    <h2>Events</h2>
    <div class="endpoint">
        <span class="method get">GET</span><code>/api/events?limit=50&amp;offset=0</code>
        <div class="description">Get doorbell events with pagination</div>
    </div>
    <div class="endpoint">
        <span class="method post">POST</span><code>/api/doorbell/ring</code>
        <div class="description">Trigger doorbell ring — captures image, records event. Form: ai_message (optional)</div>
    </div>
    <div class="endpoint">
        <span class="method post">POST</span><code>/api/events/{event_id}/comment</code>
        <div class="description">Add or update comment on an event. Form: comment</div>
    </div>
    <div class="endpoint">
        <span class="method post">POST</span><code>/api/events/delete</code>
        <div class="description">Delete events. Form: event_ids (comma-separated)</div>
    </div>

    <h2>Settings &amp; Camera</h2>
    <div class="endpoint">
        <span class="method get">GET</span><code>/api/settings</code>
        <div class="description">Get current settings</div>
    </div>
    <div class="endpoint">
        <span class="method post">POST</span><code>/api/settings</code>
        <div class="description">Update settings (JSON body)</div>
    </div>
    <div class="endpoint">
        <span class="method get">GET</span><code>/api/cameras</code>
        <div class="description">List available HA camera entities</div>
    </div>
    <div class="endpoint">
        <span class="method post">POST</span><code>/api/camera/test</code>
        <div class="description">Test camera connection. JSON: {source, value}</div>
    </div>
    <div class="endpoint">
        <span class="method get">GET</span><code>/api/weather-entities</code>
        <div class="description">List available HA weather entities</div>
    </div>
    <div class="endpoint">
        <span class="method get">GET</span><code>/api/images/{image_name}</code>
        <div class="description">Serve event image files</div>
    </div>
</div>
</body>
</html>"""
    )


# ── System ────────────────────────────────────────────────────────────────────


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "version": settings.app_version,
        "timestamp": datetime.now().isoformat(),
    }


@app.options("/{full_path:path}")
async def options_handler(request: Request, full_path: str):
    """Handle OPTIONS preflight requests for CORS."""
    return {"message": "OK"}


@app.get("/api/stats")
async def get_statistics():
    """Get system statistics."""
    try:
        total_events, storage_info = await asyncio.gather(
            asyncio.to_thread(db.get_event_count),
            asyncio.to_thread(get_storage_usage),
        )
        return {
            "total_events": total_events,
            "storage_usage": storage_info,
        }
    except Exception as e:
        logger.error("Error getting statistics", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ── Events ────────────────────────────────────────────────────────────────────


@app.get("/api/events")
async def get_events(limit: int = 50, offset: int = 0):
    """Get doorbell events with pagination."""
    try:
        events = db.get_doorbell_events(limit=limit, offset=offset)

        events_data = [
            {
                "id": e.id,
                "timestamp": e.timestamp.isoformat(),
                "image_path": e.image_path,
                "ai_message": e.ai_message,
                "weather_condition": e.weather_condition,
                "weather_temperature": e.weather_temperature,
                "weather_humidity": e.weather_humidity,
                "faces_detected": e.faces_detected,
                "face_data": json.loads(e.face_data) if e.face_data else [],
            }
            for e in events
        ]

        return {"events": events_data}

    except Exception as e:
        logger.error("Error getting events", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/doorbell/ring")
async def doorbell_ring(
    ai_message: Optional[str] = Form(None),
    image_path: Optional[str] = Form(None),
):
    """Handle a doorbell ring event — capture image, run pipeline, return result."""
    allowed, elapsed = reserve_ring_slot()
    if not allowed:
        logger.info("Ring debounced — too soon after last ring", elapsed_secs=elapsed)
        return {"success": True, "message": "Debounced — ring already processed", "debounced": True}
    logger.info("Doorbell ring event received", ai_message=ai_message)
    try:
        result = await run_ring_pipeline(image_path=image_path, ai_message=ai_message)
        return {
            "success": True,
            "message": "Doorbell ring processed",
            "timestamp": datetime.now().isoformat(),
            "event_id": result["event_id"],
            "ai_message": result["ai_message"],
            "ai_title": result["ai_title"],
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error processing doorbell ring", error=str(e))
        raise HTTPException(status_code=500, detail=f"Doorbell processing failed: {str(e)}")


@app.post("/api/events/{event_id}/comment")
async def update_event_comment(event_id: int, comment: Optional[str] = Form(None)):
    """Add or update a comment on a doorbell event."""
    try:
        event = db.get_doorbell_event(event_id)
        if not event:
            raise HTTPException(status_code=404, detail="Event not found")

        db.update_event_comment(event_id, comment)
        return {"message": "Comment updated", "event_id": event_id, "comment": comment}

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error updating event comment", event_id=event_id, error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/events/delete")
async def delete_events(event_ids: str = Form(...)):
    """Delete multiple events by their IDs."""
    try:
        ids = [int(id.strip()) for id in event_ids.split(",") if id.strip()]

        if not ids:
            raise HTTPException(status_code=400, detail="No event IDs provided")

        deleted_count = db.delete_events(ids)

        return {
            "message": f"Successfully deleted {deleted_count} event(s)",
            "deleted_count": deleted_count,
        }

    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid event ID format")
    except Exception as e:
        logger.error("Error deleting events", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ── Images ────────────────────────────────────────────────────────────────────


@app.get("/api/images/{image_name}")
async def get_image(image_name: str):
    """Serve image files."""
    try:
        image_name = sanitize_filename(image_name)
        image_path = os.path.join(settings.images_path, image_name)

        if os.path.isfile(image_path):
            return FileResponse(image_path)

        placeholder_path = create_placeholder_image(image_name)
        if placeholder_path:
            return FileResponse(placeholder_path)

        raise HTTPException(status_code=404, detail="Image not found")

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error serving image", image_name=image_name, error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ── Settings ──────────────────────────────────────────────────────────────────


@app.get("/api/settings")
async def get_settings():
    """Get current addon configuration settings."""
    return {
        "camera_url": settings.camera_url,
        "camera_entity": settings.camera_entity,
        "storage_path": settings.storage_path,
        "retention_days": settings.retention_days,
        "notification_webhook": settings.notification_webhook,
        "weather_entity": settings.weather_entity,
        "ha_access_token": settings.ha_access_token,
        "app_version": settings.app_version,
        "llmvision_enabled": settings.llmvision_enabled,
        "llmvision_provider": settings.llmvision_provider,
        "llmvision_prompt": settings.llmvision_prompt,
        "llmvision_max_tokens": settings.llmvision_max_tokens,
        "default_message": settings.default_message,
        "ha_notify_services": settings.ha_notify_services,
        "include_visitor_in_notifications": settings.include_visitor_in_notifications,
        "public_image_path": settings.public_image_path,
        "suggested_public_image_path": settings.suggested_public_image_path,
        "trigger_entity": settings.trigger_entity,
        "auto_trigger_enabled": settings.auto_trigger_enabled,
        "face_recognition_enabled": settings.face_recognition_enabled,
        "face_recognition_model": settings.face_recognition_model,
        "face_recognition_threshold": settings.face_recognition_threshold,
        "ha_token_available": bool(settings.ha_token),
        # Container hostname (e.g. "a48cb117-whorang") — the address HA Core uses
        # to reach this add-on. Used by the Trigger Helper to build the
        # rest_command URL; "localhost" would point at HA Core, not the add-on.
        "addon_hostname": socket.gethostname(),
    }


@app.post("/api/settings")
async def update_settings(request: Request):
    """Update addon configuration settings."""
    try:
        data = await request.json()
        trigger_settings_changed = False

        if "camera_url" in data:
            settings.camera_url = data["camera_url"]
        if "camera_entity" in data:
            settings.camera_entity = data["camera_entity"]
        if "ha_access_token" in data:
            settings.ha_access_token = data["ha_access_token"]
            trigger_settings_changed = True
        if "weather_entity" in data:
            settings.weather_entity = data["weather_entity"]
        if "notification_webhook" in data:
            settings.notification_webhook = data["notification_webhook"]
        if "retention_days" in data:
            retention_days = int(data["retention_days"])
            if 1 <= retention_days <= 365:
                settings.retention_days = retention_days
            else:
                raise ValueError("Retention days must be between 1 and 365")
        if "storage_path" in data:
            storage_path = data["storage_path"].strip()
            if storage_path:
                settings.storage_path = storage_path
            else:
                raise ValueError("Storage path cannot be empty")
        if "llmvision_enabled" in data:
            settings.llmvision_enabled = bool(data["llmvision_enabled"])
        if "llmvision_provider" in data:
            settings.llmvision_provider = data["llmvision_provider"] or None
        if "llmvision_prompt" in data:
            settings.llmvision_prompt = data["llmvision_prompt"]
        if "llmvision_max_tokens" in data:
            settings.llmvision_max_tokens = int(data["llmvision_max_tokens"])
        if "default_message" in data:
            settings.default_message = data["default_message"]
        if "ha_notify_services" in data:
            settings.ha_notify_services = list(data["ha_notify_services"])
        if "include_visitor_in_notifications" in data:
            settings.include_visitor_in_notifications = bool(data["include_visitor_in_notifications"])
        if "public_image_path" in data:
            settings.public_image_path = data["public_image_path"] or None
        if "trigger_entity" in data:
            settings.trigger_entity = data["trigger_entity"] or None
            trigger_settings_changed = True
        if "auto_trigger_enabled" in data:
            settings.auto_trigger_enabled = bool(data["auto_trigger_enabled"])
            trigger_settings_changed = True

        # If a feature that needs locally served images is being enabled and
        # the user hasn't configured a public directory yet, use the sensible
        # HA default automatically.
        enables_public_images = bool(
            data.get("llmvision_enabled")
            or data.get("ha_notify_services")
            or data.get("notification_webhook")
        )
        if (
            enables_public_images
            and "public_image_path" not in data
            and not settings.public_image_path
        ):
            settings.public_image_path = settings.suggested_public_image_path

        settings.save_to_file()
        if trigger_settings_changed:
            trigger_listener.notify_settings_changed()

        return {"success": True, "message": "Settings updated successfully"}

    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error("Error updating settings", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ── Camera ────────────────────────────────────────────────────────────────────


@app.post("/api/camera/test")
async def test_camera_connection(request: Request):
    """Test camera connection."""
    try:
        data = await request.json()
        source = data.get("source")
        value = data.get("value")

        if source == "url":
            try:
                response = requests.head(value, timeout=5)
                if response.status_code == 200:
                    return {"success": True, "message": "Camera URL is accessible"}
                else:
                    return {
                        "success": False,
                        "error": f"Camera not accessible: {response.status_code}",
                    }
            except Exception as e:
                return {"success": False, "error": str(e)}

        elif source == "entity":
            result = ha_camera_manager.test_camera_connection(value)
            return result

        else:
            return {"success": False, "error": "Invalid source type"}

    except Exception as e:
        logger.error("Error testing camera connection", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/cameras")
async def get_available_cameras():
    """Get available Home Assistant camera entities."""
    try:
        cameras = await asyncio.to_thread(ha_camera_manager.get_available_cameras)
        return {"cameras": cameras}
    except Exception as e:
        logger.error("Error getting camera entities", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ── Weather ───────────────────────────────────────────────────────────────────


@app.get("/api/weather-entities")
async def get_available_weather_entities():
    """Get available Home Assistant weather entities."""
    try:
        ha_api = HomeAssistantAPI()
        response = await ha_api._get("/states")
        if not response:
            return {"entities": []}

        weather_entities = [
            {
                "entity_id": state["entity_id"],
                "friendly_name": state.get("attributes", {}).get(
                    "friendly_name", state["entity_id"]
                ),
                "state": state.get("state"),
            }
            for state in response.json()
            if state.get("entity_id", "").startswith("weather.")
        ]
        return {"entities": weather_entities}

    except Exception as e:
        logger.error("Error getting weather entities", error=str(e))
        return {"entities": []}


@app.get("/api/settings/llmvision-providers")
async def get_llmvision_providers():
    """Fetch llmvision config entries from HA. Returns empty list on failure."""
    try:
        ha_api = HomeAssistantAPI()
        response = await ha_api._get("/config/config_entries/entry")
        if not response:
            return {"providers": []}
        providers = [
            {"id": e["entry_id"], "title": e["title"]}
            for e in response.json()
            if e.get("domain") == "llmvision"
        ]
        return {"providers": providers}
    except Exception as e:
        logger.warning("Failed to fetch llmvision providers", error=str(e))
        return {"providers": []}


@app.get("/api/settings/llmvision-schema")
async def get_llmvision_schema():
    """Return the raw llmvision service schema from HA — useful for diagnosing field name issues."""
    try:
        ha_api = HomeAssistantAPI()
        response = await ha_api._get("/services")
        if not response:
            return {"error": "Could not reach HA services API"}
        domains = {d["domain"]: d["services"] for d in response.json()}
        llmvision_svcs = domains.get("llmvision")
        if not llmvision_svcs:
            return {"error": "llmvision domain not found — is the integration installed?"}
        return {"services": llmvision_svcs}
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/settings/notify-services")
async def get_notify_services():
    """Fetch and classify notify.* services from HA. Returns empty list on failure."""
    try:
        ha_api = HomeAssistantAPI()
        response = await ha_api._get("/services")
        if not response:
            return {"services": []}
        domains = {d["domain"]: d["services"] for d in response.json()}
        notify_svcs = domains.get("notify", {})
        result = [
            {
                "name": f"notify.{name}",
                "image_capable": classify_notify_service(name) in ("image", "full"),
                "classification": classify_notify_service(name),
            }
            for name in notify_svcs
        ]
        return {"services": result}
    except Exception as e:
        logger.warning("Failed to fetch notify services", error=str(e))
        return {"services": []}


@app.get("/api/settings/binary-sensors")
async def get_binary_sensors():
    """Fetch binary_sensor.* entities from HA. Returns empty list on failure."""
    try:
        ha_api = HomeAssistantAPI()
        response = await ha_api._get("/states")
        if not response:
            return {"entities": []}
        entities = [
            {
                "entity_id": s["entity_id"],
                "friendly_name": s.get("attributes", {}).get("friendly_name", s["entity_id"]),
            }
            for s in response.json()
            if s.get("entity_id", "").startswith("binary_sensor.")
        ]
        return {"entities": entities}
    except Exception as e:
        logger.warning("Failed to fetch binary sensors", error=str(e))
        return {"entities": []}


def _looks_like_doorbell(entity_id: str, friendly_name: str) -> bool:
    haystack = f"{entity_id} {friendly_name}".lower()
    return any(
        keyword in haystack
        for keyword in ("doorbell", "door_bell", "bell", "chime", "ring")
    )


@app.get("/api/settings/trigger-entities")
async def get_trigger_entities():
    """Fetch binary_sensor.* and event.* entities suitable as doorbell triggers."""
    try:
        ha_api = HomeAssistantAPI()
        response = await ha_api._get("/states")
        if not response:
            return {"entities": []}
        entities = []
        for s in response.json():
            entity_id = s.get("entity_id", "")
            if not entity_id.startswith(("binary_sensor.", "event.")):
                continue
            friendly_name = s.get("attributes", {}).get("friendly_name", entity_id)
            entities.append(
                {
                    "entity_id": entity_id,
                    "friendly_name": friendly_name,
                    "domain": entity_id.split(".", 1)[0],
                    "state": s.get("state"),
                    "is_doorbell": _looks_like_doorbell(entity_id, friendly_name),
                }
            )
        entities.sort(
            key=lambda e: (
                not e["is_doorbell"],
                0 if e["domain"] == "binary_sensor" else 1,
                e["friendly_name"].lower(),
            )
        )
        return {"entities": entities}
    except Exception as e:
        logger.warning("Failed to fetch trigger entities", error=str(e))
        return {"entities": []}


@app.get("/api/integration/status")
async def get_integration_status():
    """Return integration/setup status for onboarding and diagnostics."""
    try:
        return _integration_status()
    except Exception as e:
        logger.error("Error getting integration status", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ── Notifications ─────────────────────────────────────────────────────────────


@app.post("/api/notifications/test")
async def test_notifications():
    """Test notification system."""
    try:
        sent = await notification_manager.notify_doorbell_ring(
            event_id=0,
            image_path="/test/image.jpg",
            ai_message="Test notification from WhoRang",
        )
        if not sent:
            raise HTTPException(
                status_code=500,
                detail="One or more test notifications failed — check the add-on logs",
            )

        return {
            "success": True,
            "message": "Test notification sent! Check your Home Assistant notifications and webhook.",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error sending test notification", error=str(e))
        raise HTTPException(
            status_code=500, detail=f"Failed to send test notification: {str(e)}"
        )


# ── Storage ───────────────────────────────────────────────────────────────────


@app.post("/api/storage/cleanup")
async def cleanup_storage():
    """Manually trigger cleanup of old data based on retention policy."""
    try:
        events_before = db.get_event_count()
        cleaned_count = db.cleanup_old_events()

        return {
            "success": True,
            "message": f"Cleanup completed! Removed {cleaned_count} old event(s).",
            "events_cleaned": cleaned_count,
            "events_before": events_before,
            "retention_days": settings.retention_days,
        }
    except Exception as e:
        logger.error("Storage cleanup failed", error=str(e))
        raise HTTPException(status_code=500, detail=f"Cleanup failed: {str(e)}")


@app.get("/api/storage/info")
async def get_storage_info_api():
    """Get current storage usage information."""
    try:
        storage_info = get_storage_usage()

        return {
            "success": True,
            "storage_path": settings.storage_path,
            "total_gb": storage_info.get("total_gb", 0),
            "used_gb": storage_info.get("used_gb", 0),
            "free_gb": storage_info.get("free_gb", 0),
            "usage_percent": storage_info.get("usage_percent", 0),
        }
    except Exception as e:
        logger.error("Failed to get storage info", error=str(e))
        raise HTTPException(
            status_code=500, detail=f"Failed to get storage info: {str(e)}"
        )


# ── Face Recognition ─────────────────────────────────────────────────────────


@app.get("/api/face-recognition/status")
async def get_face_recognition_status():
    """Get face recognition service status."""
    persons = db.get_persons()
    service_status = face_recognition_service.get_status()
    if not isinstance(service_status, dict):
        service_status = {}
    error = service_status.get("error")
    loaded_model = service_status.get("loaded_model")
    return {
        "enabled": settings.face_recognition_enabled,
        "model_loaded": face_recognition_service.is_ready(),
        "model_loading": bool(service_status.get("loading", False)),
        "model_error": error if isinstance(error, str) else None,
        "loaded_model_name": loaded_model if isinstance(loaded_model, str) else None,
        "model_name": settings.face_recognition_model,
        "person_count": len(persons),
        "threshold": settings.face_recognition_threshold,
    }


@app.get("/api/persons")
async def get_persons():
    """Get all known persons with their sample embeddings."""
    persons = db.get_persons()
    result = []
    for p in persons:
        embeddings = db.get_person_embeddings(p["id"])
        thumb_url = (
            f"api/persons/{p['id']}/thumbnail"
            if p.get("thumbnail_path")
            else None
        )
        samples = [
            {
                "id": e["id"],
                "thumbnail_path": (
                    f"api/persons/{p['id']}/samples/{e['id']}/thumbnail"
                ),
                "created_at": e["created_at"],
            }
            for e in embeddings
        ]
        result.append({
            "id": p["id"],
            "name": p["name"],
            "thumbnail_path": thumb_url,
            "sample_count": len(samples),
            "samples": samples,
        })
    return {"persons": result}


@app.get("/api/persons/{person_id}")
async def get_person(person_id: int):
    """Get a single person with their sample embeddings."""
    persons = db.get_persons()
    p = next((x for x in persons if x["id"] == person_id), None)
    if not p:
        raise HTTPException(status_code=404, detail="Person not found")
    embeddings = db.get_person_embeddings(p["id"])
    thumb_url = (
        f"api/persons/{p['id']}/thumbnail"
        if p.get("thumbnail_path")
        else None
    )
    samples = [
        {
            "id": e["id"],
            "thumbnail_path": f"api/persons/{p['id']}/samples/{e['id']}/thumbnail",
            "created_at": e["created_at"],
        }
        for e in embeddings
    ]
    return {
        "persons": [{
            "id": p["id"],
            "name": p["name"],
            "thumbnail_path": thumb_url,
            "sample_count": len(samples),
            "samples": samples,
        }]
    }


@app.post("/api/persons", status_code=201)
async def add_person(name: str = Form(...), image: UploadFile = File(...)):
    """Add a known person from an uploaded image."""
    if not settings.face_recognition_enabled:
        raise HTTPException(
            status_code=503, detail="Face recognition is not enabled"
        )
    name = name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name must not be empty")
    import tempfile
    suffix = os.path.splitext(image.filename or ".jpg")[1] or ".jpg"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await image.read())
        tmp_path = tmp.name
    try:
        person = await asyncio.to_thread(
            face_recognition_service.add_person, name, tmp_path
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error("Error adding person", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
    # Return full person shape
    embeddings = db.get_person_embeddings(person["id"])
    samples = [
        {
            "id": e["id"],
            "thumbnail_path": (
                f"api/persons/{person['id']}/samples/{e['id']}/thumbnail"
            ),
            "created_at": e["created_at"],
        }
        for e in embeddings
    ]
    return {
        "id": person["id"],
        "name": person["name"],
        "thumbnail_path": (
            f"api/persons/{person['id']}/thumbnail"
            if person.get("thumbnail_path")
            else None
        ),
        "sample_count": len(samples),
        "samples": samples,
    }


@app.patch("/api/persons/{person_id}")
async def rename_person(person_id: int, request: Request):
    """Rename a known person."""
    data = await request.json()
    name = data.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name must not be empty")
    if not db.rename_person(person_id, name):
        raise HTTPException(status_code=404, detail="Person not found")
    face_recognition_service.refresh_embeddings_cache()
    return {"id": person_id, "name": name}


@app.delete("/api/persons/{person_id}", status_code=204)
async def delete_person(person_id: int):
    """Delete a known person and all their sample thumbnails."""
    deleted = await asyncio.to_thread(
        face_recognition_service.delete_person, person_id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Person not found")


@app.get("/api/persons/{person_id}/thumbnail")
async def get_person_thumbnail(person_id: int):
    """Serve person avatar thumbnail -- reads path from DB."""
    person = db.get_person(person_id)
    if not person or not person.get("thumbnail_path"):
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    if not os.path.isfile(person["thumbnail_path"]):
        raise HTTPException(status_code=404, detail="Thumbnail file missing")
    return FileResponse(person["thumbnail_path"])


@app.get("/api/persons/{person_id}/samples/{emb_id}/thumbnail")
async def get_sample_thumbnail(person_id: int, emb_id: int):
    """Serve a specific sample thumbnail."""
    rows = db.get_person_embeddings(person_id)
    emb = next((e for e in rows if e["id"] == emb_id), None)
    if not emb or not emb.get("thumbnail_path"):
        raise HTTPException(
            status_code=404, detail="Sample thumbnail not found"
        )
    if not os.path.isfile(emb["thumbnail_path"]):
        raise HTTPException(status_code=404, detail="Thumbnail file missing")
    return FileResponse(emb["thumbnail_path"])


@app.post("/api/persons/{person_id}/samples", status_code=201)
async def add_person_sample(
    person_id: int, image: UploadFile = File(...)
):
    """Add another face sample to an existing person."""
    if not settings.face_recognition_enabled:
        raise HTTPException(
            status_code=503, detail="Face recognition is not enabled"
        )
    person = db.get_person(person_id)
    if not person:
        raise HTTPException(status_code=404, detail="Person not found")
    import tempfile
    from PIL import Image, ImageOps
    suffix = os.path.splitext(image.filename or ".jpg")[1] or ".jpg"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await image.read())
        tmp_path = tmp.name
    try:
        faces = await asyncio.to_thread(
            face_recognition_service.analyze_image, tmp_path
        )
        if not faces:
            raise HTTPException(
                status_code=422, detail="No face detected in uploaded image"
            )
        usable_faces = [f for f in faces if is_usable_face(f)]
        if not usable_faces:
            raise HTTPException(
                status_code=422,
                detail="Face is too small or unclear — upload a closer, sharper photo",
            )
        known_vectors = []
        if len(usable_faces) > 1:
            try:
                rows = db.get_person_embedding_vectors(person_id) or []
                known_vectors = [load_embedding(row) for row in rows]
            except Exception as e:
                logger.warning("Failed to load person samples for matching", error=str(e))
        best_face = pick_face_for_person(usable_faces, known_vectors)
        emb_bytes = serialize_embedding(best_face.embedding)
        # Crop thumbnail
        os.makedirs(settings.persons_path, exist_ok=True)
        img_pil = ImageOps.exif_transpose(
            Image.open(tmp_path)
        ).convert("RGB")
        x, y, w, h = best_face.bbox
        padding = int(max(w, h) * 0.2)
        crop = img_pil.crop((
            max(0, x - padding),
            max(0, y - padding),
            min(img_pil.width, x + w + padding),
            min(img_pil.height, y + h + padding),
        )).resize((200, 200))
        tmp_thumb = os.path.join(
            settings.persons_path, f"{person_id}_tmp.jpg"
        )
        crop.save(tmp_thumb, "JPEG")
        emb_id = db.add_person_embedding(person_id, emb_bytes, None)
        final_thumb = os.path.join(
            settings.persons_path, f"{person_id}_{emb_id}.jpg"
        )
        os.rename(tmp_thumb, final_thumb)
        db.update_person_embedding_thumbnail(emb_id, final_thumb)
        # Set avatar if currently NULL
        if not person.get("thumbnail_path"):
            db.update_person_thumbnail(person_id, final_thumb)
        face_recognition_service.refresh_embeddings_cache()
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
    emb_rows = db.get_person_embeddings(person_id)
    emb_row = next((e for e in emb_rows if e["id"] == emb_id), None)
    return {
        "id": emb_id,
        "person_id": person_id,
        "thumbnail_path": (
            f"api/persons/{person_id}/samples/{emb_id}/thumbnail"
        ),
        "created_at": emb_row["created_at"] if emb_row else None,
    }


@app.delete("/api/persons/{person_id}/samples/{emb_id}", status_code=204)
async def delete_person_sample(person_id: int, emb_id: int):
    """Remove a face sample from a person."""
    rows = db.get_person_embeddings(person_id)
    emb = next((e for e in rows if e["id"] == emb_id), None)
    if not emb:
        raise HTTPException(status_code=404, detail="Sample not found")
    # Delete thumbnail file
    if emb.get("thumbnail_path"):
        try:
            os.remove(emb["thumbnail_path"])
        except Exception:
            pass
    db.delete_person_embedding(emb_id)
    # Update avatar if this was the avatar
    person = db.get_person(person_id)
    if person and person.get("thumbnail_path") == emb.get("thumbnail_path"):
        remaining = db.get_person_embeddings(person_id)
        new_thumb = remaining[0]["thumbnail_path"] if remaining else None
        db.update_person_thumbnail(person_id, new_thumb)
    face_recognition_service.refresh_embeddings_cache()


# ── Face Crops Inbox ──────────────────────────────────────────────────────────


@app.get("/api/face-crops")
async def get_face_crops(dismissed: bool = False, count_only: bool = False):
    """Get unrecognised face crops inbox."""
    if not settings.face_recognition_enabled:
        return {"count": 0} if count_only else {"crops": []}
    if count_only:
        return {"count": db.get_face_crop_count(dismissed=dismissed)}
    crops = db.get_face_crops(dismissed=dismissed)
    result = []
    for c in crops:
        result.append({
            "id": c["id"],
            "event_id": c["event_id"],
            "image_path": f"api/face-crops/{c['id']}/image",
            "dismissed": bool(c["dismissed"]),
            "created_at": c["created_at"],
            "event_timestamp": c["event_timestamp"],
        })
    return {"crops": result}


@app.get("/api/face-crops/{crop_id}/image")
async def get_face_crop_image(crop_id: int):
    """Serve a face crop image."""
    crop = db.get_face_crop(crop_id)
    if not crop:
        raise HTTPException(status_code=404, detail="Crop not found")
    if not os.path.isfile(crop["image_path"]):
        raise HTTPException(status_code=404, detail="Crop file missing")
    return FileResponse(crop["image_path"])


@app.post("/api/face-crops/{crop_id}/dismiss", status_code=204)
async def dismiss_face_crop(crop_id: int):
    """Dismiss a face crop without assigning."""
    crop = db.get_face_crop(crop_id)
    if not crop:
        raise HTTPException(status_code=404, detail="Crop not found")
    db.dismiss_face_crop(crop_id)


async def _add_crop_embedding_to_person(crop: dict, person_id: int) -> int:
    """Store a crop's embedding and thumbnail for an existing person."""
    stored_embedding = crop.get("embedding")
    best_face = None
    emb_bytes = None
    if stored_embedding:
        try:
            load_embedding(stored_embedding)
            emb_bytes = bytes(stored_embedding)
        except Exception:
            emb_bytes = None
    if emb_bytes is None:
        faces = await asyncio.to_thread(
            face_recognition_service.analyze_image, crop["image_path"]
        )
        if not faces:
            raise HTTPException(
                status_code=422, detail="No face detected in crop image"
            )
        best_face = pick_best_face(faces)
        emb_bytes = serialize_embedding(best_face.embedding)

    os.makedirs(settings.persons_path, exist_ok=True)
    from PIL import Image, ImageOps
    img_pil = ImageOps.exif_transpose(
        Image.open(crop["image_path"])
    ).convert("RGB")
    if best_face is not None:
        x, y, w, h = best_face.bbox
        padding = int(max(w, h) * 0.2)
        thumb = img_pil.crop((
            max(0, x - padding), max(0, y - padding),
            min(img_pil.width, x + w + padding),
            min(img_pil.height, y + h + padding),
        )).resize((200, 200))
    else:
        # Unknown-face crops are already padded squares; reuse directly.
        thumb = img_pil.resize((200, 200))
    tmp_thumb = os.path.join(settings.persons_path, f"{person_id}_tmp.jpg")
    thumb.save(tmp_thumb, "JPEG")
    emb_id = db.add_person_embedding(person_id, emb_bytes, None)
    final_thumb = os.path.join(settings.persons_path, f"{person_id}_{emb_id}.jpg")
    os.rename(tmp_thumb, final_thumb)
    db.update_person_embedding_thumbnail(emb_id, final_thumb)
    person = db.get_person(person_id)
    if person and not person.get("thumbnail_path"):
        db.update_person_thumbnail(person_id, final_thumb)
    return emb_id


def _discard_created_person(person_id: Optional[int]) -> None:
    if person_id:
        try:
            db.delete_person(person_id)
        except Exception:
            pass


@app.post("/api/face-crops/batch")
async def batch_face_crops(request: Request):
    """Assign or dismiss multiple face crops in one request."""
    data = await request.json()
    action = data.get("action")
    raw_ids = data.get("crop_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="crop_ids must be a non-empty list")
    try:
        crop_ids = list(dict.fromkeys(int(cid) for cid in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="crop_ids must be integers")

    if action == "dismiss":
        updated = db.dismiss_face_crops(crop_ids)
        return {"updated": updated, "errors": []}

    if action != "assign":
        raise HTTPException(status_code=422, detail="action must be assign or dismiss")
    if not settings.face_recognition_enabled:
        raise HTTPException(status_code=503, detail="Face recognition is not enabled")

    has_person_id = "person_id" in data
    raw_name = data.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    has_name = bool(name)
    if has_person_id == has_name:
        raise HTTPException(
            status_code=422,
            detail="Provide exactly one of person_id or name",
        )
    created_person_id = None
    if has_name:
        created_person_id = db.add_person(name)
        person_id = created_person_id
    else:
        try:
            person_id = int(data["person_id"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="person_id must be an integer")
        if not db.get_person(person_id):
            raise HTTPException(status_code=404, detail="Person not found")

    embedding_ids = []
    errors = []
    try:
        for crop_id in crop_ids:
            crop = db.get_face_crop(crop_id)
            if not crop:
                errors.append({"crop_id": crop_id, "error": "Crop not found"})
                continue
            try:
                emb_id = await _add_crop_embedding_to_person(crop, person_id)
                db.dismiss_face_crop(crop_id)
                embedding_ids.append(emb_id)
            except HTTPException as e:
                errors.append({"crop_id": crop_id, "error": str(e.detail)})
            except Exception as e:
                logger.error(
                    "Error assigning face crop in batch",
                    crop_id=crop_id,
                    error=str(e),
                )
                errors.append({"crop_id": crop_id, "error": str(e)})
    except Exception:
        _discard_created_person(created_person_id)
        raise

    if created_person_id and not embedding_ids:
        _discard_created_person(created_person_id)
        detail = errors[0]["error"] if errors else "No crops assigned"
        raise HTTPException(status_code=422, detail=detail)

    if embedding_ids:
        face_recognition_service.refresh_embeddings_cache()

    return {
        "updated": len(embedding_ids),
        "person_id": person_id if embedding_ids else None,
        "embedding_ids": embedding_ids,
        "errors": errors,
    }


@app.post("/api/face-crops/{crop_id}/assign")
async def assign_face_crop(crop_id: int, request: Request):
    """Assign a face crop to an existing person or create a new one."""
    if not settings.face_recognition_enabled:
        raise HTTPException(status_code=503, detail="Face recognition is not enabled")
    data = await request.json()
    has_person_id = "person_id" in data
    raw_name = data.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    has_name = bool(name)
    if has_person_id == has_name:  # both or neither
        raise HTTPException(
            status_code=422,
            detail="Provide exactly one of person_id or name",
        )
    crop = db.get_face_crop(crop_id)
    if not crop:
        raise HTTPException(status_code=404, detail="Crop not found")

    created_person_id = None
    if has_name:
        created_person_id = db.add_person(name)
        person_id = created_person_id
    else:
        try:
            person_id = int(data["person_id"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="person_id must be an integer")
        if not db.get_person(person_id):
            raise HTTPException(status_code=404, detail="Person not found")

    try:
        emb_id = await _add_crop_embedding_to_person(crop, person_id)
        db.dismiss_face_crop(crop_id)
        face_recognition_service.refresh_embeddings_cache()

        person = db.get_person(person_id)
        resolved_name = name or (person["name"] if person else "Unknown")
        return {"person_id": person_id, "embedding_id": emb_id, "name": resolved_name}

    except HTTPException:
        _discard_created_person(created_person_id)
        raise
    except Exception as e:
        _discard_created_person(created_person_id)
        logger.error("Error assigning face crop", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/events/{event_id}/faces")
async def get_event_faces(event_id: int):
    """Get face data for a specific event."""
    event = db.get_doorbell_event(event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    faces = json.loads(event.face_data) if event.face_data else []
    if any(f.get("person_id") is not None for f in faces):
        names = {p["id"]: p["name"] for p in db.get_persons()}
        for face in faces:
            person_id = face.get("person_id")
            if person_id in names:
                face["name"] = names[person_id]
    return {
        "event_id": event_id,
        "faces_detected": event.faces_detected or 0,
        "faces": faces,
    }


@app.post("/api/settings/face-recognition")
async def update_face_recognition_settings(request: Request):
    """Update face recognition settings."""
    try:
        data = await request.json()
        was_disabled = not settings.face_recognition_enabled
        model_changed = False

        if "enabled" in data:
            settings.face_recognition_enabled = bool(data["enabled"])
        if "model" in data and data["model"] in ("buffalo_sc", "buffalo_s", "buffalo_l"):
            model_changed = settings.face_recognition_model != data["model"]
            settings.face_recognition_model = data["model"]
        if "threshold" in data:
            threshold = float(data["threshold"])
            if 0.1 <= threshold <= 0.99:
                settings.face_recognition_threshold = threshold

        settings.save_to_file()

        # Kick off model loading if enabled, missing, switched, or last load failed
        load_error = face_recognition_service.load_error()
        if settings.face_recognition_enabled and (
            was_disabled
            or model_changed
            or not face_recognition_service.is_ready()
            or (isinstance(load_error, str) and bool(load_error))
        ):
            asyncio.create_task(face_recognition_service.initialize())

        return {"success": True, "message": "Face recognition settings updated"}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error("Error updating face recognition settings", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=8099, log_level="info")
