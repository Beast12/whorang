"""Tests for the built-in Home Assistant trigger listener."""
import os
import sys
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


def test_binary_sensor_trigger_config_uses_off_to_on():
    from src.ha_trigger import build_trigger_config
    cfg = build_trigger_config("binary_sensor.front_doorbell")
    assert cfg == {
        "platform": "state",
        "entity_id": "binary_sensor.front_doorbell",
        "from": "off",
        "to": "on",
    }


def test_event_entity_trigger_config_has_no_from_to():
    from src.ha_trigger import build_trigger_config
    cfg = build_trigger_config("event.front_doorbell")
    assert cfg == {"platform": "state", "entity_id": "event.front_doorbell"}


@pytest.mark.parametrize(
    "trigger,entity,expected",
    [
        (
            {
                "entity_id": "binary_sensor.doorbell",
                "from_state": {"state": "off"},
                "to_state": {"state": "on"},
            },
            "binary_sensor.doorbell",
            True,
        ),
        (
            {
                "entity_id": "binary_sensor.doorbell",
                "from_state": {"state": "on"},
                "to_state": {"state": "on"},
            },
            "binary_sensor.doorbell",
            False,
        ),
        (
            {
                "entity_id": "binary_sensor.doorbell",
                "from_state": {"state": "on"},
                "to_state": {"state": "off"},
            },
            "binary_sensor.doorbell",
            False,
        ),
        (
            {
                "entity_id": "event.doorbell",
                "from_state": {"state": "2026-01-01T00:00:00"},
                "to_state": {"state": "2026-01-01T00:01:00",
                             "attributes": {"event_type": "ring"}},
            },
            "event.doorbell",
            True,
        ),
        (
            {
                "entity_id": "event.doorbell",
                "to_state": {"state": "x", "attributes": {"event_type": "motion"}},
            },
            "event.doorbell",
            False,
        ),
        (
            {
                "entity_id": "binary_sensor.other",
                "from_state": {"state": "off"},
                "to_state": {"state": "on"},
            },
            "binary_sensor.doorbell",
            False,
        ),
    ],
)
def test_trigger_should_fire(trigger, entity, expected):
    from src.ha_trigger import trigger_should_fire
    assert trigger_should_fire(trigger, entity) is expected


def test_shared_ring_debounce():
    from src.ring_pipeline import reserve_ring_slot, reset_ring_debounce
    reset_ring_debounce()
    try:
        allowed, _ = reserve_ring_slot()
        assert allowed is True
        allowed, elapsed = reserve_ring_slot()
        assert allowed is False
        assert elapsed >= 0
    finally:
        reset_ring_debounce()


@pytest.mark.asyncio
async def test_handle_trigger_runs_pipeline_and_debounces():
    import src.ha_trigger as mod
    from src.ring_pipeline import reset_ring_debounce

    reset_ring_debounce()
    listener = mod.HATriggerListener()
    mock_pipeline = AsyncMock(return_value={"event_id": 99})
    try:
        with patch.object(mod, "run_ring_pipeline", mock_pipeline):
            await listener._handle_trigger("binary_sensor.doorbell")
            await listener._handle_trigger("binary_sensor.doorbell")
        assert mock_pipeline.await_count == 1
        assert listener.status()["last_event_id"] == 99
        assert listener.status()["last_trigger_at"] is not None
    finally:
        reset_ring_debounce()
