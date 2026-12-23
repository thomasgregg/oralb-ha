"""The dashboard card is served once and never blocks the integration."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from custom_components.oralb_live import card

ADD_URL = "homeassistant.components.frontend.add_extra_js_url"


def _hass(components=("frontend",), http=True):
    async def run(function, *args):
        return function(*args)

    return SimpleNamespace(
        data={},
        config=SimpleNamespace(components=set(components)),
        http=Mock(async_register_static_paths=AsyncMock()) if http else None,
        async_add_executor_job=run,
    )


def test_card_is_registered_once_with_a_content_hash():
    hass = _hass()
    with patch(ADD_URL) as add_url:
        for _ in range(2):
            asyncio.run(card.async_register_card(hass))

    hass.http.async_register_static_paths.assert_awaited_once()
    (config,) = hass.http.async_register_static_paths.await_args.args[0]
    assert config.url_path == card.CARD_URL
    assert Path(config.path) == card.CARD_FILE
    assert config.cache_headers is True
    add_url.assert_called_once_with(hass, f"{card.CARD_URL}?v={card._fingerprint()}")


@pytest.mark.parametrize("hass", [_hass(components=()), _hass(http=False)])
def test_no_card_without_a_web_server_or_frontend(hass):
    with patch(ADD_URL) as add_url:
        asyncio.run(card.async_register_card(hass))
    add_url.assert_not_called()
    assert not hass.data


def test_missing_file_only_logs_a_warning(caplog):
    hass = _hass()
    with patch(ADD_URL) as add_url, patch.object(card, "CARD_FILE", Path("missing.js")):
        asyncio.run(card.async_register_card(hass))
    add_url.assert_not_called()
    hass.http.async_register_static_paths.assert_not_awaited()
    assert "Dashboard card not available" in caplog.text


def test_card_looks_up_translation_keys_the_sensors_use():
    """Renaming a translation key would silently empty a part of the card."""
    from custom_components.oralb_live.sensor import SENSORS

    source = card.CARD_FILE.read_text(encoding="utf-8")
    keys = {description.translation_key for description in SENSORS} | {"session_history"}
    used = {
        "toothbrush_state", "brushing_time", "pressure", "mode", "sector", "sector_timer",
        "number_of_sectors", "routine_length", "last_session", "last_session_duration",
        "sessions_today", "session_history", "battery", "battery_time_remaining", "refill_days",
    }
    assert used <= keys
    assert all(f'"{key}"' in source for key in used)
    manifest = json.loads((card.CARD_FILE.parents[1] / "manifest.json").read_text())
    assert {"frontend", "http"} <= set(manifest["after_dependencies"])
