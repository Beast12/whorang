"""Ring event pipeline — owns the complete doorbell ring flow."""

import asyncio
import json
import os
import shutil
import time
from datetime import datetime
from typing import Optional

import structlog

from .config import settings
from .database import db
from .face_recognition_service import face_recognition_service, serialize_embedding
from .ha_camera import ha_camera_manager
from .ha_integration import ha_integration
from .utils import HomeAssistantAPI
from .utils import notification_manager
from .utils import public_image_url_filename

logger = structlog.get_logger()

# Strong references to in-flight fire-and-forget tasks, so they are not garbage
# collected mid-flight (see asyncio.create_task docs). Cleared on completion.
_background_tasks: set = set()

# Shared ring debounce — used by both the REST endpoint and the built-in HA
# trigger listener so duplicate notifications from a single press are avoided.
_RING_DEBOUNCE_SECS = 10.0
_last_ring_time: float = 0.0

# Max time notifications wait for face recognition when the visitor-name option is on.
_VISITOR_NOTIFY_WAIT_SECS = 5.0


def reserve_ring_slot() -> tuple[bool, float]:
    """Reserve the ring slot if enough time has passed since the last ring.

    Returns (allowed, elapsed_secs). Check-and-set is synchronous, so on the
    single asyncio event loop it is atomic with respect to other coroutines.
    """
    global _last_ring_time
    now = time.monotonic()
    elapsed = now - _last_ring_time
    if _last_ring_time and elapsed < _RING_DEBOUNCE_SECS:
        return False, round(elapsed, 1)
    _last_ring_time = now
    return True, 0.0


def reset_ring_debounce() -> None:
    """Reset the debounce window (used on startup and in tests)."""
    global _last_ring_time
    _last_ring_time = 0.0


def _spawn_background(coro):
    """Run a coroutine independently of the request that created it.

    Used for notifications: a slow or failing notify service must never delay
    the doorbell_ring event or the ring pipeline's return.
    """
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def _dispatch_notifications(coros: list):
    """Await all notification coroutines, isolating individual failures."""
    await asyncio.gather(*coros, return_exceptions=True)


