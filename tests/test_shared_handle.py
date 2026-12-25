"""Shared handle diagnostics must stay separate from the session decoder."""

import asyncio
from datetime import UTC, datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from custom_components.oralb_live import async_setup_entry, shared_handle as shared
from custom_components.oralb_live.config_flow import OralBLiveOptionsFlow
from custom_components.oralb_live.const import (
    CHAR_RING_COLOR, CHAR_RTC, CHAR_SESSION_DATA, CHAR_STATE, CHAR_STATUS_BLOB,
    CONF_CONNECTION_MODE, CONNECTION_MODE_CHARGER, CONNECTION_MODE_LIVE, DOMAIN,
)
from custom_components.oralb_live.diagnostics import async_get_config_entry_diagnostics
from tests import test_battery_refresh as fixtures

ACCOUNT = shared.CHAR_ACCOUNT
SECRET = b"private-account"
RECORD = fixtures.PROTOCOL6_FF29
RTC = fixtures.PROTOCOL6_FF22
NOW = datetime(2026, 12, 25, tzinfo=UTC)


def client(value=SECRET, properties=("read", "write")):
    table = {CHAR_STATE: object(), CHAR_STATUS_BLOB: object()}
    if properties is not None:
        table[ACCOUNT] = SimpleNamespace(properties=properties)
    return SimpleNamespace(
        services=SimpleNamespace(get_characteristic=table.get), is_connected=True,
        read_gatt_char=AsyncMock(return_value=value), write_gatt_char=AsyncMock(),
    )


def add(capture, account, record=RECORD):
    capture.append(
        account=account, record=record, rtc=RTC, battery=b"\x31",
        record_at=NOW, rtc_at=NOW, account_at=NOW, generation=1, data={},
    )


def test_option_defaults_off_and_survives_options_form():
    async def run():
        for enabled in (False, True):
            options = {shared.CONF_SHARED_CAPTURE: True} if enabled else {}
            flow = SimpleNamespace(config_entry=SimpleNamespace(options=options),
                                   async_show_form=lambda **kw: kw)
            form = await OralBLiveOptionsFlow.async_step_init(flow)
            assert form["data_schema"]({}) == {
                CONF_CONNECTION_MODE: CONNECTION_MODE_CHARGER,
                shared.CONF_SHARED_CAPTURE: enabled,
            }
            entry = Mock(entry_id="brush", options=options, data={"address": "test"})
            hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(
                async_forward_entry_setups=AsyncMock()))
            with patch("custom_components.oralb_live.OralBLiveCoordinator") as ctor:
                ctor.return_value.shared_capture = None
                ctor.return_value.async_load_session_records = AsyncMock()
                assert await async_setup_entry(hass, entry)
                assert (hass.data[DOMAIN]["brush"].shared_capture is not None) is enabled
    asyncio.run(run())


@pytest.mark.parametrize(("properties", "expected"), [
    (None, "not_listed"), (["write"], "not_readable"),
    (["write-without-response"], "not_readable"), ([], "not_readable"),
])
def test_unreadable_characteristics(properties, expected):
    c = client(properties=properties)
    result = asyncio.run(shared.SharedHandleCapture().read_account(c))
    assert result.status == expected
    c.read_gatt_char.assert_not_awaited()
    c.write_gatt_char.assert_not_awaited()


def test_timeout_disconnect_cancel_empty_and_failed_discovery():
    async def run():
        capture = shared.SharedHandleCapture()
        c = client(b"")
        assert (await capture.read_account(c)).status == "empty"
        c.read_gatt_char.side_effect = RuntimeError("private-account")
        failure = await capture.read_account(c)
        assert failure.status == "unavailable" and "private" not in repr(failure)
        c.read_gatt_char.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await capture.read_account(c)
        async def stall(_uuid):
            await asyncio.Event().wait()
        c.read_gatt_char.side_effect = stall
        with patch.object(shared, "ACCOUNT_TIMEOUT", 0.001):
            assert (await capture.read_account(c)).status == "timeout"
        c.is_connected = False
        assert (await capture.read_account(c)).status == "discovery_incomplete"
        c.is_connected = True
        c.services.get_characteristic = lambda _: None
        assert (await capture.read_account(c)).status == "discovery_incomplete"
        c.write_gatt_char.assert_not_awaited()
    asyncio.run(run())


