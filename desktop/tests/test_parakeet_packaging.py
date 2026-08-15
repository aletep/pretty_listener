from __future__ import annotations

import importlib.util
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


release_tools = _load("release_tools", PACKAGING / "release_tools.py")
register_runtime = _load(
    "register_parakeet_runtime", PACKAGING / "register_parakeet_runtime.py"
)


class ParakeetPackagingTest(unittest.TestCase):
    def _manifest(self, path: Path) -> None:
        path.write_text(
            json.dumps(
                {
                    **release_tools.PARAKEET_RUNTIME_METADATA,
                    "targets": {
                        "linux-x64-cpu": {
                            "release_ready": False,
                            "reason": "not reviewed",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    def test_unregistered_release_target_fails_closed(self) -> None:
        manifest = PACKAGING / "parakeet-runtime-manifest.json"
        with self.assertRaisesRegex(RuntimeError, "blocked"):
            release_tools.verify_parakeet_runtime_bundle(
                "linux-x64-cpu",
                manifest,
                Path("/runtime-is-not-read-before-ready-check"),
            )

    def test_linux_release_can_omit_unregistered_parakeet_runtime(self) -> None:
        release_tools.check_linux_release_input_readiness(
            PACKAGING / "ffmpeg-manifest.json",
            PACKAGING / "linuxdeploy-manifest.json",
            include_parakeet=False,
            parakeet_manifest_path=PACKAGING / "parakeet-runtime-manifest.json",
        )

        with self.assertRaisesRegex(RuntimeError, "blocked"):
            release_tools.check_linux_release_input_readiness(
                PACKAGING / "ffmpeg-manifest.json",
                PACKAGING / "linuxdeploy-manifest.json",
                include_parakeet=True,
                parakeet_manifest_path=PACKAGING / "parakeet-runtime-manifest.json",
            )

    def test_registration_verification_and_staging_are_hash_bound(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            executable = runtime / "bin" / "nemo-speech"
            library = runtime / "lib" / "libnemo.so"
            license_file = runtime / "share/licenses/nemo-speech/LICENSE"
            notice_file = runtime / "share/licenses/nemo-speech/NOTICE"
            third_party_file = (
                runtime
                / "share/licenses/nemo-speech/THIRD_PARTY_NOTICES.md"
            )
            executable.parent.mkdir(parents=True)
            library.parent.mkdir(parents=True)
            license_file.parent.mkdir(parents=True)
            executable.write_bytes(b"runtime executable")
            library.write_bytes(b"runtime library")
            license_file.write_bytes(b"Apache-2.0")
            notice_file.write_bytes(b"notice")
            third_party_file.write_bytes(b"third-party notices")
            binary_archive = root / "runtime.tar.gz"
            source_archive = root / "source.tar.gz"
            binary_archive.write_bytes(b"binary archive")
            source_archive.write_bytes(b"source archive")
            runtime_files = {
                path.relative_to(runtime).as_posix(): {
                    "size": path.stat().st_size,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
                for path in sorted(runtime.rglob("*"))
                if path.is_file()
            }
            receipt = {
                "schema_version": 1,
                "target": "linux-x64-cpu",
                "runtime_source_revision": release_tools.PARAKEET_RUNTIME_METADATA[
                    "runtime_source_revision"
                ],
                "ggml_source_revision": release_tools.PARAKEET_RUNTIME_METADATA[
                    "ggml_source_revision"
                ],
                "sentencepiece_source_revision": (
                    release_tools.PARAKEET_RUNTIME_METADATA[
                        "sentencepiece_source_revision"
                    ]
                ),
                "source_date_epoch": 1_786_037_794,
                "builder_image": release_tools.PARAKEET_LINUX_BUILDER_IMAGE,
                "build_configuration": (
                    release_tools.PARAKEET_LINUX_BUILD_CONFIGURATION
                ),
                "toolchain": {
                    "compiler": "gcc 14.2.1",
                    "cmake": "4.4.2",
                    "build_tool": "GNU Make 4.2.1",
                    "libc": "glibc 2.28",
                    "required_glibc": "GLIBC_2.14",
                    "required_glibcxx": "GLIBCXX_3.4.22",
                    "ggml_build_commit": "c03b4e2",
                    "archive_python": "Python 3.12.13",
                    "archive_xz": "xz (XZ Utils) 5.2.4",
                },
                "runtime_files": runtime_files,
                "runtime_archive": {
                    "name": binary_archive.name,
                    "size": binary_archive.stat().st_size,
                    "sha256": hashlib.sha256(binary_archive.read_bytes()).hexdigest(),
                },
                "source_archive": {
                    "name": source_archive.name,
                    "size": source_archive.stat().st_size,
                    "sha256": hashlib.sha256(source_archive.read_bytes()).hexdigest(),
                },
            }
            build_receipt = root / "build-receipt.json"
            build_receipt.write_text(json.dumps(receipt), encoding="utf-8")
            manifest = root / "manifest.json"
            self._manifest(manifest)

            register_runtime.register_runtime(
                manifest,
                "linux-x64-cpu",
                runtime,
                binary_archive,
                "https://example.test/runtime.tar.gz",
                source_archive,
                "https://example.test/source.tar.gz",
                release_tools.PARAKEET_LINUX_BUILD_CONFIGURATION,
                build_receipt,
            )
            verified = release_tools.verify_parakeet_runtime_bundle(
                "linux-x64-cpu", manifest, runtime
            )
            staged = root / "staged"
            bundle_manifest = release_tools.stage_parakeet_runtime_bundle(
                "linux-x64-cpu", manifest, runtime, staged
            )
            staged_manifest_exists = (staged / "bundle-manifest.json").is_file()
            library.write_bytes(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                release_tools.verify_parakeet_runtime_bundle(
                    "linux-x64-cpu", manifest, runtime
                )

        self.assertTrue(verified["release_ready"])
        self.assertEqual("linux-x64-cpu", bundle_manifest["target"])
        self.assertTrue(staged_manifest_exists)

    def test_registration_rejects_unreviewed_linux_toolchain(self) -> None:
        receipt = {
            "schema_version": 1,
            "target": "linux-x64-cpu",
            "runtime_source_revision": release_tools.PARAKEET_RUNTIME_METADATA[
                "runtime_source_revision"
            ],
            "ggml_source_revision": release_tools.PARAKEET_RUNTIME_METADATA[
                "ggml_source_revision"
            ],
            "sentencepiece_source_revision": release_tools.PARAKEET_RUNTIME_METADATA[
                "sentencepiece_source_revision"
            ],
            "source_date_epoch": release_tools.PARAKEET_LINUX_SOURCE_DATE_EPOCH,
            "builder_image": release_tools.PARAKEET_LINUX_BUILDER_IMAGE,
            "build_configuration": release_tools.PARAKEET_LINUX_BUILD_CONFIGURATION,
            "toolchain": {
                "compiler": "gcc 11.4.0",
                "cmake": "3.26.0",
                "build_tool": "GNU Make 4.2.1",
                "libc": "glibc 2.28",
                "required_glibc": "GLIBC_2.14",
                "required_glibcxx": "GLIBCXX_3.4.22",
                "ggml_build_commit": "c03b4e2",
                "archive_python": "Python 3.12.13",
                "archive_xz": "xz (XZ Utils) 5.2.4",
            },
            "runtime_files": {"bin/nemo-speech": {"size": 1, "sha256": "a" * 64}},
            "runtime_archive": {"name": "runtime.tar.xz", "size": 1, "sha256": "b" * 64},
            "source_archive": {"name": "source.tar.xz", "size": 1, "sha256": "c" * 64},
        }

        with self.assertRaisesRegex(RuntimeError, "GCC 13"):
            release_tools.validate_parakeet_build_receipt(
                "linux-x64-cpu", receipt
            )

        receipt["toolchain"]["compiler"] = "gcc 14.2.1"
        receipt["toolchain"]["ggml_build_commit"] = "c03b4e2-dirty"
        with self.assertRaisesRegex(RuntimeError, "clean pinned GGML"):
            release_tools.validate_parakeet_build_receipt(
                "linux-x64-cpu", receipt
            )

        receipt["toolchain"]["ggml_build_commit"] = "c03b4e2"
        receipt["toolchain"]["required_glibcxx"] = "GLIBCXX_3.4.31"
        with self.assertRaisesRegex(RuntimeError, "unsupported GLIBCXX"):
            release_tools.validate_parakeet_build_receipt(
                "linux-x64-cpu", receipt
            )

    def test_pyinstaller_verifies_runtime_when_platform_builder_stages_it(self) -> None:
        spec = (PACKAGING / "pretty_listener.spec").read_text(encoding="utf-8")
        self.assertIn("PRETTY_LISTENER_PARAKEET_RUNTIME_DIR", spec)
        self.assertIn("bundle-manifest.json", spec)
        for script_name in ("build-linux.sh", "build-macos.sh", "build-windows.ps1"):
            script = (PACKAGING / script_name).read_text(encoding="utf-8")
            self.assertIn("stage-parakeet-runtime", script)
        linux = (PACKAGING / "build-linux.sh").read_text(encoding="utf-8")
        self.assertIn("PRETTY_LISTENER_INCLUDE_PARAKEET_RUNTIME", linux)
        self.assertIn("check-linux-release-inputs", linux)

    def test_linux_source_builder_is_pinned_and_offline_during_compile(self) -> None:
        script = (
            PACKAGING / "vendor" / "build-parakeet-linux.sh"
        ).read_text(encoding="utf-8")

        self.assertRegex(script, r'BUILDER_IMAGE="[^\"]+@sha256:[0-9a-f]{64}"')
        self.assertIn('SOURCE_REVISION=5be7bfb104802131e61fe679b3f1401b27270216', script)
        self.assertIn('GGML_REVISION=c03b4e2bcece5134827881af90242086daf75be5', script)
        self.assertIn(
            'SENTENCEPIECE_REVISION=17d7580d6407802f85855d2cc9190634e2c95624',
            script,
        )
        self.assertGreaterEqual(script.count("buildah run --network none"), 3)
        self.assertIn('-G "Unix Makefiles"', script)
        self.assertNotIn("/src/scripts/build_sentencepiece_static.sh", script)
        self.assertIn("python3 /package_source_build.py archive", script)
        self.assertNotIn(
            'python3 "$ROOT/packaging/vendor/package_source_build.py" archive',
            script,
        )


if __name__ == "__main__":
    unittest.main()
