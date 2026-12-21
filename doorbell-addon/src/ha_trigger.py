"""Built-in Home Assistant trigger listener (Supervisor WebSocket).

Lets WhoRang react directly to a configured doorbell entity in Home Assistant
without requiring a user-written rest_command or automation. The existing
``POST /api/doorbell/ring`` endpoint remains fully supported as the manual /
advanced integration path.
"""

import asyncio
import json
import os
from datetime import datetime
from typing import Any, Dict, Optional

import structlog

from .config import settings
from .ring_pipeline import reserve_ring_slot, run_ring_pipeline

logger = structlog.get_logger()

DEFAULT_WS_URL = "ws://supervisor/core/websocket"
_WS_URL = os.getenv("HA_WS_URL", DEFAULT_WS_URL)

# Event-entity event types that represent a doorbell ring.
RING_EVENT_TYPES = {"ring", "doorbell", "door_bell", "bell", "chime"}


def build_trigger_config(entity_id: str) -> Dict[str, Any]:
    """Build the Home Assistant WebSocket trigger config for an entity."""
    if entity_id.startswith("binary_sensor."):
        return {
            "platform": "state",
            "entity_id": entity_id,
            "from": "off",
            "to": "on",
        }
    # event.* entities (and any other domain) fire on state change; ring event
    # filtering happens in trigger_should_fire().
    return {"platform": "state", "entity_id": entity_id}


def trigger_should_fire(trigger: Dict[str, Any], entity_id: str) -> bool:
    """Decide whether a WebSocket trigger event is a doorbell ring."""
    if not isinstance(trigger, dict):
        return False
    trigger_entity = trigger.get("entity_id")
    if isinstance(trigger_entity, list):
        if entity_id not in trigger_entity:
            return False
    elif trigger_entity and trigger_entity != entity_id:
        return False

    to_state = trigger.get("to_state") or {}
    from_state = trigger.get("from_state") or {}
    if not isinstance(to_state, dict) or not isinstance(from_state, dict):
        return False

    to_value = to_state.get("state")
    from_value = from_state.get("state")

    if entity_id.startswith("binary_sensor."):
        return from_value != "on" and to_value == "on"

    if entity_id.startswith("event."):
        attrs = to_state.get("attributes") or {}
        event_type = attrs.get("event_type") if isinstance(attrs, dict) else None
        return str(event_type).lower() in RING_EVENT_TYPES if event_type else False

    # Generic fallback (e.g. input_boolean / switch / custom helper):
    # off->on transition or a recognised event_type.
    if to_value == "on" and from_value != "on":
        return True
    attrs = to_state.get("attributes") or {}
    event_type = attrs.get("event_type") if isinstance(attrs, dict) else None
    return bool(event_type and str(event_type).lower() in RING_EVENT_TYPES)


