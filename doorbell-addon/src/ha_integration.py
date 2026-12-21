"""Home Assistant integration module for the doorbell addon."""

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Dict

import structlog

from .config import settings
from .utils import notification_manager

logger = structlog.get_logger()

_PERSON_DETECTED_THRESHOLD_SECS = 30


def _to_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        ts = ts.astimezone()
    return ts.astimezone(timezone.utc)


_ENTITIES = [
    {
        "entity_id": "sensor.doorbell_last_event",
        "name": "Doorbell Last Event",
        "device_class": "timestamp",
        "icon": "mdi:doorbell-video",
        "unit_of_measurement": None,
    },
    {
        "entity_id": "sensor.doorbell_total_events",
        "name": "Doorbell Total Events",
        "device_class": None,
        "icon": "mdi:counter",
        "unit_of_measurement": "events",
    },
    {
        "entity_id": "binary_sensor.doorbell_person_detected",
        "name": "Doorbell Person Detected",
        "device_class": "occupancy",
        "icon": "mdi:motion-sensor",
        "unit_of_measurement": None,
    },
]


class HomeAssistantIntegration:
    """Manages Home Assistant integration and entity registration."""

    def __init__(self):
        self.ha_api = notification_manager.ha_api

    async def initialize(self):
        """Initialize Home Assistant integration."""
        try:
            tz = await self.ha_api.get_time_zone()
            if tz:
                settings.time_zone = tz
            await self.register_entities()
            await self.update_sensors()
            logger.info("Home Assistant integration initialized successfully")
        except Exception as e:
            logger.error("Failed to initialize Home Assistant integration", error=str(e))

    async def register_entities(self):
        """Register entities with Home Assistant."""
        await asyncio.gather(
            *[self._register_entity(entity) for entity in _ENTITIES],
            return_exceptions=True,
        )
        logger.info("All entities registered with Home Assistant")

    async def _register_entity(self, entity: Dict[str, Any]):
        """Register a single entity with Home Assistant."""
        attributes = {
            "friendly_name": entity["name"],
            "icon": entity["icon"],
            "source": "whorang",
            "version": settings.app_version,
        }
        if entity.get("device_class"):
            attributes["device_class"] = entity["device_class"]
        if entity.get("unit_of_measurement"):
            attributes["unit_of_measurement"] = entity["unit_of_measurement"]

        await self.ha_api.update_sensor(entity["entity_id"], "unknown", attributes)

    async def update_sensors(self):
        """Update all sensor states."""
        try:
            from .database import db

            last_event = db.get_last_event()
            total_events = db.get_event_count()
            today_count = db.get_today_event_count()
            # sensor.doorbell_last_event has device_class "timestamp", which HA's
            # REST API requires as a UTC-offset ISO 8601 string. Legacy rows may
            # still be naive container-local times, so normalize before sending.
            last_event_ts = (
                _to_utc(last_event.timestamp) if last_event else None
            )
            last_event_time = (
                last_event_ts.isoformat() if last_event_ts else "unknown"
            )

            person_detected = (
                last_event_ts is not None
                and (
                    datetime.now(timezone.utc) - last_event_ts
                ).total_seconds()
                < _PERSON_DETECTED_THRESHOLD_SECS
            )

            # Build last-event attributes for automations
            if last_event:
                last_event_attrs = {
                    "friendly_name": "Doorbell Last Event",
                    "icon": "mdi:doorbell-video",
                    "device_class": "timestamp",
                    "event_id": last_event.id,
                    "description": last_event.ai_message or "",
                }
            else:
                last_event_attrs = {
                    "friendly_name": "Doorbell Last Event",
                    "icon": "mdi:doorbell-video",
                    "device_class": "timestamp",
                    "event_id": None,
                    "description": "",
                }

            # Build weather state string from last event
            if last_event and last_event.weather_condition:
                if last_event.weather_temperature is not None:
                    weather_state = f"{last_event.weather_condition}, {last_event.weather_temperature:.0f}°C"
                else:
                    weather_state = last_event.weather_condition
            else:
                weather_state = "unknown"

            # Build last visitor name and match confidence from face_data JSON.
            # Always publish "Unknown" when an event has no detected face, so
            # the sensor is recreated after an HA/add-on restart instead of
            # disappearing as HA's "unknown".
            last_visitor = None
            last_visitor_confidence = None
            if settings.face_recognition_enabled and last_event:
                last_visitor = "Unknown"
                if last_event.face_data:
                    try:
                        faces = json.loads(last_event.face_data)
                        known = [
                            f for f in faces
                            if f.get("name") and f["name"] != "Unknown"
                        ]
                        if known:
                            last_visitor = known[0]["name"]
                            score = known[0].get("score")
                            if isinstance(score, (int, float)):
                                last_visitor_confidence = round(score * 100)
                    except (json.JSONDecodeError, KeyError, TypeError):
                        pass

            sensors = [
                self.ha_api.update_sensor(
                    "sensor.doorbell_last_event",
                    last_event_time,
                    last_event_attrs,
                ),
                self.ha_api.update_sensor(
                    "sensor.doorbell_total_events",
                    total_events,
                    {"friendly_name": "Doorbell Total Events", "icon": "mdi:counter", "unit_of_measurement": "events"},
                ),
                self.ha_api.update_sensor(
                    "sensor.doorbell_today_count",
                    today_count,
                    {"friendly_name": "Doorbell Today", "icon": "mdi:calendar-today", "unit_of_measurement": "events"},
                ),
                self.ha_api.update_sensor(
                    "sensor.doorbell_last_weather",
                    weather_state,
                    {"friendly_name": "Doorbell Last Weather", "icon": "mdi:weather-partly-cloudy"},
                ),
                self.ha_api.update_sensor(
                    "binary_sensor.doorbell_person_detected",
                    "on" if person_detected else "off",
                    {"friendly_name": "Doorbell Person Detected", "device_class": "occupancy", "icon": "mdi:motion-sensor"},
                ),
            ]

            if last_visitor is not None:
                sensors.append(
                    self.ha_api.update_sensor(
                        "sensor.doorbell_last_visitor",
                        last_visitor,
                        {"friendly_name": "Doorbell Last Visitor", "icon": "mdi:account"},
                    )
                )
                sensors.append(
                    self.ha_api.update_sensor(
                        "sensor.doorbell_last_visitor_confidence",
                        (
                            last_visitor_confidence
                            if last_visitor_confidence is not None
                            else "unknown"
                        ),
                        {
                            "friendly_name": "Doorbell Last Visitor %",
                            "icon": "mdi:percent",
                            "unit_of_measurement": "%",
                        },
                    )
                )

            await asyncio.gather(*sensors)
            logger.debug("Sensors updated successfully")

        except Exception as e:
            logger.error("Failed to update sensors", error=str(e))

    async def handle_doorbell_ring(self, event_data: Dict[str, Any]):
        """Handle doorbell ring event."""
        try:
            await asyncio.gather(
                self.update_sensors(),
                self.ha_api.fire_event(
                    "doorbell_ring",
                    {
                        "event_id": event_data.get("event_id"),
                        "timestamp": event_data.get("timestamp"),
                        "image_path": event_data.get("image_path"),
                        "ai_message": event_data.get("ai_message"),
                    },
                ),
            )
            logger.info("Doorbell ring event processed", event_id=event_data.get("event_id"))

        except Exception as e:
            logger.error("Failed to handle doorbell ring event", error=str(e))


# Global integration instance
ha_integration = HomeAssistantIntegration()
