from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from pretty_listener_backend.errors import AppError


class CursorCodec:
    def __init__(self, signing_key: str) -> None:
        self._key = signing_key.encode("utf-8")

    def encode(
        self, cursor: int, *, purpose: str = "changes", extra: dict[str, Any] | None = None
    ) -> str:
        payload: dict[str, Any] = {"v": 1, "c": cursor, "p": purpose}
        if extra:
            payload.update(extra)
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        signature = hmac.new(self._key, raw, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(raw + signature).decode("ascii").rstrip("=")

    def decode(self, value: str | None, *, purpose: str = "changes") -> dict[str, Any]:
        if not value:
            return {"v": 1, "c": 0, "p": purpose}
        try:
            padded = value + "=" * (-len(value) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
            raw, signature = decoded[:-32], decoded[-32:]
            expected = hmac.new(self._key, raw, hashlib.sha256).digest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError("Invalid signature")
            payload = json.loads(raw)
            if payload.get("v") != 1 or payload.get("p") != purpose:
                raise ValueError("Wrong cursor version or purpose")
            cursor = payload.get("c")
            if not isinstance(cursor, int) or cursor < 0:
                raise ValueError("Invalid cursor value")
            return dict(payload)
        except (ValueError, TypeError, json.JSONDecodeError, UnicodeError) as exc:
            raise AppError(
                "INVALID_CURSOR",
                "The cursor is invalid or has expired",
                status_code=400,
            ) from exc