class HATriggerListener:
    """Maintains a WebSocket subscription to the configured HA trigger entity."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._wake: asyncio.Event = asyncio.Event()
        self._connected = False
        self._running = False
        self._subscribed_entity: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_trigger_at: Optional[str] = None
        self._last_event_id: Optional[int] = None

    def status(self) -> Dict[str, Any]:
        """Return a status snapshot for the API/UI."""
        return {
            "running": self._running,
            "connected": self._connected,
            "enabled": settings.auto_trigger_enabled,
            "trigger_entity": settings.trigger_entity,
            "subscribed_entity": self._subscribed_entity,
            "last_error": self._last_error,
            "last_trigger_at": self._last_trigger_at,
            "last_event_id": self._last_event_id,
            "token_available": bool(settings.ha_token),
        }

    def start(self) -> None:
        """Start the background listener task if it isn't running."""
        if self._task is None or self._task.done():
            self._wake = asyncio.Event()
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Cancel the background listener task."""
        task = self._task
        self._task = None
        self._connected = False
        self._running = False
        self._subscribed_entity = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def notify_settings_changed(self) -> None:
        """Ask the listener to reconnect/re-subscribe with current settings."""
        self._wake.set()

    async def _wait_for_change_or_timeout(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    async def _run(self) -> None:
        self._running = True
        try:
            while True:
                if not settings.auto_trigger_enabled:
                    self._connected = False
                    self._subscribed_entity = None
                    self._last_error = None
                    await self._wait_for_change_or_timeout(30)
                    continue

                entity = settings.trigger_entity
                if not entity:
                    self._connected = False
                    self._subscribed_entity = None
                    self._last_error = "No doorbell trigger entity selected"
                    await self._wait_for_change_or_timeout(30)
                    continue

                token = settings.ha_token
                if not token:
                    self._connected = False
                    self._subscribed_entity = None
                    self._last_error = "No Home Assistant token available"
                    await self._wait_for_change_or_timeout(30)
                    continue

                try:
                    await self._listen(entity, token)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self._connected = False
                    self._subscribed_entity = None
                    self._last_error = str(e)
                    logger.warning(
                        "HA trigger listener disconnected; reconnecting",
                        error=str(e),
                    )
                    await self._wait_for_change_or_timeout(5)
        finally:
            self._running = False
            self._connected = False
            self._subscribed_entity = None

    async def _listen(self, entity: str, token: str) -> None:
        try:
            import websockets
        except ImportError as e:
            raise RuntimeError("websockets library is not available") from e

        ws_url = _WS_URL
        async with websockets.connect(
            ws_url, open_timeout=10, ping_interval=30, ping_timeout=10
        ) as ws:
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            msg = json.loads(raw)
            if msg.get("type") != "auth_required":
                raise RuntimeError(f"Unexpected HA WebSocket greeting: {msg.get('type')}")

            await ws.send(json.dumps({"type": "auth", "access_token": token}))
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            msg = json.loads(raw)
            if msg.get("type") != "auth_ok":
                raise RuntimeError("Home Assistant WebSocket authentication failed")

            trigger = build_trigger_config(entity)
            await ws.send(
                json.dumps({"id": 1, "type": "subscribe_trigger", "trigger": trigger})
            )
            subscribed = False

            recv_task = asyncio.create_task(ws.recv())
            wake_task = asyncio.create_task(self._wake.wait())
            try:
                while True:
                    done, _ = await asyncio.wait(
                        {recv_task, wake_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if wake_task in done:
                        # Settings changed or shutdown requested — reconnect and
                        # re-subscribe with current settings.
                        if recv_task in done and not recv_task.cancelled():
                            recv_task.exception()
                        self._wake.clear()
                        return

                    raw = recv_task.result()
                    recv_task = asyncio.create_task(ws.recv())
                    msg = json.loads(raw)
                    msg_type = msg.get("type")

                    if msg_type == "result":
                        if msg.get("id") == 1:
                            if not msg.get("success"):
                                raise RuntimeError(
                                    f"HA trigger subscription failed: {msg.get('error')}"
                                )
                            subscribed = True
                            self._connected = True
                            self._subscribed_entity = entity
                            self._last_error = None
                            logger.info(
                                "HA trigger listener subscribed",
                                entity_id=entity,
                                ws_url=ws_url,
                            )
                        continue

                    if msg_type == "event" and subscribed:
                        event = msg.get("event") or {}
                        variables = event.get("variables") or {}
                        trigger_data = variables.get("trigger")
                        if isinstance(trigger_data, dict) and trigger_should_fire(
                            trigger_data, entity
                        ):
                            await self._handle_trigger(entity)
            finally:
                for task in (recv_task, wake_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(recv_task, wake_task, return_exceptions=True)

    async def _handle_trigger(self, entity: str) -> None:
        allowed, elapsed = reserve_ring_slot()
        if not allowed:
            logger.info(
                "Trigger debounced — too soon after last ring",
                entity_id=entity,
                elapsed_secs=elapsed,
            )
            return

        self._last_trigger_at = datetime.now().isoformat()
        logger.info("Doorbell trigger received from Home Assistant", entity_id=entity)
        try:
            result = await run_ring_pipeline()
            self._last_event_id = result.get("event_id")
            logger.info(
                "Trigger ring pipeline complete",
                entity_id=entity,
                event_id=self._last_event_id,
            )
        except Exception as e:
            self._last_error = str(e)
            logger.error(
                "Trigger ring pipeline failed", entity_id=entity, error=str(e)
            )


# Global singleton
trigger_listener = HATriggerListener()