async def run_ring_pipeline(
    image_path: Optional[str] = None,
    ai_message: Optional[str] = None,
) -> dict:
    """Run the complete doorbell ring pipeline.

    Args:
        image_path: Path to a pre-captured snapshot. If provided and the file
                    exists, it is used instead of capturing from the camera.
        ai_message: Caller-provided description. If set, the LLM call is skipped.

    Returns:
        {"event_id": int, "ai_message": str, "ai_title": str}

    Raises:
        RuntimeError: Only if image capture fails (non-degradable).
    """
    # ── Step 1: Capture image ──────────────────────────────────────────────
    t_pipeline_start = time.monotonic()
    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    image_filename = f"doorbell_{timestamp_str}.jpg"
    dest_path = os.path.join(settings.images_path, image_filename)

    t_capture_start = time.monotonic()
    if image_path and os.path.isfile(image_path):
        os.makedirs(settings.images_path, exist_ok=True)
        shutil.copy2(image_path, dest_path)
        logger.info("Using pre-captured snapshot", source=image_path, dest=dest_path)
    else:
        captured = await asyncio.to_thread(ha_camera_manager.capture_image, dest_path)
        if not captured:
            raise RuntimeError("Failed to capture image from camera")
    capture_ms = round((time.monotonic() - t_capture_start) * 1000)
    logger.info("Capture step complete", capture_ms=capture_ms)

    image_path = dest_path

    # ── Step 2: Write public copy (must complete before LLM call) ──────────
    public_filename: Optional[str] = None
    if settings.public_image_path:
        try:
            os.makedirs(settings.public_image_path, exist_ok=True)
            public_filename = image_filename
            shutil.copy2(image_path, os.path.join(settings.public_image_path, public_filename))
        except Exception as e:
            logger.warning("Failed to write public image copy", error=str(e))
            public_filename = None

    # ── Step 3: Parallel analysis ──────────────────────────────────────────
    async def _llm_call() -> tuple:
        if ai_message is not None:
            logger.debug("LLM skipped — ai_message provided by caller")
            return ai_message, "Doorbell"
        if not settings.llmvision_enabled:
            logger.debug("LLM skipped — llmvision_enabled=false")
            return settings.default_message, "Doorbell"
        if not settings.llmvision_provider:
            logger.debug("LLM skipped — no provider configured")
            return settings.default_message, "Doorbell"
        if not settings.public_image_path:
            logger.debug("LLM skipped — no public_image_path configured")
            return settings.default_message, "Doorbell"
        if not public_filename:
            logger.debug("LLM skipped — public image write failed")
            return settings.default_message, "Doorbell"
        ha_api = HomeAssistantAPI()
        try:
            return await ha_api.call_llmvision(
                image_file=os.path.join(settings.public_image_path, public_filename),
                provider=settings.llmvision_provider,
                prompt=settings.llmvision_prompt,
                max_tokens=settings.llmvision_max_tokens,
            )
        except Exception as e:
            logger.warning("LLM call failed, using default message", error=str(e))
            return settings.default_message, "Doorbell"

    async def _face_analysis() -> Optional[list]:
        if not (settings.face_recognition_enabled and face_recognition_service.is_ready()):
            return None
        try:
            return await asyncio.to_thread(face_recognition_service.analyze_image, image_path)
        except Exception as e:
            logger.error("Face analysis error", error=str(e))
            return None

    async def _weather_fetch() -> Optional[dict]:
        if not settings.weather_entity:
            return None
        try:
            ha_api = HomeAssistantAPI()
            return await ha_api.get_weather_data(settings.weather_entity)
        except Exception as e:
            logger.error("Weather fetch error", error=str(e))
            return None

    llm_task = asyncio.create_task(_llm_call())
    face_task = asyncio.create_task(_face_analysis())
    weather_task = asyncio.create_task(_weather_fetch())

    try:
        llm_result = await llm_task
    except Exception:
        llm_result = None

    if not isinstance(llm_result, tuple):
        resolved_message, resolved_title = settings.default_message, "Doorbell"
    else:
        resolved_message, resolved_title = llm_result

    # ── Step 4: Save event before face/weather finish (notifications need id)
    event = db.add_doorbell_event(
        image_path=image_path,
        ai_message=resolved_message,
    )

    # Optionally wait (bounded) for face recognition so notifications can name
    # the recognised visitor. Off by default to keep notifications fast.
    notify_message = resolved_message
    if settings.include_visitor_in_notifications and settings.face_recognition_enabled:
        done, _ = await asyncio.wait({face_task}, timeout=_VISITOR_NOTIFY_WAIT_SECS)
        if face_task in done:
            try:
                early_faces = face_task.result()
                if early_faces:
                    known = [
                        f for f in face_recognition_service.identify_faces(early_faces)
                        if f.name and f.name != "Unknown"
                    ]
                    if known:
                        best = max(known, key=lambda f: getattr(f, "score", 0.0))
                        notify_message = f"{best.name}: {resolved_message}"
            except Exception as e:
                logger.warning("Face lookup for notification failed", error=str(e))

    # ── Step 5: Dispatch notifications (fire-and-forget) ───────────────────
    # Notifications only depend on the capture and AI message, so by default
    # they go out before face analysis, weather, crop saving, and sensor updates.
    notify_coros = []
    if settings.ha_notify_services:
        ha_api = HomeAssistantAPI()
        notify_image_filename = (
            public_image_url_filename(settings.public_image_path, public_filename)
            if public_filename else None
        )
        for svc in settings.ha_notify_services:
            notify_coros.append(
                ha_api.send_ha_notification(
                    service_name=svc,
                    message=notify_message,
                    title=resolved_title,
                    image_filename=notify_image_filename,
                )
            )
    if settings.notification_webhook:
        notify_coros.append(
            notification_manager._send_webhook_notification({
                "title": resolved_title,
                "message": notify_message,
                "event": "doorbell_ring",
                "event_id": event.id,
                "image_path": image_path,
                "ai_message": resolved_message,
                "timestamp": event.timestamp.isoformat(),
            })
        )
    if notify_coros:
        _spawn_background(_dispatch_notifications(notify_coros))
    notify_scheduled_ms = round((time.monotonic() - t_pipeline_start) * 1000)

    # ── Step 6: Finish face/weather analysis and store results ─────────────
    face_raw, weather = await asyncio.gather(
        face_task, weather_task, return_exceptions=True
    )
    if isinstance(face_raw, Exception):
        face_raw = None
    if isinstance(weather, Exception):
        weather = None

    identified, faces_detected, face_data_json = [], 0, None
    if face_raw:
        identified = face_recognition_service.identify_faces(face_raw)
        faces_detected = len(identified)
        face_data_json = json.dumps([
            {
                "name": f.name,
                "person_id": f.person_id,
                "bbox": list(f.bbox),
                "score": round(f.score, 3),
                "det_score": round(f.det_score, 3),
            }
            for f in identified
        ])

    try:
        db.update_event_analysis(
            event.id,
            weather_condition=weather.get("condition") if weather else None,
            weather_temperature=weather.get("temperature") if weather else None,
            weather_humidity=weather.get("humidity") if weather else None,
            faces_detected=faces_detected,
            face_data=face_data_json,
        )
    except Exception as e:
        logger.error("Failed to store event analysis", event_id=event.id, error=str(e))

    # ── Step 7: Save face crops ────────────────────────────────────────────
    for idx, iface in enumerate(identified):
        if iface.name == "Unknown":
            try:
                crop_path = await asyncio.to_thread(
                    face_recognition_service.save_face_crop,
                    image_path, iface.bbox, event.id, idx,
                )
                crop_embedding = None
                if idx < len(face_raw):
                    try:
                        crop_embedding = serialize_embedding(
                            face_raw[idx].embedding
                        )
                    except Exception:
                        crop_embedding = None
                db.add_face_crop(event.id, crop_path, embedding=crop_embedding)
            except Exception as crop_err:
                logger.warning("Failed to save face crop", error=str(crop_err))

    # ── Step 8: Fire HA event + update sensors (time-sensitive) ────────────
    try:
        await ha_integration.handle_doorbell_ring({
            "event_id": event.id,
            "timestamp": event.timestamp.isoformat(),
            "image_path": image_path,
            "ai_message": resolved_message,
        })
    except Exception as e:
        logger.error("HA integration error", error=str(e))

    logger.info(
        "Ring pipeline complete",
        capture_ms=capture_ms,
        notify_scheduled_ms=notify_scheduled_ms,
        pipeline_ms=round((time.monotonic() - t_pipeline_start) * 1000),
        faces_detected=faces_detected,
    )

    return {
        "event_id": event.id,
        "ai_message": resolved_message,
        "ai_title": resolved_title,
    }
