"""Opt-in observations from an existing, settled brush sync. Beta only."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import secrets
from typing import Any

from .const import CHAR_STATE, CHAR_STATUS_BLOB

CONF_SHARED_CAPTURE = "shared_handle_diagnostics"
CHAR_ACCOUNT = "a0f0ff03-5047-4d53-8208-4f72616c2d42"
MAX_SAMPLES = 12
ACCOUNT_TIMEOUT = 1.0


@dataclass(frozen=True, slots=True)
class AccountRead:
    """Never include account bytes or a reusable identifier in a report."""

    status: str
    properties: tuple[str, ...] = ()
    size: int | None = None
    token: bytes | None = field(default=None, repr=False)


class SharedHandleCapture:
    """Hold only a bounded, per-entry, in-memory window since setup."""

    def __init__(self) -> None:
        self.samples: deque[dict[str, Any]] = deque(maxlen=MAX_SAMPLES)
        self._salt = secrets.token_bytes(16)
        self._first: bytes | None = None
        self._previous: bytes | None = None
        self._last_record: bytes | None = None

    async def read_account(self, client: Any) -> AccountRead:
        """Inspect the discovered table first. Never probe a missing characteristic."""
        properties: tuple[str, ...] = ()
        try:
            lookup = client.services.get_characteristic
            if not client.is_connected or not lookup(CHAR_STATE) or not lookup(CHAR_STATUS_BLOB):
                return AccountRead("discovery_incomplete")
            char = lookup(CHAR_ACCOUNT)
            if char is None:
                return AccountRead("not_listed")
            properties = tuple(sorted(set(char.properties) & {
                "read", "write", "write-without-response", "notify", "indicate",
                "encrypt-read", "encrypt-write", "authenticated-signed-writes",
            }))
            if "read" not in properties:
                return AccountRead("not_readable", properties)
            async with asyncio.timeout(ACCOUNT_TIMEOUT):
                raw = await client.read_gatt_char(CHAR_ACCOUNT)
            if not isinstance(raw, (bytes, bytearray)) or not raw:
                return AccountRead("empty", properties)
            token = hashlib.blake2s(raw, key=self._salt).digest()
            return AccountRead("read", properties, len(raw), token)
        except TimeoutError:
            return AccountRead("timeout", properties)
        except Exception:
            # Backends can include payloads in errors. This optional diagnostic must
            # never abort a normal session sync or swallow task cancellation.
            return AccountRead("unavailable", properties)

    def append(
        self, *, account: AccountRead, record: bytes | bytearray | None,
        rtc: bytes | bytearray | None, battery: bytes | bytearray | None,
        record_at: datetime | None, rtc_at: datetime | None, account_at: datetime,
        generation: int, data: dict[str, Any],
    ) -> None:
        """Keep same-connection samples together, without inferring who brushed."""
        token = account.token
        raw = bytes(record or b"")
        usable = 20 <= len(raw) <= 64 and any(raw) and not all(b == 4 for b in raw)
        previous = self._last_record
        local_start = data.get("last_session_start")
        self.samples.append({
            "generation": generation,
            "protocol": data.get("protocol_version"),
            "model": data.get("model_id"),
            "firmware": data.get("firmware_revision"),
            "ff03": {
                "checked_at": account_at.isoformat(),
                "status": account.status,
                "properties": list(account.properties),
                "length": account.size,
                "matches_first": token == self._first if token and self._first else None,
                "matches_previous": token == self._previous if token and self._previous else None,
            },
            "ff29_at": record_at.isoformat() if record_at else None,
            "ff29": raw.hex(" ") if 0 < len(raw) <= 64 else None,
            "ff29_length": len(raw),
            "ff29_changed": raw != previous if usable and previous else None,
            "ff22_at": rtc_at.isoformat() if rtc_at else None,
            "ff22": rtc[:4].hex(" ") if rtc else None,
            "ff05": battery[:32].hex(" ") if battery else None,
            "last_local_start": local_start.isoformat() if local_start else None,
            "last_local_duration": data.get("last_session_duration"),
            "last_local_mode": data.get("last_session_mode"),
        })
        if token:
            self._first = self._first or token
            self._previous = token
        if usable:
            self._last_record = raw
