from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PACKAGING_DIR = Path(__file__).resolve().parents[1] / "packaging"
sys.path.insert(0, str(PACKAGING_DIR))
import finalize_linux_release


class FinalizeLinuxReleaseTest(unittest.TestCase):
    def test_self_tests_bind_linux_release_without_parakeet_bundle(self) -> None:
        revision = "c" * 40
        report = {
            "version": "0.1.0",
            "frozen": True,
            "success": True,
            "capabilities": {
                "source_revision": revision,
                "platform": "linux",
                "architecture": "x86_64",
                "audio_backend": "PulseAudio",
                "builtin_summary_accelerator": "cpu",
                "bundled_ffmpeg": True,
                "bundled_ffprobe": True,
                "bundled_parakeet_runtime": False,
            },
            "cloud_config": {
                "schema_version": 1,
                "api_base_url": "https://prettylistener.ru/api",
                "oidc_issuer": (
                    "https://prettylistener.ru/auth/realms/pretty-listener"
                ),
                "oidc_client_id": "pretty-listener-desktop",
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            release = Path(temporary)
            for name in finalize_linux_release._self_test_names():
                (release / name).write_text(json.dumps(report), encoding="utf-8")

            reports, cloud = finalize_linux_release._load_self_tests(
                release,
                "0.1.0",
                revision,
            )
            report["capabilities"].pop("bundled_parakeet_runtime")
            for name in finalize_linux_release._self_test_names():
                (release / name).write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "bundled_parakeet_runtime"):
                finalize_linux_release._load_self_tests(
                    release,
                    "0.1.0",
                    revision,
                )

        self.assertEqual(2, len(reports))
        self.assertEqual("https://prettylistener.ru/api", cloud["api_base_url"])

    def test_signed_manifest_binds_linux_artifacts_and_public_key(self) -> None:
        revision = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            release = root / "release"
            release.mkdir()
            for name in finalize_linux_release._artifact_names("0.1.0"):
                (release / name).write_bytes(f"artifact:{name}".encode())
            for name in finalize_linux_release._self_test_names():
                (release / name).write_text("{}\n", encoding="utf-8")
            private_key = Ed25519PrivateKey.generate()
            private_path = root / "private.pem"
            public_path = root / "public.pem"
            private_path.write_bytes(
                private_key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            public_path.write_bytes(
                private_key.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )
            with (
                mock.patch.object(
                    finalize_linux_release,
                    "source_revision",
                    return_value=revision,
                ),
                mock.patch.object(
                    finalize_linux_release,
                    "_commit_timestamp",
                    return_value="2026-08-15T20:00:00Z",
                ),
                mock.patch.object(
                    finalize_linux_release,
                    "_verify_artifact_payload",
                    side_effect=lambda path: {
                        "artifact": path.name,
                        "pyav_absent": True,
                        "gpl_codec_libraries_absent": True,
                    },
                ),
                mock.patch.object(
                    finalize_linux_release,
                    "_load_self_tests",
                    return_value=(
                        [{"name": "self-test", "sha256": "b" * 64}],
                        {
                            "schema_version": 1,
                            "api_base_url": "https://prettylistener.ru/api",
                            "oidc_issuer": (
                                "https://prettylistener.ru/auth/realms/pretty-listener"
                            ),
                            "oidc_client_id": "pretty-listener-desktop",
                        },
                    ),
                ),
                mock.patch.object(
                    finalize_linux_release,
                    "_load_linux_ffmpeg_provenance",
                    return_value={"schema_version": 1, "targets": {"linux-x64": {}}},
                ),
                mock.patch.object(
                    finalize_linux_release,
                    "load_linuxdeploy_manifest",
                    return_value={"schema_version": 1},
                ),
            ):
                manifest = finalize_linux_release.finalize_linux_release(
                    release,
                    "0.1.0",
                    private_path,
                    public_path,
                    root / "ffmpeg.json",
                    root / "linuxdeploy.json",
                )

            manifest_bytes = (release / "release-manifest.json").read_bytes()
            signature = base64.b64decode(
                (release / finalize_linux_release.SIGNATURE_NAME).read_text().strip(),
                validate=True,
            )
            private_key.public_key().verify(signature, manifest_bytes)
            self.assertTrue(manifest["signed"])
            self.assertEqual(revision, manifest["source_revision"])
            self.assertEqual(2, len(manifest["artifacts"]))
            self.assertEqual(
                public_path.read_bytes(),
                (release / finalize_linux_release.PUBLIC_KEY_NAME).read_bytes(),
            )
            parsed = json.loads(manifest_bytes)
            self.assertEqual("ed25519", parsed["signing"]["method"])

    def test_payload_scan_rejects_pyav_and_gpl_codec_libraries(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "_internal" / "av.libs").mkdir(parents=True)
            (root / "_internal" / "av.libs" / "libx264.so").write_bytes(b"library")

            findings = finalize_linux_release._forbidden_payload_paths(root)

        self.assertTrue(any("av.libs" in finding for finding in findings))
        self.assertTrue(any("libx264" in finding for finding in findings))

    def test_payload_inspection_resolves_artifact_before_changing_cwd(self) -> None:
        completed = mock.Mock(returncode=0, stderr="")
        relative_artifact = Path("dist/release/0.1.0/example.deb")

        with mock.patch.object(
            finalize_linux_release.subprocess,
            "run",
            return_value=completed,
        ) as run:
            result = finalize_linux_release._verify_artifact_payload(relative_artifact)

        command = run.call_args.args[0]
        self.assertTrue(Path(command[2]).is_absolute())
        self.assertEqual(relative_artifact.resolve(), Path(command[2]))
        self.assertTrue(result["pyav_absent"])

    def test_private_key_must_match_pinned_public_key(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = Ed25519PrivateKey.generate()
            second = Ed25519PrivateKey.generate()
            private_path = root / "private.pem"
            public_path = root / "public.pem"
            private_path.write_bytes(
                first.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            public_path.write_bytes(
                second.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )

            private = finalize_linux_release._load_private_key(private_path)
            _public, public_pem = finalize_linux_release._load_public_key(public_path)
            derived = private.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )

        self.assertNotEqual(public_pem, derived)


if __name__ == "__main__":
    unittest.main()
