from __future__ import annotations

import base64
import hashlib
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from pretty_listener.auth import AuthError, OIDC_SCOPES, OidcAuthClient
from pretty_listener.cloud import CloudConfig
from pretty_listener.credential_store import MemoryCredentialStore


ISSUER = "https://id.example.test/realms/app"
CLIENT_ID = "pretty-listener-desktop"


class _OidcHarness:
    def __init__(self) -> None:
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(
            self.private_key.public_key(),
            as_dict=True,
        )
        public_jwk.update({"kid": "test-key", "use": "sig", "alg": "RS256"})
        self.public_jwk = public_jwk
        self.authorization_query: dict[str, list[str]] = {}
        self.authorization_forms: list[dict[str, list[str]]] = []
        self.refresh_forms: list[dict[str, list[str]]] = []
        self.revocation_forms: list[dict[str, list[str]]] = []
        self.authorization_expires_in = 300
        self.reject_refresh = False
        self.invalid_nonce = False
        self.callback_state_override: str | None = None

    def http_client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def open_browser(self, authorization_url: str) -> bool:
        parts = urlsplit(authorization_url)
        self.authorization_query = parse_qs(parts.query)
        redirect_uri = self.authorization_query["redirect_uri"][0]
        state = (
            self.callback_state_override
            if self.callback_state_override is not None
            else self.authorization_query["state"][0]
        )
        callback_url = f"{redirect_uri}?{urlencode({'code': 'code-1', 'state': state})}"
        opener = build_opener(ProxyHandler({}))
        try:
            with opener.open(callback_url, timeout=2) as response:
                response.read()
        except HTTPError:
            # Some tests deliberately send a callback with an invalid state.
            pass
        return True

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith(
            "/.well-known/openid-configuration"
        ):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/protocol/openid-connect/auth",
                    "token_endpoint": f"{ISSUER}/protocol/openid-connect/token",
                    "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
                    "userinfo_endpoint": f"{ISSUER}/protocol/openid-connect/userinfo",
                    "revocation_endpoint": f"{ISSUER}/protocol/openid-connect/revoke",
                    "id_token_signing_alg_values_supported": ["RS256"],
                },
            )
        if request.method == "GET" and path.endswith("/certs"):
            return httpx.Response(200, json={"keys": [self.public_jwk]})
        if request.method == "GET" and path.endswith("/userinfo"):
            if not request.headers.get("Authorization", "").startswith("Bearer access-"):
                return httpx.Response(401, json={"error": "invalid_token"})
            return httpx.Response(
                200,
                json={
                    "sub": "user-1",
                    "name": "Test User",
                    "email": "test@example.test",
                    "preferred_username": "tester",
                    "picture": "https://images.example.test/user-1.png",
                },
            )
        if request.method == "POST" and path.endswith("/token"):
            form = parse_qs(request.content.decode("utf-8"))
            grant_type = form.get("grant_type", [""])[0]
            if grant_type == "authorization_code":
                self.authorization_forms.append(form)
                return httpx.Response(200, json=self._authorization_tokens())
            if grant_type == "refresh_token":
                self.refresh_forms.append(form)
                if self.reject_refresh:
                    return httpx.Response(
                        400,
                        json={
                            "error": "invalid_grant",
                            "error_description": "refresh token expired",
                        },
                    )
                sequence = len(self.refresh_forms) + 1
                return httpx.Response(
                    200,
                    json={
                        "access_token": f"access-{sequence}",
                        "refresh_token": f"refresh-{sequence}",
                        "expires_in": 300,
                        "token_type": "Bearer",
                        "scope": " ".join(OIDC_SCOPES),
                    },
                )
            return httpx.Response(400, json={"error": "unsupported_grant_type"})
        if request.method == "POST" and path.endswith("/revoke"):
            self.revocation_forms.append(parse_qs(request.content.decode("utf-8")))
            return httpx.Response(200)
        return httpx.Response(404)

    def _authorization_tokens(self) -> dict[str, object]:
        nonce = self.authorization_query["nonce"][0]
        if self.invalid_nonce:
            nonce = "wrong-nonce"
        now = int(time.time())
        id_token = jwt.encode(
            {
                "iss": ISSUER,
                "aud": CLIENT_ID,
                "sub": "user-1",
                "iat": now,
                "exp": now + 300,
                "nonce": nonce,
                "name": "ID Token User",
                "email": "id-token@example.test",
            },
            self.private_key,
            algorithm="RS256",
            headers={"kid": "test-key"},
        )
        return {
            "access_token": "access-1",
            "refresh_token": "refresh-1",
            "expires_in": self.authorization_expires_in,
            "token_type": "Bearer",
            "scope": " ".join(OIDC_SCOPES),
            "id_token": id_token,
        }


