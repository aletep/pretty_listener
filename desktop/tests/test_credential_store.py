from __future__ import annotations

import unittest

from pretty_listener.credential_store import (
    KEYRING_SERVICE,
    MemoryCredentialStore,
    SecureCredentialStore,
)


class _WorkingBackend:
    priority = 1


class _UnavailableBackend:
    priority = 0


class PlaintextKeyring:
    priority = 1


class _FakeKeyring:
    def __init__(self, *, available: bool = True) -> None:
        self.backend = _WorkingBackend() if available else _UnavailableBackend()
        self.passwords: dict[tuple[str, str], str] = {}
        self.fail_get = False
        self.fail_set = False
        self.fail_delete = False

    def get_keyring(self) -> object:
        return self.backend

    def get_password(self, service: str, username: str) -> str | None:
        if self.fail_get:
            raise RuntimeError("locked")
        return self.passwords.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.fail_set:
            raise RuntimeError("locked")
        self.passwords[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.fail_delete:
            raise RuntimeError("locked")
        self.passwords.pop((service, username), None)


class CredentialStoreTest(unittest.TestCase):
    def test_memory_store_is_explicitly_session_only(self) -> None:
        store = MemoryCredentialStore()

        store.save_refresh_token(" refresh-secret ")

        self.assertEqual("refresh-secret", store.load_refresh_token())
        self.assertFalse(store.persistent)
        self.assertIn("session-only", store.fallback_reason or "")
        store.clear()
        self.assertIsNone(store.load_refresh_token())

    def test_secure_store_persists_only_in_keyring_and_is_scoped(self) -> None:
        keyring = _FakeKeyring()
        store = SecureCredentialStore(
            "https://id.example.test/realms/app",
            "desktop-client",
            keyring_module=keyring,
        )

        store.save_refresh_token("refresh-secret")

        self.assertTrue(store.persistent)
        self.assertIsNone(store.fallback_reason)
        self.assertEqual("refresh-secret", store.load_refresh_token())
        self.assertEqual(1, len(keyring.passwords))
        ((service, username), token) = tuple(keyring.passwords.items())[0]
        self.assertEqual(KEYRING_SERVICE, service)
        self.assertEqual("refresh-secret", token)
        self.assertNotIn("id.example.test", username)
        self.assertNotIn("desktop-client", username)

        other_scope = SecureCredentialStore(
            "https://id.example.test/realms/other",
            "desktop-client",
            keyring_module=keyring,
        )
        self.assertIsNone(other_scope.load_refresh_token())

    def test_unavailable_keyring_falls_back_without_filesystem_storage(self) -> None:
        keyring = _FakeKeyring(available=False)
        store = SecureCredentialStore(
            "https://id.example.test/realms/app",
            "desktop-client",
            keyring_module=keyring,
        )

        store.save_refresh_token("refresh-secret")

        self.assertFalse(store.persistent)
        self.assertEqual("refresh-secret", store.load_refresh_token())
        self.assertEqual({}, keyring.passwords)
        self.assertIn("session-only", store.fallback_reason or "")

    def test_plaintext_keyring_is_never_used_for_refresh_tokens(self) -> None:
        keyring = _FakeKeyring()
        keyring.backend = PlaintextKeyring()
        store = SecureCredentialStore(
            "https://id.example.test/realms/app",
            "desktop-client",
            keyring_module=keyring,
        )

        store.save_refresh_token("refresh-secret")

        self.assertFalse(store.persistent)
        self.assertEqual({}, keyring.passwords)
        self.assertEqual("refresh-secret", store.load_refresh_token())

    def test_runtime_keyring_failure_keeps_current_session_available(self) -> None:
        keyring = _FakeKeyring()
        keyring.fail_set = True
        store = SecureCredentialStore(
            "https://id.example.test/realms/app",
            "desktop-client",
            keyring_module=keyring,
        )

        store.save_refresh_token("rotated-secret")

        self.assertFalse(store.persistent)
        self.assertEqual("rotated-secret", store.load_refresh_token())
        self.assertIn("RuntimeError", store.fallback_reason or "")

    def test_clear_removes_persistent_token(self) -> None:
        keyring = _FakeKeyring()
        store = SecureCredentialStore(
            "https://id.example.test/realms/app",
            "desktop-client",
            keyring_module=keyring,
        )
        store.save_refresh_token("refresh-secret")

        store.clear()

        self.assertIsNone(store.load_refresh_token())
        self.assertEqual({}, keyring.passwords)


if __name__ == "__main__":
    unittest.main()
