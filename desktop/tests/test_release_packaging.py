from __future__ import annotations

import importlib.util
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PACKAGING_DIR = ROOT / "packaging"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


nvidia_runtime = load_module(
    "nvidia_runtime", PACKAGING_DIR / "nvidia_runtime.py"
)
frozen_payload = load_module(
    "frozen_payload", PACKAGING_DIR / "frozen_payload.py"
)
release_tools = load_module("release_tools", PACKAGING_DIR / "release_tools.py")
finalize_release = load_module(
    "finalize_release", PACKAGING_DIR / "finalize_release.py"
)
register_ffmpeg = load_module(
    "register_ffmpeg_bundle", PACKAGING_DIR / "register_ffmpeg_bundle.py"
)
fetch_ffmpeg = load_module(
    "fetch_ffmpeg_bundle", PACKAGING_DIR / "fetch_ffmpeg_bundle.py"
)
fetch_linuxdeploy = load_module(
    "fetch_linuxdeploy", PACKAGING_DIR / "fetch_linuxdeploy.py"
)
stage_package = load_module("stage_package", PACKAGING_DIR / "stage_package.py")


class ReleasePackagingTest(unittest.TestCase):
    SOURCE_REVISION = "1" * 40
    RELEASE_CLOUD_CONFIG = {
        "schema_version": 1,
        "api_base_url": "https://api.pretty-listener.com",
        "oidc_issuer": "https://identity.pretty-listener.com/realms/app",
        "oidc_client_id": "pretty-listener-desktop",
    }

    @staticmethod
    def _write_self_test_reports(release_dir: Path) -> None:
        for name, capabilities in finalize_release.self_test_expectations().items():
            capabilities = dict(capabilities)
            capabilities["source_revision"] = ReleasePackagingTest.SOURCE_REVISION
            capabilities["bundled_ffmpeg"] = True
            capabilities["bundled_ffprobe"] = True
            (release_dir / name).write_text(
                json.dumps(
                    {
                        "success": True,
                        "version": "1.2.3",
                        "frozen": True,
                        "capabilities": capabilities,
                        "cloud_config": ReleasePackagingTest.RELEASE_CLOUD_CONFIG,
                    }
                ),
                encoding="utf-8",
            )
        ReleasePackagingTest._write_signing_reports(release_dir)

    @staticmethod
    def _write_nvidia_self_test_reports(release_dir: Path) -> None:
        for name, capabilities in finalize_release.nvidia_self_test_expectations().items():
            capabilities = dict(capabilities)
            capabilities["source_revision"] = ReleasePackagingTest.SOURCE_REVISION
            capabilities["bundled_ffmpeg"] = True
            capabilities["bundled_ffprobe"] = True
            (release_dir / name).write_text(
                json.dumps(
                    {
                        "success": True,
                        "version": "1.2.3",
                        "frozen": True,
                        "capabilities": capabilities,
                        "cloud_config": ReleasePackagingTest.RELEASE_CLOUD_CONFIG,
                    }
                ),
                encoding="utf-8",
            )
        release_tools.write_signing_report(
            release_dir / "signing-windows-nvidia.json",
            "windows",
            "authenticode-sha256-rfc3161",
            "b" * 40,
            [
                release_dir / "PrettyListener-1.2.3-nvidia-windows-x64.exe",
                release_dir / "PrettyListener-1.2.3-nvidia-windows-x64-setup.exe",
            ],
        )

    @staticmethod
    def _write_signing_reports(release_dir: Path) -> None:
        release_tools.write_signing_report(
            release_dir / "signing-windows.json",
            "windows",
            "authenticode-sha256-rfc3161",
            "a" * 40,
            [
                release_dir / "PrettyListener-1.2.3-windows-x64.exe",
                release_dir / "PrettyListener-1.2.3-windows-x64-setup.exe",
            ],
        )
        for architecture in ("arm64", "x86_64"):
            notary_results = []
            for kind in ("app", "dmg"):
                path = release_dir / f"notary-{kind}-{architecture}.json"
                path.write_text(
                    json.dumps(
                        {
                            "status": "Accepted",
                            "id": f"fixture-{kind}-{architecture}",
                        }
                    ),
                    encoding="utf-8",
                )
                notary_results.append(path)
            release_tools.write_signing_report(
                release_dir / f"signing-macos-{architecture}.json",
                "macos",
                "apple-developer-id-notarized",
                "Developer ID Application: Pretty Listener Fixture (FIXTURE123)",
                [release_dir / f"PrettyListener-1.2.3-macos-{architecture}.dmg"],
                notary_results,
            )
            for path in notary_results:
                path.unlink()

    @staticmethod
    def _write_ffmpeg_manifest(root: Path) -> Path:
        def target(name: str) -> dict[str, object]:
            executable_suffix = ".exe" if name.startswith("windows-") else ""
            return {
                "version": "7.1",
                "binary_archive_url": "https://example.test/ffmpeg.zip",
                "binary_archive_size": 1,
                "binary_archive_sha256": "a" * 64,
                "source_archive_url": (
                    "https://example.test/source/" + "1" * 40 + ".tar.xz"
                ),
                "source_archive_size": 1,
                "source_revision": "1" * 40,
                "source_archive_sha256": "b" * 64,
                "build_recipe_archive_url": (
                    "https://example.test/build-recipe/" + "2" * 40 + ".tar.xz"
                ),
                "build_recipe_archive_size": 1,
                "build_recipe_revision": "2" * 40,
                "build_recipe_archive_sha256": "e" * 64,
                "license": "LGPL-2.1-or-later",
                "build_configuration": "--disable-gpl",
                "files": {
                    f"ffmpeg{executable_suffix}": "c" * 64,
                    f"ffprobe{executable_suffix}": "d" * 64,
                },
            }
        manifest_path = root / "ffmpeg-manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "targets": {
                        name: target(name) for name in finalize_release.FFMPEG_TARGETS
                    },
                }
            ),
            encoding="utf-8",
        )
        return manifest_path

    @staticmethod
    def _write_parakeet_runtime_manifest(root: Path) -> Path:
        def target(name: str) -> dict[str, object]:
            executable_suffix = ".exe" if name.startswith("windows-") else ""
            files = {
                f"bin/nemo-speech{executable_suffix}": {
                    "size": 1,
                    "sha256": "c" * 64,
                },
                "share/licenses/nemo-speech/LICENSE": {
                    "size": 1,
                    "sha256": "d" * 64,
                },
                "share/licenses/nemo-speech/NOTICE": {
                    "size": 1,
                    "sha256": "e" * 64,
                },
                "share/licenses/nemo-speech/THIRD_PARTY_NOTICES.md": {
                    "size": 1,
                    "sha256": "f" * 64,
                },
            }
            receipt = {
                "schema_version": 1,
                "target": name,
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
                "builder_image": (
                    release_tools.PARAKEET_LINUX_BUILDER_IMAGE
                    if name == "linux-x64-cpu"
                    else "registry.example.test/parakeet@sha256:" + "1" * 64
                ),
                "build_configuration": (
                    release_tools.PARAKEET_LINUX_BUILD_CONFIGURATION
                    if name == "linux-x64-cpu"
                    else "native cpu-asr fixture"
                ),
                "toolchain": {
                    "compiler": "gcc 14.2.1" if name.startswith("linux-") else "native 1",
                    "cmake": "4.0.0",
                    "build_tool": "make 4.2.1",
                    "libc": "glibc 2.28",
                    "required_glibc": "GLIBC_2.14",
                    "required_glibcxx": "GLIBCXX_3.4.22",
                    "ggml_build_commit": "c03b4e2",
                    "archive_python": "Python 3.12.13",
                    "archive_xz": "xz (XZ Utils) 5.2.4",
                },
                "runtime_files": files,
                "runtime_archive": {
                    "name": "nemo-speech.tar.gz",
                    "size": 1,
                    "sha256": "a" * 64,
                },
                "source_archive": {
                    "name": "nemo-source.tar.gz",
                    "size": 1,
                    "sha256": "b" * 64,
                },
            }
            return {
                "release_ready": True,
                "binary_archive_url": "https://example.test/nemo-speech.tar.gz",
                "binary_archive_sha256": "a" * 64,
                "source_archive_url": "https://example.test/nemo-source.tar.gz",
                "source_archive_sha256": "b" * 64,
                "build_configuration": receipt["build_configuration"],
                "license": "Apache-2.0",
                "build_receipt": receipt,
                "build_receipt_sha256": release_tools.canonical_json_sha256(
                    receipt
                ),
                "files": files,
            }
        manifest_path = root / "parakeet-runtime-manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    **release_tools.PARAKEET_RUNTIME_METADATA,
                    "targets": {
                        name: target(name)
                        for name in finalize_release.PARAKEET_RUNTIME_TARGETS
                    },
                }
            ),
            encoding="utf-8",
        )
        return manifest_path

    def test_project_version_comes_from_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "pyproject.toml").write_text(
                '[project]\nname = "probe"\nversion = "9.8.7"\n',
                encoding="utf-8",
            )

            self.assertEqual("9.8.7", release_tools.project_version(root))

    def test_flat_source_layout_preserves_public_package_name(self) -> None:
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

        self.assertIn('packages = ["pretty_listener"]', pyproject)
        self.assertIn('package-dir = {pretty_listener = "."}', pyproject)
        self.assertIn('"benchmark_fixtures/summary/*.json"', pyproject)
        self.assertTrue((ROOT / "__init__.py").is_file())

    def test_installed_package_data_is_required_and_hash_bound(self) -> None:
        relative_path = release_tools.REQUIRED_INSTALLED_PACKAGE_DATA[0]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_root = root / "source"
            package_root = root / "installed" / "pretty_listener"
            source_path = source_root.joinpath(*relative_path.parts)
            installed_path = package_root.joinpath(*relative_path.parts)
            source_path.parent.mkdir(parents=True)
            installed_path.parent.mkdir(parents=True)
            source_path.write_bytes(b'{"schema_version": 1}\n')
            installed_path.write_bytes(source_path.read_bytes())

            release_tools.verify_installed_package_data(package_root, source_root)

            installed_path.unlink()
            with self.assertRaisesRegex(
                RuntimeError, "installed package data is missing"
            ):
                release_tools.verify_installed_package_data(package_root, source_root)

            installed_path.write_bytes(b'{"schema_version": 2}\n')
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                release_tools.verify_installed_package_data(package_root, source_root)

    def test_architecture_check_rejects_32_bit_python(self) -> None:
        with (
            mock.patch.object(release_tools.platform, "machine", return_value="AMD64"),
            mock.patch.object(release_tools.struct, "calcsize", return_value=4),
        ):
            with self.assertRaisesRegex(RuntimeError, "64-bit Python"):
                release_tools.verify_architecture("x86_64")

    def test_pyinstaller_spec_bundles_runtime_icon_and_macos_version(self) -> None:
        source = (PACKAGING_DIR / "pretty_listener.spec").read_text(encoding="utf-8")

        self.assertIn('"pretty-listener.png"', source)
        self.assertIn("version=project_version", source)
        self.assertIn("stage_flat_package", source)
        self.assertIn('"backports.tarfile"', source)
        self.assertIn('"community_worker.py"', source)
        self.assertIn('collect_all("keyring")', source)
        self.assertIn('"PyJWT"', source)
        self.assertIn('os.environ["PRETTY_LISTENER_CLOUD_CONFIG"]', source)
        self.assertIn('(str(cloud_config_path), ".")', source)
        self.assertIn("load_release_cloud_config(cloud_config_path)", source)

        ctranslate_hook = (PACKAGING_DIR / "hooks" / "hook-ctranslate2.py").read_text(
            encoding="utf-8"
        )
        llama_hook = (PACKAGING_DIR / "hooks" / "hook-llama_cpp.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('collect_dynamic_libs("ctranslate2")', ctranslate_hook)
        self.assertIn('collect_all("llama_cpp")', llama_hook)
        self.assertIn("without_external_nvidia_runtime(a.binaries)", source)
        self.assertIn(
            'excludes=["av", "diskcache", "pytest", "tkinter"]',
            source,
        )
        self.assertIn("verify_no_forbidden_pyav_entries", source)

    def test_pyinstaller_keeps_cuda_backend_but_excludes_nvidia_runtime(self) -> None:
        entries = [
            ("llama_cpp/lib/libggml-cuda.so", "/wheel/libggml-cuda.so", "BINARY"),
            ("libcublas.so.12", "/usr/local/cuda/lib64/libcublas.so.12", "BINARY"),
            ("cudart64_12.dll", "C:/CUDA/bin/cudart64_12.dll", "BINARY"),
            ("ctranslate2/cudnn64_9.dll", "/wheel/cudnn64_9.dll", "BINARY"),
            ("libnppc.so.12", "/usr/local/cuda/lib64/libnppc.so.12", "BINARY"),
            ("nvrtc64_124_0.dll", "C:/CUDA/bin/nvrtc64_124_0.dll", "BINARY"),
            ("libnccl.so.2", "/usr/lib/libnccl.so.2", "BINARY"),
        ]

        filtered = nvidia_runtime.without_external_nvidia_runtime(entries)

        self.assertEqual([entries[0]], filtered)

    def test_packaged_payload_verifier_rejects_cuda_runtime_library(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            backend = root / "llama_cpp" / "lib" / "libggml-cuda.so"
            backend.parent.mkdir(parents=True)
            backend.write_bytes(b"application backend")
            nvidia_runtime.verify_no_external_nvidia_runtime(root)

            runtime_library = root / "libcublas.so.12"
            runtime_library.write_bytes(b"external runtime")
            with self.assertRaisesRegex(RuntimeError, "libcublas.so.12"):
                nvidia_runtime.verify_no_external_nvidia_runtime(root)

            runtime_library.unlink()
            runtime_library.symlink_to("missing-libcublas.so.12")
            with self.assertRaisesRegex(RuntimeError, "libcublas.so.12"):
                nvidia_runtime.verify_no_external_nvidia_runtime(root)

    def test_pyav_payload_verifiers_fail_closed_on_package_and_codecs(self) -> None:
        accepted = [
            ("bin/ffmpeg", "/verified/ffmpeg", "BINARY"),
            ("faster_whisper/audio.py", "/source/audio.py", "PYMODULE"),
        ]
        frozen_payload.verify_no_forbidden_pyav_entries(accepted)
        for forbidden in (
            "av/audio/resampler.pyd",
            "av.libs/libavcodec-private.so",
            "libx264-164.so",
            "libx265.dll",
        ):
            with self.subTest(forbidden=forbidden):
                with self.assertRaisesRegex(RuntimeError, "excluded PyAV"):
                    frozen_payload.verify_no_forbidden_pyav_entries(
                        [(forbidden, f"/wheel/{forbidden}", "BINARY")]
                    )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "bin").mkdir()
            (root / "bin" / "ffmpeg").write_bytes(b"verified")
            frozen_payload.verify_no_forbidden_pyav(root)
            codec = root / "_internal" / "av.libs" / "libx265-private.so"
            codec.parent.mkdir(parents=True)
            codec.write_bytes(b"forbidden")
            with self.assertRaisesRegex(RuntimeError, "av.libs"):
                frozen_payload.verify_no_forbidden_pyav(root)

    def test_linux_and_windows_release_flavors_are_explicit(self) -> None:
        linux = (PACKAGING_DIR / "build-linux.sh").read_text(encoding="utf-8")
        windows = (PACKAGING_DIR / "build-windows.ps1").read_text(encoding="utf-8")
        macos = (PACKAGING_DIR / "build-macos.sh").read_text(encoding="utf-8")
        linux_launcher = (
            PACKAGING_DIR / "linux" / "pretty-listener-launcher"
        ).read_text(encoding="utf-8")
        manifest = json.loads(
            (PACKAGING_DIR / "llama-cuda-wheel-manifest.json").read_text(
                encoding="utf-8"
            )
        )

        self.assertIn("PRETTY_LISTENER_SUMMARY_ACCELERATOR", linux)
        self.assertIn("fetch_linuxdeploy.py", linux)
        self.assertIn("verify-llama-cuda-wheel", linux)
        self.assertLess(
            linux.index("verify-llama-cuda-wheel"),
            linux.index("docker build"),
        )
        self.assertIn("--force-reinstall --no-deps", linux)
        self.assertGreaterEqual(
            linux.count("verify-no-bundled-nvidia-runtime"),
            2,
        )
        self.assertIn("[switch]$Nvidia", windows)
        self.assertIn("verify-llama-cuda-wheel", windows)
        self.assertLess(
            windows.index("verify-llama-cuda-wheel"),
            windows.index("-m pip install"),
        )
        self.assertIn("--force-reinstall --no-deps", windows)
        self.assertIn("verify-no-bundled-nvidia-runtime", windows)
        self.assertGreaterEqual(linux.count("verify-no-bundled-pyav"), 2)
        self.assertIn("verify-no-bundled-pyav", windows)
        self.assertIn("verify-no-bundled-pyav", macos)
        self.assertIn("CUDA_PATH", linux_launcher)
        self.assertIn("CUDA_HOME", linux_launcher)
        self.assertIn("LD_LIBRARY_PATH", linux_launcher)
        self.assertEqual("0.3.25", manifest["package_version"])
        self.assertEqual("12.4", manifest["cuda_toolkit_version"])

    def test_linux_release_builder_images_are_digest_pinned(self) -> None:
        linux = (PACKAGING_DIR / "build-linux.sh").read_text(encoding="utf-8")
        dockerfile = (PACKAGING_DIR / "linux" / "Dockerfile").read_text(
            encoding="utf-8"
        )

        self.assertNotIn('BASE_IMAGE="ubuntu:22.04"', linux)
        self.assertRegex(linux, r"ubuntu:22\.04@sha256:[0-9a-f]{64}")
        self.assertRegex(dockerfile, r"ubuntu:22\.04@sha256:[0-9a-f]{64}")

    def test_tracked_linuxdeploy_input_is_immutable_and_exact(self) -> None:
        manifest = release_tools.load_linuxdeploy_manifest(
            PACKAGING_DIR / "linuxdeploy-manifest.json"
        )

        self.assertEqual(19_421_688, manifest["size"])
        self.assertEqual(
            "c20cd71e3a4e3b80c3483cef793cda3f4e990aca14014d23c544ca3ce1270b4d",
            manifest["sha256"],
        )
        self.assertEqual(62_367, manifest["source_archive_size"])
        self.assertEqual(
            "adb33f7dcbd75566706fb713ad17c53a335f0a9108c1e9dd2ed6479b81d6b7d0",
            manifest["source_archive_sha256"],
        )

    def test_linuxdeploy_fetch_rejects_changed_existing_tool(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            supplied = root / "supplied.AppImage"
            supplied.write_bytes(b"reviewed linuxdeploy")
            output = root / "linuxdeploy-x86_64.AppImage"
            manifest = {
                **release_tools.LINUXDEPLOY_METADATA,
                "filename": output.name,
                "url": (
                    "https://example.test/releases/1-alpha-20251107-1/"
                    + output.name
                ),
                "size": supplied.stat().st_size,
                "sha256": release_tools.sha256(supplied),
                "source_archive_url": (
                    "https://example.test/source/"
                    + release_tools.LINUXDEPLOY_METADATA["source_revision"]
                    + ".tar.gz"
                ),
                "source_archive_size": 1,
                "source_archive_sha256": "a" * 64,
                "license": "MIT",
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            fetched = fetch_linuxdeploy.fetch_linuxdeploy(
                manifest_path, output, supplied
            )
            self.assertEqual(manifest["sha256"], fetched["sha256"])
            output.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                fetch_linuxdeploy.fetch_linuxdeploy(manifest_path, output, supplied)

    def test_all_native_builders_require_production_cloud_config(self) -> None:
        for name in ("build-linux.sh", "build-macos.sh", "build-windows.ps1"):
            with self.subTest(builder=name):
                source = (PACKAGING_DIR / name).read_text(encoding="utf-8")
                self.assertIn("PRETTY_LISTENER_RELEASE_API_BASE_URL", source)
                self.assertIn("PRETTY_LISTENER_RELEASE_OIDC_ISSUER", source)
                self.assertIn("validate-cloud-config", source)
                self.assertIn("write-cloud-config", source)
                self.assertIn("PRETTY_LISTENER_CLOUD_CONFIG", source)

    def test_windows_and_macos_builders_fail_closed_on_native_signing(self) -> None:
        windows = (PACKAGING_DIR / "build-windows.ps1").read_text(encoding="utf-8")
        installer = (
            PACKAGING_DIR / "windows" / "PrettyListener.iss"
        ).read_text(encoding="utf-8")
        signer = (
            PACKAGING_DIR / "windows" / "sign-artifact.ps1"
        ).read_text(encoding="utf-8")
        macos = (PACKAGING_DIR / "build-macos.sh").read_text(encoding="utf-8")
        notarizer = (
            PACKAGING_DIR / "macos" / "sign-and-notarize.sh"
        ).read_text(encoding="utf-8")

        self.assertIn("-CheckConfiguration", windows)
        self.assertIn("PRETTY_LISTENER_WINDOWS_CERTIFICATE_SHA1", signer)
        self.assertIn("/fd", signer)
        self.assertIn("/tr", signer)
        self.assertIn("/tw", signer)
        self.assertIn("Get-AuthenticodeSignature", signer)
        self.assertIn("TimeStamperCertificate", signer)
        self.assertIn("SignerCertificate.Thumbprint", signer)
        self.assertIn("SignedUninstaller=yes", installer)
        self.assertIn("SignTool=prettylistenersign", installer)
        self.assertIn("signing-windows$FlavorSuffix.json", windows)
        self.assertIn('"$SIGN_AND_NOTARIZE" check', macos)
        self.assertIn("--options runtime", notarizer)
        self.assertIn("notarytool submit", notarizer)
        self.assertIn("stapler staple", notarizer)
        self.assertIn("spctl --assess", notarizer)
        self.assertIn("signing-macos-${EXPECTED_ARCH}.json", macos)

    def test_native_builders_check_consumed_release_inputs_before_expensive_work(self) -> None:
        cases = {
            "build-linux.sh": ("check-linux-release-inputs", "docker build"),
            "build-macos.sh": ("check-release-inputs", "-m pip install"),
            "build-windows.ps1": ("check-release-inputs", "-m pip install"),
        }
        for name, (readiness_gate, expensive_step) in cases.items():
            with self.subTest(builder=name):
                source = (PACKAGING_DIR / name).read_text(encoding="utf-8")
                self.assertLess(
                    source.index(readiness_gate),
                    source.index(expensive_step),
                )
                self.assertIn("--ffmpeg-manifest", source)
                self.assertIn("--parakeet-runtime-manifest", source)
        windows = (PACKAGING_DIR / "build-windows.ps1").read_text(encoding="utf-8")
        self.assertNotIn("AllowDirty", windows)
        self.assertIn("release_tools.py check-clean", windows)

    def test_loopback_oidc_does_not_register_an_os_url_protocol(self) -> None:
        linux_entry = (
            PACKAGING_DIR / "linux" / "pretty-listener.desktop"
        ).read_text(encoding="utf-8")
        windows_installer = (
            PACKAGING_DIR / "windows" / "PrettyListener.iss"
        ).read_text(encoding="utf-8")
        macos_spec = (PACKAGING_DIR / "pretty_listener.spec").read_text(
            encoding="utf-8"
        )
        keycloak = json.loads(
            (ROOT.parent / "infra" / "keycloak" / "pretty-listener-realm.json")
            .read_text(encoding="utf-8")
        )
        desktop_client = next(
            client
            for client in keycloak["clients"]
            if client["clientId"] == "pretty-listener-desktop"
        )

        self.assertEqual(["http://127.0.0.1:*"], desktop_client["redirectUris"])
        self.assertNotIn("MimeType=x-scheme-handler/", linux_entry)
        self.assertNotIn("%u", linux_entry)
        self.assertNotIn("URL Protocol", windows_installer)
        self.assertNotIn("CFBundleURLTypes", macos_spec)

    def test_release_cloud_config_writer_is_https_only_and_secret_free(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "cloud-config.json"
            written = release_tools.write_release_cloud_config(
                output,
                "https://API.Release-Fixture.dev/v1/",
                "https://Identity.Release-Fixture.dev/realms/app/",
                "pretty-listener-desktop",
            )

            self.assertEqual(
                {
                    "schema_version": 1,
                    "api_base_url": "https://api.release-fixture.dev/v1",
                    "oidc_issuer": "https://identity.release-fixture.dev/realms/app",
                    "oidc_client_id": "pretty-listener-desktop",
                },
                written,
            )
            self.assertEqual(written, release_tools.load_release_cloud_config(output))
            self.assertEqual(
                release_tools.CLOUD_CONFIG_KEYS,
                set(json.loads(output.read_text(encoding="utf-8"))),
            )

        for invalid in (
            "http://api.example.com",
            "https://127.0.0.1:8443",
            "https://api.example.invalid",
            "https://api.pretty-listener.example",
            "https://api.pretty-listener.test",
            "https://api.example.com",
            "https://user:secret@api.example.com",
            "https://api.example.com?token=secret",
        ):
            with self.subTest(url=invalid), self.assertRaises(RuntimeError):
                release_tools.validate_release_cloud_config(
                    {
                        **self.RELEASE_CLOUD_CONFIG,
                        "api_base_url": invalid,
                    }
                )

    def test_tracked_release_inputs_report_remaining_blocked_platforms(self) -> None:
        with self.assertRaises(RuntimeError) as raised:
            release_tools.check_release_input_readiness(
                PACKAGING_DIR / "ffmpeg-manifest.json",
                PACKAGING_DIR / "parakeet-runtime-manifest.json",
            )

        detail = str(raised.exception)
        for target in (
            "macos-arm64",
            "macos-x86_64",
            *release_tools.PARAKEET_RELEASE_TARGETS,
        ):
            self.assertIn(target, detail)
        self.assertNotIn("FFmpeg metadata is incomplete for windows-x64", detail)
        self.assertNotIn("FFmpeg metadata is incomplete for linux-x64", detail)

    def test_tracked_windows_linux_ffmpeg_provenance_is_exact(self) -> None:
        manifest = json.loads(
            (PACKAGING_DIR / "ffmpeg-manifest.json").read_text(encoding="utf-8")
        )
        expected_archives = {
            "windows-x64": (
                148_269_505,
                "c3a5fa4cb2366bd02587d736b848b5f5d7f6010730fdbf9393f872874ad83ea9",
            ),
            "linux-x64": (
                114_227_180,
                "0d0f804441b8b28c985570e26f6c4ce9396a54e17bb3ba0427143a644bc424f4",
            ),
        }
        for target, (size, digest) in expected_archives.items():
            with self.subTest(target=target):
                value = manifest["targets"][target]
                release_tools.validate_ffmpeg_release_target(target, value)
                self.assertEqual(size, value["binary_archive_size"])
                self.assertEqual(digest, value["binary_archive_sha256"])
                self.assertEqual(
                    "e13b2e00e89dc8cdbb05cca7c22ebbbf8d9fd171",
                    value["source_revision"],
                )
                self.assertEqual(17_515_255, value["source_archive_size"])
                self.assertEqual(
                    "923ffd9992ca4ef51e6d6c078fbc123fb2bd603e94a3a42ba2c26681f3cc796c",
                    value["source_archive_sha256"],
                )
                self.assertEqual(
                    "2437e7b868da3c11872367b15f3c613b87c24819",
                    value["build_recipe_revision"],
                )
                self.assertEqual(101_760, value["build_recipe_archive_size"])
                self.assertEqual(
                    "f60b77676e5938a6e4767787b58f3703b6290bb9e3150fa339e218fc91c34430",
                    value["build_recipe_archive_sha256"],
                )

    def test_release_input_readiness_accepts_complete_immutable_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ffmpeg_manifest = self._write_ffmpeg_manifest(root)
            parakeet_manifest = self._write_parakeet_runtime_manifest(root)

            release_tools.check_release_input_readiness(
                ffmpeg_manifest,
                parakeet_manifest,
            )

    def test_ffmpeg_provenance_rejects_mutable_and_gpl_builds(self) -> None:
        target = {
            "version": "7.1",
            "binary_archive_url": "https://example.com/releases/latest/ffmpeg.zip",
            "binary_archive_size": 1,
            "binary_archive_sha256": "a" * 64,
            "source_archive_url": "https://example.com/source/" + "1" * 40 + ".tar.gz",
            "source_archive_size": 1,
            "source_revision": "1" * 40,
            "source_archive_sha256": "b" * 64,
            "build_recipe_archive_url": (
                "https://example.com/recipe/" + "2" * 40 + ".tar.gz"
            ),
            "build_recipe_archive_size": 1,
            "build_recipe_revision": "2" * 40,
            "build_recipe_archive_sha256": "e" * 64,
            "license": "LGPL-3.0-or-later",
            "build_configuration": "--disable-gpl",
            "files": {"ffmpeg": "c" * 64, "ffprobe": "d" * 64},
        }
        with self.assertRaisesRegex(RuntimeError, "latest URL"):
            release_tools.validate_ffmpeg_release_target("linux-x64", target)

        target["binary_archive_url"] = "https://example.com/releases/v7/ffmpeg.zip"
        target["build_configuration"] = "--enable-gpl"
        with self.assertRaisesRegex(RuntimeError, "GPL/nonfree"):
            release_tools.validate_ffmpeg_release_target("linux-x64", target)

    def test_ffmpeg_provenance_binds_source_and_build_recipe_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest = self._write_ffmpeg_manifest(Path(temp_dir))
            target = json.loads(manifest.read_text(encoding="utf-8"))["targets"][
                "linux-x64"
            ]

            target["source_revision"] = "3" * 40
            with self.assertRaisesRegex(RuntimeError, "source_revision"):
                release_tools.validate_ffmpeg_release_target("linux-x64", target)

            target["source_archive_url"] = (
                "https://example.test/source/" + "3" * 40 + ".tar.xz"
            )
            target["build_recipe_revision"] = "4" * 40
            with self.assertRaisesRegex(RuntimeError, "build_recipe_revision"):
                release_tools.validate_ffmpeg_release_target("linux-x64", target)

    def test_ffmpeg_bundle_operations_reject_unknown_manifest_schema(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = self._write_ffmpeg_manifest(root)
            raw = json.loads(manifest.read_text(encoding="utf-8"))
            raw["schema_version"] = 2
            manifest.write_text(json.dumps(raw), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "schema_version"):
                release_tools.verify_ffmpeg_bundle(
                    "linux-x64", manifest, root / "not-read"
                )

    def test_ffmpeg_verification_rejects_unregistered_payload_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            binary_dir = root / "bin"
            binary_dir.mkdir()
            (binary_dir / "ffmpeg").write_bytes(b"ffmpeg")
            (binary_dir / "ffprobe").write_bytes(b"ffprobe")
            manifest = self._write_ffmpeg_manifest(root)
            raw = json.loads(manifest.read_text(encoding="utf-8"))
            raw["targets"]["linux-x64"]["files"] = {
                name: release_tools.sha256(binary_dir / name)
                for name in ("ffmpeg", "ffprobe")
            }
            manifest.write_text(json.dumps(raw), encoding="utf-8")
            (binary_dir / "unreviewed-library.so").write_bytes(b"extra")

            with self.assertRaisesRegex(RuntimeError, "unregistered"):
                release_tools.verify_ffmpeg_bundle(
                    "linux-x64", manifest, binary_dir
                )

    def test_windows_runtime_hook_exposes_cuda_to_spawn_workers(self) -> None:
        hook = PACKAGING_DIR / "hooks" / "rthook_pretty_listener.py"
        handles_attribute = "_pretty_listener_dll_directory_handles"
        previous_handles = getattr(sys, handles_attribute, None)
        if hasattr(sys, handles_attribute):
            delattr(sys, handles_attribute)
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                cuda_root = Path(temp_dir) / "CUDA"
                cuda_bin = cuda_root / "bin"
                cuda_bin.mkdir(parents=True)
                handle = object()
                with (
                    mock.patch.object(sys, "platform", "win32"),
                    mock.patch.dict(
                        os.environ,
                        {"CUDA_HOME": str(cuda_root), "PATH": "system-bin"},
                        clear=True,
                    ),
                    mock.patch.object(
                        os,
                        "add_dll_directory",
                        return_value=handle,
                        create=True,
                    ) as add_directory,
                ):
                    runpy.run_path(str(hook))

                    self.assertEqual(str(cuda_root), os.environ["CUDA_PATH"])
                    self.assertEqual(
                        str(cuda_bin),
                        os.environ["PATH"].split(os.pathsep)[0],
                    )
                    add_directory.assert_called_once_with(str(cuda_bin))
                    self.assertIn(
                        handle,
                        getattr(sys, handles_attribute),
                    )
        finally:
            if previous_handles is None:
                if hasattr(sys, handles_attribute):
                    delattr(sys, handles_attribute)
            else:
                setattr(sys, handles_attribute, previous_handles)

    def test_release_locks_include_oidc_and_secure_storage_dependencies(self) -> None:
        expected_common = (
            "keyring==",
            "PyJWT==",
            "cryptography==",
        )
        for lock_name in (
            "linux-py311.txt",
            "macos-py311.txt",
            "windows-py311.txt",
        ):
            with self.subTest(lock=lock_name):
                source = (PACKAGING_DIR / "locks" / lock_name).read_text(
                    encoding="utf-8"
                )
                for dependency in expected_common:
                    self.assertIn(dependency, source)

    def test_native_release_dependencies_are_exactly_pinned(self) -> None:
        for lock_name in (
            "linux-py311.txt",
            "macos-py311.txt",
            "windows-py311.txt",
        ):
            with self.subTest(lock=lock_name):
                source = (PACKAGING_DIR / "locks" / lock_name).read_text(
                    encoding="utf-8"
                )
                self.assertIn("ctranslate2==4.7.2", source)
                self.assertIn("llama-cpp-python==0.3.25", source)

    def test_verified_llama_cuda_wheel_rejects_changed_payload(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            wheel = root / "llama-cuda.whl"
            wheel.write_bytes(b"verified wheel")
            target = {
                "release_ready": True,
                "filename": wheel.name,
                "url": "https://example.test/llama-cuda.whl",
                "sha256": release_tools.sha256(wheel),
                "size": wheel.stat().st_size,
                "license": "MIT",
                "host_runtime": "CUDA 12.x",
            }
            manifest = root / "manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        **release_tools.LLAMA_CUDA_WHEEL_METADATA,
                        "targets": {"linux-x64": target},
                    }
                ),
                encoding="utf-8",
            )

            verified = release_tools.verify_llama_cuda_wheel(
                "linux-x64", manifest, wheel
            )
            self.assertEqual(wheel.name, verified["filename"])
            wheel.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                release_tools.verify_llama_cuda_wheel(
                    "linux-x64", manifest, wheel
                )

    def test_llama_cuda_wheel_rejects_mutable_provenance_url(self) -> None:
        target = {
            "release_ready": True,
            "filename": "llama.whl",
            "url": "https://downloads.example.test/releases/latest/llama.whl",
            "sha256": "a" * 64,
            "size": 1,
            "license": "MIT",
            "host_runtime": "CUDA 12.x",
        }

        with self.assertRaisesRegex(RuntimeError, "latest URL"):
            release_tools.validate_llama_cuda_wheel_target("linux-x64", target)

    def test_flat_package_staging_creates_importable_layout(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "project"
            destination = Path(temp_dir) / "stage"
            root.mkdir()
            (root / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
            (root / "app.py").write_text("APP = True\n", encoding="utf-8")
            (root / "README.md").write_text("ignored\n", encoding="utf-8")
            assets = root / "assets"
            assets.mkdir()
            (assets / "icon.png").write_bytes(b"png")

            staged = stage_package.stage_flat_package(root, destination)

            package = staged / "pretty_listener"
            self.assertTrue((package / "__init__.py").is_file())
            self.assertTrue((package / "app.py").is_file())
            self.assertTrue((package / "assets" / "icon.png").is_file())
            self.assertFalse((package / "README.md").exists())

    def test_required_artifact_names_are_stable(self) -> None:
        names = finalize_release.required_artifact_names("1.2.3")

        self.assertIn("PrettyListener-1.2.3-windows-x64-setup.exe", names)
        self.assertIn("PrettyListener-1.2.3-macos-arm64.dmg", names)
        self.assertEqual(6, len(names))
        self.assertIn(
            "self-test-windows-setup.json",
            finalize_release.required_self_test_names(),
        )
        self.assertIn(
            "self-test-linux-deb.json",
            finalize_release.required_self_test_names(),
        )

    def test_finalizer_rejects_incomplete_release(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(RuntimeError, "Missing release artifacts"):
                finalize_release.finalize(Path(temp_dir), "1.2.3")

    def test_finalizer_rejects_unregistered_release_directory_entries(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            (release_dir / "unregistered-release.bin").write_bytes(b"unexpected")

            with self.assertRaisesRegex(RuntimeError, "Unexpected files"):
                finalize_release.finalize(release_dir, "1.2.3")

    def test_finalizer_rejects_partial_nvidia_release_flavor(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            partial_name = finalize_release.nvidia_artifact_names("1.2.3")[0]
            (release_dir / partial_name).write_bytes(b"partial")
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            parakeet_manifest = self._write_parakeet_runtime_manifest(release_dir)

            with self.assertRaisesRegex(RuntimeError, "nvidia"):
                finalize_release.finalize(
                    release_dir,
                    "1.2.3",
                    ffmpeg_manifest,
                    parakeet_manifest,
                )

    def test_finalizer_writes_checksums_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            parakeet_manifest = self._write_parakeet_runtime_manifest(release_dir)

            manifest = finalize_release.finalize(
                release_dir,
                "1.2.3",
                ffmpeg_manifest,
                parakeet_manifest,
            )

            self.assertEqual(6, len(manifest["artifacts"]))
            self.assertEqual(4, len(manifest["ffmpeg"]["targets"]))
            self.assertEqual(4, len(manifest["parakeet_runtime"]["targets"]))
            self.assertEqual("linuxdeploy", manifest["linuxdeploy"]["tool"])
            self.assertEqual(self.RELEASE_CLOUD_CONFIG, manifest["cloud_config"])
            self.assertEqual(self.SOURCE_REVISION, manifest["source_revision"])
            self.assertTrue(manifest["signed"])
            self.assertEqual(3, len(manifest["signing"]))
            self.assertTrue((release_dir / "SHA256SUMS").is_file())
            self.assertTrue((release_dir / "release-manifest.json").is_file())

    def test_finalizer_rejects_cloud_config_drift_between_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            report_path = release_dir / "self-test-macos-arm64.json"
            report = json.loads(report_path.read_text(encoding="utf-8"))
            report["cloud_config"]["oidc_client_id"] = "other-client"
            report_path.write_text(json.dumps(report), encoding="utf-8")
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            parakeet_manifest = self._write_parakeet_runtime_manifest(release_dir)

            with self.assertRaisesRegex(RuntimeError, "differs"):
                finalize_release.finalize(
                    release_dir,
                    "1.2.3",
                    ffmpeg_manifest,
                    parakeet_manifest,
                )

    def test_finalizer_rejects_source_revision_drift_between_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            report_path = release_dir / "self-test-macos-arm64.json"
            report = json.loads(report_path.read_text(encoding="utf-8"))
            report["capabilities"]["source_revision"] = "2" * 40
            report_path.write_text(json.dumps(report), encoding="utf-8")
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            parakeet_manifest = self._write_parakeet_runtime_manifest(release_dir)

            with self.assertRaisesRegex(RuntimeError, "source revision differs"):
                finalize_release.finalize(
                    release_dir,
                    "1.2.3",
                    ffmpeg_manifest,
                    parakeet_manifest,
                )

    def test_finalizer_includes_complete_nvidia_release_flavor(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            names = (
                *finalize_release.required_artifact_names("1.2.3"),
                *finalize_release.nvidia_artifact_names("1.2.3"),
            )
            for name in names:
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            self._write_nvidia_self_test_reports(release_dir)
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            parakeet_manifest = self._write_parakeet_runtime_manifest(release_dir)

            manifest = finalize_release.finalize(
                release_dir,
                "1.2.3",
                ffmpeg_manifest,
                parakeet_manifest,
            )

        self.assertEqual(10, len(manifest["artifacts"]))
        self.assertEqual(10, len(manifest["self_tests"]))
        self.assertEqual(4, len(manifest["signing"]))
        self.assertEqual("12.4", manifest["llama_cuda"]["cuda_toolkit_version"])

    def test_finalizer_rejects_signing_report_for_changed_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            changed = release_dir / "PrettyListener-1.2.3-windows-x64.exe"
            changed.write_bytes(b"changed after signing")
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            parakeet_manifest = self._write_parakeet_runtime_manifest(release_dir)

            with self.assertRaisesRegex(RuntimeError, "Signed artifact hash mismatch"):
                finalize_release.finalize(
                    release_dir,
                    "1.2.3",
                    ffmpeg_manifest,
                    parakeet_manifest,
                )

    def test_signing_report_rejects_unaccepted_notarization(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            artifact = root / "PrettyListener.dmg"
            artifact.write_bytes(b"dmg")
            results = []
            for index, status in enumerate(("Accepted", "Invalid")):
                result = root / f"notary-{index}.json"
                result.write_text(
                    json.dumps({"id": str(index), "status": status}),
                    encoding="utf-8",
                )
                results.append(result)

            with self.assertRaisesRegex(RuntimeError, "not accepted"):
                release_tools.write_signing_report(
                    root / "signing.json",
                    "macos",
                    "apple-developer-id-notarized",
                    "Developer ID Application: Fixture (TEAMID)",
                    [artifact],
                    results,
                )

    def test_signing_report_rejects_symlink_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "target.exe"
            target.write_bytes(b"signed bytes")
            artifact = root / "artifact.exe"
            artifact.symlink_to(target.name)

            with self.assertRaisesRegex(RuntimeError, "missing"):
                release_tools.write_signing_report(
                    root / "signing.json",
                    "windows",
                    "authenticode-sha256-rfc3161",
                    "a" * 40,
                    [artifact],
                )

    def test_finalizer_rejects_placeholder_ffmpeg_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            raw = json.loads(ffmpeg_manifest.read_text(encoding="utf-8"))
            raw["targets"]["linux-x64"]["version"] = "REPLACE_ME"
            ffmpeg_manifest.write_text(json.dumps(raw), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "linux-x64"):
                finalize_release.finalize(
                    release_dir,
                    "1.2.3",
                    ffmpeg_manifest,
                )

    def test_finalizer_rejects_blocked_parakeet_runtime_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            parakeet_manifest = self._write_parakeet_runtime_manifest(release_dir)
            raw = json.loads(parakeet_manifest.read_text(encoding="utf-8"))
            raw["targets"]["windows-x64-cpu"] = {
                "release_ready": False,
                "reason": "Windows runtime is not reviewed",
            }
            parakeet_manifest.write_text(json.dumps(raw), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "windows-x64-cpu"):
                finalize_release.finalize(
                    release_dir,
                    "1.2.3",
                    ffmpeg_manifest,
                    parakeet_manifest,
                )

    def test_finalizer_rejects_report_for_wrong_platform(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)
            report_path = release_dir / "self-test-windows-setup.json"
            report = json.loads(report_path.read_text(encoding="utf-8"))
            report["capabilities"]["platform"] = "linux"
            report_path.write_text(json.dumps(report), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "platform"):
                finalize_release.finalize(
                    release_dir,
                    "1.2.3",
                    ffmpeg_manifest,
                )

    def test_ffmpeg_registration_and_verification(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            binary_dir = root / "bin"
            binary_dir.mkdir()
            (binary_dir / "ffmpeg").write_bytes(b"ffmpeg")
            (binary_dir / "ffprobe").write_bytes(b"ffprobe")
            binary_archive = root / "binary.tar.xz"
            source_archive = root / "source.tar.xz"
            build_recipe_archive = root / "build-recipe.tar.xz"
            binary_archive.write_bytes(b"binary archive")
            source_archive.write_bytes(b"source archive")
            build_recipe_archive.write_bytes(b"build recipe archive")
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                '{"schema_version": 1, "targets": {}}', encoding="utf-8"
            )

            register_ffmpeg.register_bundle(
                manifest_path,
                "linux-x64",
                binary_dir,
                "1.0",
                binary_archive,
                "https://example.test/binary.tar.xz",
                source_archive,
                "https://example.test/source/" + "1" * 40 + ".tar.xz",
                "1" * 40,
                build_recipe_archive,
                "https://example.test/build-recipe/" + "2" * 40 + ".tar.xz",
                "2" * 40,
                "--disable-gpl",
                "LGPL-3.0-or-later",
            )
            verified = release_tools.verify_ffmpeg_bundle(
                "linux-x64", manifest_path, binary_dir
            )

        self.assertEqual("1.0", verified["version"])
        self.assertEqual("LGPL-3.0-or-later", verified["license"])

    def test_hash_pinned_ffmpeg_archive_is_staged_without_path_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "ffmpeg.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("ffmpeg-release/bin/ffmpeg.exe", b"ffmpeg")
                bundle.writestr("ffmpeg-release/bin/ffprobe.exe", b"ffprobe")
                bundle.writestr("ffmpeg-release/LICENSE", b"not extracted")
            manifest = root / "manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "targets": {
                            "windows-x64": {
                                "version": "fixture",
                                "binary_archive_url": "https://downloads.example.test/releases/v1/ffmpeg.zip",
                                "binary_archive_size": archive.stat().st_size,
                                "binary_archive_sha256": release_tools.sha256(archive),
                                "source_archive_url": (
                                    "https://downloads.example.test/source/"
                                    + "1" * 40
                                    + ".tar.xz"
                                ),
                                "source_archive_size": 1,
                                "source_revision": "1" * 40,
                                "source_archive_sha256": "a" * 64,
                                "build_recipe_archive_url": (
                                    "https://downloads.example.test/recipe/"
                                    + "2" * 40
                                    + ".tar.xz"
                                ),
                                "build_recipe_archive_size": 1,
                                "build_recipe_revision": "2" * 40,
                                "build_recipe_archive_sha256": "b" * 64,
                                "license": "LGPL-3.0-or-later",
                                "build_configuration": "--disable-gpl",
                                "files": {
                                    "ffmpeg.exe": hashlib.sha256(b"ffmpeg").hexdigest(),
                                    "ffprobe.exe": hashlib.sha256(b"ffprobe").hexdigest(),
                                },
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            output = root / "vendor" / "bin"

            fetched = fetch_ffmpeg.fetch_bundle(
                manifest,
                "windows-x64",
                output,
                archive,
            )

            self.assertEqual("fixture", fetched["version"])
            self.assertEqual(b"ffmpeg", (output / "ffmpeg.exe").read_bytes())
            self.assertFalse((root / "outside").exists())
