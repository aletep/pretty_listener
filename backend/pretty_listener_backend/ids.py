from __future__ import annotations

from uuid import UUID

from uuid6 import uuid7


def new_uuid7() -> UUID:
    """Return a time-ordered UUIDv7 using the small uuid6 compatibility package."""
    return uuid7()