def test_comparison_and_opaque_protocol6_records():
    async def run():
        capture = shared.SharedHandleCapture()
        first = await capture.read_account(client())
        assert SECRET.decode() not in repr(first)
        assert (await shared.SharedHandleCapture().read_account(client())).token != first.token
        for value, record in zip(
            (SECRET, b"", b"other", SECRET, SECRET, SECRET),
            (RECORD, None, RECORD[:19], bytes(21), RECORD, RECORD[:20]), strict=True
        ):
            add(capture, await capture.read_account(client(value)), record)
        rows = list(capture.samples)
        assert [x["ff03"]["matches_first"] for x in rows] == [None, None, False, True, True, True]
        assert [x["ff03"]["matches_previous"] for x in rows] == [None, None, False, False, True, True]
        assert [x["ff29_changed"] for x in rows] == [None, None, None, None, False, True]
        assert rows[-1]["ff29"] == RECORD[:20].hex(" ")
        assert all("user_id" not in x for x in rows)
        report = json.dumps(rows)
        for literal in (SECRET.decode(), SECRET.hex(), SECRET.hex(" "), first.token.hex()):
            assert literal not in report
        for _ in range(20):
            add(capture, first)
        assert len(capture.samples) == shared.MAX_SAMPLES
    asyncio.run(run())


def test_download_is_cached_and_scoped_to_entry():
    async def run():
        entry = SimpleNamespace(entry_id="a")
        brush = SimpleNamespace(shared_capture=None, mode=CONNECTION_MODE_CHARGER, charger=None)
        hass = SimpleNamespace(data={DOMAIN: {"other": object()}})
        async def report():
            return await async_get_config_entry_diagnostics(hass, entry)
        assert (await report())["status"] == "not_loaded"
        hass.data[DOMAIN]["a"] = brush
        assert (await report())["status"] == "disabled"
        brush.shared_capture = shared.SharedHandleCapture()
        assert (await report())["status"] == "waiting_for_quiet_sync"
        add(brush.shared_capture, await brush.shared_capture.read_account(client()))
        saved = await report()
        assert saved["status"] == "captured"
        assert len(saved["shared_handle_samples"]) == 1
        assert (await report()) == saved
        brush.mode = CONNECTION_MODE_LIVE
        assert (await report())["status"] == "requires_charger_app_compatible"
        brush.mode = CONNECTION_MODE_CHARGER
        brush.charger = SimpleNamespace(address="private")
        assert (await report())["status"] == "iosense_owns_connection"
        assert "private" not in json.dumps(await report())
    asyncio.run(run())


@pytest.mark.parametrize("scenario", [
    "disabled", "normal", "missing", "no_clock", "read_error", "new_session", "ownership_change"
])
def test_real_quiet_sync(scenario):
    async def run():
        h = fixtures.BatteryRefreshTests()
        await h.asyncSetUp()
        try:
            if scenario != "disabled":
                h.c.shared_capture = shared.SharedHandleCapture()
            h.client.services = client(properties=None if scenario == "missing" else ["read", "write"]).services
            await h._stop_session(protocol=6)
            h.status = bytes.fromhex("3f 00 00 00")
            h.responses[CHAR_SESSION_DATA] = RECORD
            if scenario != "no_clock":
                h.responses[CHAR_RTC] = RTC
            h.responses[ACCOUNT] = SECRET
            if scenario == "read_error":
                h.responses[ACCOUNT] = RuntimeError("private-account")
            if scenario in ("new_session", "ownership_change"):
                async def read(uuid):
                    if uuid == ACCOUNT:
                        if scenario == "new_session":
                            h.c._session_generation += 1
                        else:
                            h.c._charger_association_generation += 1
                    return h.status if uuid == CHAR_STATUS_BLOB else h.responses.get(uuid)
                h.read_hook = read
            await h._advance(59)
            assert ACCOUNT not in [u for _, u in h.reads]
            await h._feed(9, 120, protocol=6)
            await h._advance(1)
            reads = [u for _, u in h.reads]
            assert reads.count(ACCOUNT) == int(scenario not in ("disabled", "missing"))
            assert not h.client.is_connected
            h.client.write_gatt_char.assert_not_called()
            assert h.c.data["last_session_duration"] == 120
            assert h.c.data["sessions_today"] == 1
            assert h.c.data["battery"] == 63
            assert "private-account" not in str(h.c._session_store_data())
            if scenario == "disabled":
                return
            if ACCOUNT in reads:
                assert reads.index(CHAR_SESSION_DATA) < reads.index(CHAR_RTC) < reads.index(CHAR_RING_COLOR)
                assert reads[-1] == ACCOUNT
            if scenario in ("new_session", "ownership_change"):
                assert not h.c.shared_capture.samples
                return
            row, = h.c.shared_capture.samples
            assert row["ff29"] == RECORD.hex(" ") and row["protocol"] == 6
            assert row["ff03"]["status"] == {
                "read_error": "unavailable", "missing": "not_listed"
            }.get(scenario, "read")
            assert row["ff22"] == (None if scenario == "no_clock" else RTC.hex(" "))
            assert row["ff05"] == h.status.hex(" ")
            assert row["last_local_duration"] == 120
            assert h.c._processed_session_generation == int(scenario != "no_clock")
        finally:
            await h.asyncTearDown()
    asyncio.run(run())
