from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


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


release_tools = load_module("release_tools", PACKAGING_DIR / "release_tools.py")
finalize_release = load_module(
    "finalize_release", PACKAGING_DIR / "finalize_release.py"
)
register_ffmpeg = load_module(
    "register_ffmpeg_bundle", PACKAGING_DIR / "register_ffmpeg_bundle.py"
)
stage_package = load_module("stage_package", PACKAGING_DIR / "stage_package.py")


class ReleasePackagingTest(unittest.TestCase):
    @staticmethod
    def _write_self_test_reports(release_dir: Path) -> None:
        for name, capabilities in finalize_release.self_test_expectations().items():
            capabilities = dict(capabilities)
            capabilities["bundled_ffmpeg"] = True
            capabilities["bundled_ffprobe"] = True
            (release_dir / name).write_text(
                json.dumps(
                    {
                        "success": True,
                        "version": "1.2.3",
                        "frozen": True,
                        "capabilities": capabilities,
                    }
                ),
                encoding="utf-8",
            )

    @staticmethod
    def _write_ffmpeg_manifest(root: Path) -> Path:
        target = {
            "version": "7.1",
            "binary_archive_url": "https://example.test/ffmpeg.zip",
            "binary_archive_sha256": "a" * 64,
            "source_archive_url": "https://example.test/ffmpeg-source.tar.xz",
            "source_archive_sha256": "b" * 64,
            "license": "LGPL-2.1-or-later",
            "build_configuration": "--disable-gpl",
            "files": {"ffmpeg": "c" * 64, "ffprobe": "d" * 64},
        }
        manifest_path = root / "ffmpeg-manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "targets": {
                        name: dict(target) for name in finalize_release.FFMPEG_TARGETS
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
        self.assertTrue((ROOT / "__init__.py").is_file())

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

    def test_finalizer_writes_checksums_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir)
            for name in finalize_release.required_artifact_names("1.2.3"):
                (release_dir / name).write_bytes(name.encode("utf-8"))
            self._write_self_test_reports(release_dir)
            ffmpeg_manifest = self._write_ffmpeg_manifest(release_dir)

            manifest = finalize_release.finalize(
                release_dir,
                "1.2.3",
                ffmpeg_manifest,
            )

            self.assertEqual(6, len(manifest["artifacts"]))
            self.assertEqual(4, len(manifest["ffmpeg"]["targets"]))
            self.assertTrue((release_dir / "SHA256SUMS").is_file())
            self.assertTrue((release_dir / "release-manifest.json").is_file())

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
            binary_archive.write_bytes(b"binary archive")
            source_archive.write_bytes(b"source archive")
            manifest_path = root / "manifest.json"
            manifest_path.write_text('{"targets": {}}', encoding="utf-8")

            register_ffmpeg.register_bundle(
                manifest_path,
                "linux-x64",
                binary_dir,
                "1.0",
                binary_archive,
                "https://example.test/binary.tar.xz",
                source_archive,
                "https://example.test/source.tar.xz",
                "--disable-gpl",
                "LGPL-3.0-or-later",
            )
            verified = release_tools.verify_ffmpeg_bundle(
                "linux-x64", manifest_path, binary_dir
            )

        self.assertEqual("1.0", verified["version"])
        self.assertEqual("LGPL-3.0-or-later", verified["license"])