class OidcAuthClientTest(unittest.TestCase):
    def _client(
        self,
        harness: _OidcHarness,
        store: MemoryCredentialStore | None = None,
    ) -> tuple[OidcAuthClient, httpx.Client, MemoryCredentialStore]:
        http_client = harness.http_client()
        credential_store = store or MemoryCredentialStore()
        client = OidcAuthClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer=ISSUER,
                oidc_client_id=CLIENT_ID,
            ),
            credential_store,
            client=http_client,
            browser_opener=harness.open_browser,
        )
        self.addCleanup(client.close)
        self.addCleanup(http_client.close)
        return client, http_client, credential_store

    def test_login_uses_loopback_authorization_code_pkce_and_validates_id_token(
        self,
    ) -> None:
        harness = _OidcHarness()
        client, _http_client, store = self._client(harness)

        session = client.login(timeout_seconds=2)

        query = harness.authorization_query
        self.assertEqual(["code"], query["response_type"])
        self.assertEqual([CLIENT_ID], query["client_id"])
        self.assertEqual(["S256"], query["code_challenge_method"])
        self.assertEqual([" ".join(OIDC_SCOPES)], query["scope"])
        redirect = urlsplit(query["redirect_uri"][0])
        self.assertEqual("http", redirect.scheme)
        self.assertEqual("127.0.0.1", redirect.hostname)
        self.assertEqual("/callback", redirect.path)

        form = harness.authorization_forms[0]
        verifier = form["code_verifier"][0]
        expected_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).decode("ascii").rstrip("=")
        self.assertGreaterEqual(len(verifier), 43)
        self.assertLessEqual(len(verifier), 128)
        self.assertEqual(query["code_challenge"][0], expected_challenge)
        self.assertEqual([query["redirect_uri"][0]], form["redirect_uri"])
        self.assertEqual([CLIENT_ID], form["client_id"])
        self.assertNotIn("client_secret", form)

        self.assertIsNotNone(session.user)
        self.assertEqual("Test User", session.user.name if session.user else None)
        self.assertEqual("test@example.test", session.user.email if session.user else None)
        self.assertEqual("refresh-1", store.load_refresh_token())
        self.assertTrue(client.is_authenticated)

    def test_refresh_rotation_is_saved_and_logout_revokes_latest_token(self) -> None:
        harness = _OidcHarness()
        client, _http_client, store = self._client(harness)
        client.login(timeout_seconds=2)

        access_token = client.refresh_access_token()

        self.assertEqual("access-2", access_token)
        self.assertEqual("refresh-2", store.load_refresh_token())
        self.assertEqual(["refresh-1"], harness.refresh_forms[0]["refresh_token"])

        client.logout(strict=True)

        self.assertFalse(client.is_authenticated)
        self.assertIsNone(client.session)
        self.assertIsNone(store.load_refresh_token())
        self.assertEqual(["refresh-2"], harness.revocation_forms[0]["token"])
        self.assertEqual([CLIENT_ID], harness.revocation_forms[0]["client_id"])

    def test_restore_clears_rejected_refresh_token(self) -> None:
        harness = _OidcHarness()
        harness.reject_refresh = True
        store = MemoryCredentialStore("stale-refresh")
        client, _http_client, _store = self._client(harness, store)

        restored = client.restore()

        self.assertIsNone(restored)
        self.assertIsNone(store.load_refresh_token())
        self.assertFalse(client.is_authenticated)

    def test_invalid_nonce_is_rejected_without_persisting_token(self) -> None:
        harness = _OidcHarness()
        harness.invalid_nonce = True
        client, _http_client, store = self._client(harness)

        with self.assertRaises(AuthError) as raised:
            client.login(timeout_seconds=2)

        self.assertEqual("AUTH_NONCE_MISMATCH", raised.exception.code)
        self.assertIsNone(store.load_refresh_token())
        self.assertFalse(client.is_authenticated)

    def test_invalid_callback_state_does_not_release_authorization_code(self) -> None:
        harness = _OidcHarness()
        harness.callback_state_override = "attacker-state"
        client, _http_client, store = self._client(harness)

        with self.assertRaises(AuthError) as raised:
            client.login(timeout_seconds=0.05)

        self.assertEqual("AUTH_TIMEOUT", raised.exception.code)
        self.assertEqual([], harness.authorization_forms)
        self.assertIsNone(store.load_refresh_token())

    def test_expired_access_token_is_refreshed_once_across_workers(self) -> None:
        harness = _OidcHarness()
        harness.authorization_expires_in = 0
        client, _http_client, _store = self._client(harness)
        client.login(timeout_seconds=2)

        with ThreadPoolExecutor(max_workers=8) as executor:
            tokens = list(executor.map(lambda _index: client.access_token(), range(16)))

        self.assertEqual(["access-2"] * 16, tokens)
        self.assertEqual(1, len(harness.refresh_forms))


if __name__ == "__main__":
    unittest.main()
