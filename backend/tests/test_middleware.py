from __future__ import annotations

from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from .conftest import headers


class FakePipeline:
    def __init__(self, counts: defaultdict[str, int]) -> None:
        self.counts = counts
        self.key = ""

    def incr(self, key: str) -> None:
        self.key = key

    def expire(self, _key: str, _ttl: int) -> None:
        return None

    async def execute(self) -> tuple[int, bool]:
        self.counts[self.key] += 1
        return self.counts[self.key], True


class FakeRedis:
    def __init__(self) -> None:
        self.counts: defaultdict[str, int] = defaultdict(int)

    @asynccontextmanager
    async def pipeline(self, *, transaction: bool) -> Any:
        assert transaction is True
        yield FakePipeline(self.counts)

    async def aclose(self) -> None:
        return None


def test_authenticated_rate_limits_are_isolated_by_subject_behind_one_proxy(
    client: TestClient,
) -> None:
    client.app.state.redis = FakeRedis()
    client.app.state.settings.rate_limit_requests_per_minute = 1

    alice = client.get("/v1/me", headers=headers("alice"))
    bob = client.get("/v1/me", headers=headers("bob"))
    alice_limited = client.get("/v1/me", headers=headers("alice"))

    assert alice.status_code == 200
    assert bob.status_code == 200
    assert alice_limited.status_code == 429
    keys = list(client.app.state.redis.counts)
    assert len(keys) == 2
    assert all("alice" not in key and "bob" not in key for key in keys)


def test_anonymous_rate_limit_does_not_trust_forwarded_headers_or_bearer_noise(
    client: TestClient,
) -> None:
    client.app.state.redis = FakeRedis()
    client.app.state.settings.rate_limit_anonymous_requests_per_minute = 1
    authenticate = AsyncMock(wraps=client.app.state.authenticator.authenticate_identity_headers)
    client.app.state.authenticator.authenticate_identity_headers = authenticate

    first = client.get(
        "/v1/me",
        headers={"Authorization": "Bearer invalid-one", "X-Forwarded-For": "203.0.113.1"},
    )
    second = client.get(
        "/v1/me",
        headers={"Authorization": "Bearer invalid-two", "X-Forwarded-For": "203.0.113.2"},
    )

    assert first.status_code == 401
    assert second.status_code == 429
    assert len(client.app.state.redis.counts) == 1
    # The limiter caches the authentication error for the endpoint dependency;
    # invalid tokens do not trigger a second JWKS/network attempt per request.
    assert authenticate.await_count == 2
