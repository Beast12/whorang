"""Tests for classify_notify_service() and HomeAssistantAPI.send_ha_notification()."""
import os
import sys
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from src.utils import classify_notify_service, HomeAssistantAPI, public_image_url_filename


# ── classify_notify_service ────────────────────────────────────────────────

def test_mobile_app_is_image_capable():
    assert classify_notify_service("mobile_app_my_phone") == "image"


def test_telegram_is_image_capable():
    assert classify_notify_service("telegram_bot") == "image"


def test_html5_is_image_capable():
    assert classify_notify_service("html5_browser") == "image"


def test_tts_is_audio_only():
    assert classify_notify_service("tts_google_say") == "audio"


def test_alexa_media_is_audio_only():
    assert classify_notify_service("alexa_media_kitchen") == "audio"


def test_google_is_audio_only():
    assert classify_notify_service("google_assistant") == "audio"


def test_unknown_service_is_full():
    assert classify_notify_service("pushover") == "full"
    assert classify_notify_service("smtp_email") == "full"


# ── public_image_url_filename ──────────────────────────────────────────────

def test_public_image_url_filename_at_www_root():
    assert public_image_url_filename("/config/www", "doorbell_123.jpg") == "doorbell_123.jpg"


def test_public_image_url_filename_in_subdirectory():
    assert public_image_url_filename("/config/www/messages", "doorbell_123.jpg") == "messages/doorbell_123.jpg"


def test_public_image_url_filename_in_nested_subdirectory():
    assert public_image_url_filename("/config/www/a/b", "doorbell_123.jpg") == "a/b/doorbell_123.jpg"


def test_public_image_url_filename_outside_www_root_falls_back_to_bare_filename():
    assert public_image_url_filename("/share/doorbell/public", "doorbell_123.jpg") == "doorbell_123.jpg"


# ── send_ha_notification ───────────────────────────────────────────────────

@pytest.fixture
def ha_api():
    return HomeAssistantAPI()


@pytest.mark.asyncio
async def test_image_capable_includes_data_image(ha_api):
    mock_post = AsyncMock(return_value=None)
    with patch.object(ha_api, '_post', new=mock_post):
        await ha_api.send_ha_notification(
            service_name="notify.mobile_app_phone",
            message="Someone at door",
            title="Doorbell",
            image_filename="doorbell_123.jpg",
        )
    path, payload = mock_post.call_args[0]
    assert path == "/services/notify/mobile_app_phone"
    assert payload["title"] == "Doorbell"
    assert payload["message"] == "Someone at door"
    assert payload["data"]["image"] == "/local/doorbell_123.jpg"
    assert payload["data"]["priority"] == "high"
    assert payload["data"]["ttl"] == 0


@pytest.mark.asyncio
async def test_image_capable_no_filename_omits_data_image(ha_api):
    mock_post = AsyncMock(return_value=None)
    with patch.object(ha_api, '_post', new=mock_post):
        await ha_api.send_ha_notification(
            service_name="notify.mobile_app_phone",
            message="Someone at door",
            title="Doorbell",
            image_filename=None,
        )
    _, payload = mock_post.call_args[0]
    assert "data" not in payload


@pytest.mark.asyncio
async def test_audio_only_sends_message_only(ha_api):
    mock_post = AsyncMock(return_value=None)
    with patch.object(ha_api, '_post', new=mock_post):
        await ha_api.send_ha_notification(
            service_name="notify.tts_kitchen",
            message="Someone at door",
            title="Doorbell",
            image_filename="doorbell_123.jpg",
        )
    path, payload = mock_post.call_args[0]
    assert path == "/services/notify/tts_kitchen"
    assert "title" not in payload
    assert payload["message"] == "Someone at door"
    assert "data" not in payload


@pytest.mark.asyncio
async def test_notify_prefix_stripped_from_path(ha_api):
    mock_post = AsyncMock(return_value=None)
    with patch.object(ha_api, '_post', new=mock_post):
        await ha_api.send_ha_notification(
            service_name="notify.pushover",
            message="Hi",
            title="D",
        )
    path, _ = mock_post.call_args[0]
    assert path == "/services/notify/pushover"
    assert mock_post.call_args.kwargs["timeout"] == 30.0


# ── NotificationManager.notify_doorbell_ring ───────────────────────────────

@pytest.mark.asyncio
async def test_notify_doorbell_ring_uses_configured_services():
    from src.utils import NotificationManager
    import src.config as config_mod
    manager = NotificationManager()
    manager.ha_api = MagicMock()
    manager.ha_api.send_ha_notification = AsyncMock(return_value=True)
    manager.ha_api.send_notification = AsyncMock(return_value=True)
    with patch.object(config_mod.settings, 'ha_notify_services',
                      ['notify.mobile_app_phone', 'notify.tts_kitchen']), \
         patch.object(config_mod.settings, 'notification_webhook', None):
        ok = await manager.notify_doorbell_ring(0, "/test.jpg", "Test")
    assert ok is True
    assert manager.ha_api.send_ha_notification.await_count == 2
    manager.ha_api.send_notification.assert_not_awaited()
    assert {c.kwargs["service_name"] for c in manager.ha_api.send_ha_notification.call_args_list} == {
        "notify.mobile_app_phone", "notify.tts_kitchen"
    }
