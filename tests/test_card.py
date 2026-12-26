"""The dashboard card is served once and never blocks the integration."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components import http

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

    if hasattr(http, "StaticPathConfig"):
        hass.http.async_register_static_paths.assert_awaited_once()
        (config,) = hass.http.async_register_static_paths.await_args.args[0]
        assert config.url_path == card.CARD_URL
        assert Path(config.path) == card.CARD_FILE
        assert config.cache_headers is True
    else:
        hass.http.register_static_path.assert_called_once_with(
            card.CARD_URL, str(card.CARD_FILE), True
        )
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
        "refill_brushing_time",
    }
    assert used <= keys
    assert all(f'"{key}"' in source for key in used)
    manifest = json.loads((card.CARD_FILE.parents[1] / "manifest.json").read_text())
    assert {"frontend", "http"} <= set(manifest["after_dependencies"])


@pytest.mark.parametrize("stage", ["path", "frontend"])
def test_card_failure_does_not_block_setup_or_duplicate_the_route(stage, caplog):
    from custom_components.oralb_live import async_setup

    hass = _hass()
    hass.services = Mock()
    hass.bus = Mock()
    route = (
        hass.http.async_register_static_paths
        if hasattr(http, "StaticPathConfig")
        else hass.http.register_static_path
    )
    with patch(ADD_URL) as add_url:
        failed = route if stage == "path" else add_url
        failed.side_effect = RuntimeError("registration failed")
        assert asyncio.run(async_setup(hass, {}))
        assert hass.services.async_register.called
        hass.bus.async_listen.assert_called_once()
        assert "registration failed" in caplog.text
        assert not hass.data.get(card._REGISTERED)
        failed.side_effect = None
        asyncio.run(card.async_register_card(hass))
        assert hass.data[card._REGISTERED]
        assert route.call_count == (2 if stage == "path" else 1)


def test_card_setup_propagates_cancellation():
    hass = _hass()
    hass.async_add_executor_job = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(card.async_register_card(hass))


def test_brushing_attribute_follows_confirmed_menu_sessions(tmp_path):
    from tests.test_coordinator_sessions import _advertisement, _payload
    from tests.test_sensor_restart import _add, _brush, _home, _state, _update

    async def exercise():
        brush = _brush(await _home(tmp_path))
        entity = await _add(brush, "toothbrush_state")
        with patch.object(brush, "_maybe_schedule_sync"):
            for raw, seconds, active in ((8, 0, False), (8, 1, True), (2, 1, False)):
                brush._parse_advertisement(_advertisement(_payload(raw, seconds)))
                await _update(brush)
                assert _state(entity).attributes["brushing_active"] is active
        await brush.async_stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["live", "charger_priority"])
def test_face_expires_on_confirmed_brushing_and_survives_pause_reload(tmp_path, mode):
    """The result stays with its record, but dashboards must not replay it."""
    from homeassistant.helpers import restore_state

    from tests.test_coordinator_sessions import _advertisement, _payload
    from tests.test_sensor_restart import _add, _brush, _home, _previous_run, _state, _update

    async def exercise():
        await _previous_run(
            tmp_path, "last_session", "2026-12-01T10:00:00+00:00",
            duration_seconds=121, display_face="special_5",
        )
        brush = _brush(await _home(tmp_path), mode)
        summary = await _add(brush, "last_session")
        assert _state(summary).attributes["display_face_current"] is True

        async def sample(raw, seconds, face=0):
            brush._parse_advertisement(_advertisement(_payload(raw, seconds, face=face)))
            await _update(brush)
            return _state(summary).attributes

        with patch.object(brush, "_maybe_schedule_sync"), patch.object(brush, "_schedule_connect"):
            assert (await sample(8, 0))["display_face_current"] is True
            assert (await sample(3, 10))["display_face_current"] is False
            paused = await sample(2, 15)
            assert paused["display_face"] == "special_5"
            assert paused["display_face_current"] is False
            await restore_state.RestoreStateData.async_save_persistent_states(brush.hass)
            other = _brush(await _home(tmp_path), mode)
            restored = await _add(other, "last_session")
            assert _state(restored).attributes["display_face"] == "special_5"
            assert _state(restored).attributes["display_face_current"] is False
            await other.async_stop()

            assert brush._finalize_pending_session()
            await _update(brush)
            assert _state(summary).attributes["display_face"] is None
            assert _state(summary).attributes["display_face_current"] is False
            late = await sample(2, 15, face=4)
            assert late["display_face"] == "special_4"
            assert late["display_face_current"] is True
            assert (await sample(4, 0))["display_face_current"] is True
        await brush.async_stop()

    asyncio.run(exercise())
