from __future__ import annotations

import os
import hashlib
import json
from pathlib import Path
import re
import sys

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    copy_metadata,
)


project_root = Path(SPECPATH).parent
sys.path.insert(0, str(project_root / "packaging"))
from stage_package import stage_flat_package
from frozen_payload import verify_no_forbidden_pyav_entries
from nvidia_runtime import without_external_nvidia_runtime
from release_tools import load_release_cloud_config

staged_source = stage_flat_package(
    project_root,
    project_root / ".build" / "pyinstaller-source",
)
project_version_match = re.search(
    r'(?m)^version\s*=\s*["\']([^"\']+)["\']\s*$',
    (project_root / "pyproject.toml").read_text(encoding="utf-8"),
)
if project_version_match is None:
    raise SystemExit("Could not read project.version from pyproject.toml")
project_version = project_version_match.group(1)


def project_path(value):
    path = Path(value)
    return path if path.is_absolute() else project_root / path


build_mode = os.environ.get("PRETTY_LISTENER_BUILD_MODE", "onedir")
executable_name = os.environ.get("PRETTY_LISTENER_EXECUTABLE_NAME", "PrettyListener")
distribution_name = os.environ.get("PRETTY_LISTENER_DISTRIBUTION_NAME", "PrettyListener")
ffmpeg_dir = project_path(os.environ["PRETTY_LISTENER_FFMPEG_DIR"])
parakeet_runtime_value = os.environ.get("PRETTY_LISTENER_PARAKEET_RUNTIME_DIR", "")
parakeet_runtime_target = os.environ.get(
    "PRETTY_LISTENER_PARAKEET_RUNTIME_TARGET", ""
)
if bool(parakeet_runtime_value) != bool(parakeet_runtime_target):
    raise SystemExit(
        "Parakeet runtime directory and target must either both be set or both be unset"
    )
parakeet_runtime_dir = (
    project_path(parakeet_runtime_value) if parakeet_runtime_value else None
)
capabilities_path = project_path(os.environ["PRETTY_LISTENER_BUILD_CAPABILITIES"])
cloud_config_path = project_path(os.environ["PRETTY_LISTENER_CLOUD_CONFIG"])
load_release_cloud_config(cloud_config_path)
ffmpeg_manifest = project_path(
    os.environ.get(
        "PRETTY_LISTENER_FFMPEG_MANIFEST",
        str(project_root / "packaging" / "ffmpeg-manifest.json"),
    )
)
icon_path = project_path(
    os.environ.get(
        "PRETTY_LISTENER_ICON",
        str(project_root / "packaging" / "assets" / "pretty-listener-256.png"),
    )
)

datas = [
    (str(capabilities_path), "."),
    (str(cloud_config_path), "."),
    (
        str(project_root / "assets" / "pretty-listener.png"),
        "assets",
    ),
    (str(project_root / "THIRD_PARTY_NOTICES.md"), "."),
    (str(ffmpeg_manifest), "licenses"),
    (str(project_root / "community_worker.py"), "."),
    (str(project_root / "packaging" / "licenses" / "LGPL-2.1.txt"), "licenses"),
    (str(project_root / "packaging" / "licenses" / "LGPL-3.0.txt"), "licenses"),
    (str(project_root / "packaging" / "licenses" / "GPL-3.0.txt"), "licenses"),
]
binaries = []
hiddenimports = []

if parakeet_runtime_dir is not None:
    parakeet_bundle_manifest_path = parakeet_runtime_dir / "bundle-manifest.json"
    try:
        parakeet_bundle_manifest = json.loads(
            parakeet_bundle_manifest_path.read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        raise SystemExit(
            "Verified Parakeet runtime manifest is missing: "
            f"{parakeet_bundle_manifest_path}"
        ) from exc
    expected_parakeet_bundle = {
        "schema_version": 1,
        "target": parakeet_runtime_target,
        "runtime_version": "1.0.0",
        "runtime_source_revision": "5be7bfb104802131e61fe679b3f1401b27270216",
        "ggml_source_revision": "c03b4e2bcece5134827881af90242086daf75be5",
        "sentencepiece_source_revision": "17d7580d6407802f85855d2cc9190634e2c95624",
        "runtime_backend": "nemo-speech",
        "runtime_device": "cpu",
    }
    if any(
        parakeet_bundle_manifest.get(key) != value
        for key, value in expected_parakeet_bundle.items()
    ):
        raise SystemExit(
            "Parakeet runtime bundle metadata does not match the release lock"
        )
    if re.fullmatch(
        r"[0-9a-f]{64}",
        str(parakeet_bundle_manifest.get("build_receipt_sha256") or ""),
    ) is None:
        raise SystemExit("Parakeet runtime build receipt hash is missing")
    parakeet_files = parakeet_bundle_manifest.get("files")
    if not isinstance(parakeet_files, dict) or not parakeet_files:
        raise SystemExit("Parakeet runtime file manifest is empty")
    for relative, info in parakeet_files.items():
        source = (parakeet_runtime_dir / relative).resolve()
        try:
            source.relative_to(parakeet_runtime_dir.resolve())
        except ValueError as exc:
            raise SystemExit(
                f"Parakeet runtime path escapes its root: {relative}"
            ) from exc
        if not source.is_file():
            raise SystemExit(f"Required Parakeet runtime file is missing: {source}")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if source.stat().st_size != info.get("size") or digest != info.get("sha256"):
            raise SystemExit(f"Parakeet runtime checksum mismatch: {relative}")
        destination = str(
            Path("parakeet-runtime")
            / parakeet_runtime_target
            / Path(relative).parent
        )
        if Path(relative).parent == Path("bin") and source.name.startswith(
            "nemo-speech"
        ):
            binaries.append((str(source), destination))
        else:
            datas.append((str(source), destination))
    datas.append(
        (
            str(parakeet_bundle_manifest_path),
            str(Path("parakeet-runtime") / parakeet_runtime_target),
        )
    )

for tool_name in ("ffmpeg", "ffprobe"):
    suffix = ".exe" if sys.platform.startswith("win") else ""
    tool_path = ffmpeg_dir / f"{tool_name}{suffix}"
    if not tool_path.is_file():
        raise SystemExit(f"Required bundled tool is missing: {tool_path}")
    binaries.append((str(tool_path), "bin"))

for bundled_file in ffmpeg_dir.rglob("*"):
    if not bundled_file.is_file() or bundled_file.name in {
        "ffmpeg",
        "ffprobe",
        "ffmpeg.exe",
        "ffprobe.exe",
    }:
        continue
    relative_parent = bundled_file.relative_to(ffmpeg_dir).parent
    destination = str(Path("bin") / relative_parent)
    lower_name = bundled_file.name.lower()
    if lower_name.endswith((".dll", ".dylib", ".so")) or ".so." in lower_name:
        binaries.append((str(bundled_file), destination))
    else:
        datas.append((str(bundled_file), destination))

for package_name in (
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "llama_cpp",
    "hf_xet",
):
    datas += collect_data_files(package_name)
    binaries += collect_dynamic_libs(package_name)

hiddenimports += [
    "backports",
    "backports.tarfile",
    "hf_xet",
    "jwt",
    "webrtcvad",
]

keyring_datas, keyring_binaries, keyring_hiddenimports = collect_all("keyring")
datas += keyring_datas
binaries += keyring_binaries
hiddenimports += keyring_hiddenimports

for distribution in (
    "pretty-listener",
    "faster-whisper",
    "ctranslate2",
    "onnxruntime",
    "llama-cpp-python",
    "huggingface-hub",
    "hf-xet",
    "keyring",
    "PyJWT",
    "cryptography",
    "PySide6",
    "python-docx",
    "reportlab",
):
    try:
        datas += copy_metadata(distribution)
    except Exception:
        pass

datas += collect_data_files("certifi")

if sys.platform.startswith("win"):
    package_datas, package_binaries, package_hiddenimports = collect_all("pyaudiowpatch")
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports
elif sys.platform == "darwin":
    hiddenimports += [
        "AVFoundation",
        "CoreAudio",
        "CoreMedia",
        "ScreenCaptureKit",
        "soundcard",
        "objc",
    ]
    for package_name in (
        "AVFoundation",
        "CoreAudio",
        "CoreMedia",
        "ScreenCaptureKit",
        "soundcard",
    ):
        package_datas, package_binaries, package_hiddenimports = collect_all(package_name)
        datas += package_datas
        binaries += package_binaries
        hiddenimports += package_hiddenimports

a = Analysis(
    [str(staged_source / "pretty_listener" / "__main__.py")],
    pathex=[str(staged_source)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[str(project_root / "packaging" / "hooks")],
    runtime_hooks=[str(project_root / "packaging" / "hooks" / "rthook_pretty_listener.py")],
    # llama-cpp-python imports diskcache eagerly, but Pretty Listener installs a
    # fail-closed in-memory compatibility guard before every llama_cpp import.
    # Never ship diskcache's unsafe pickle-backed implementation.
    excludes=["av", "diskcache", "pytest", "tkinter"],
    noarchive=False,
)
# NVIDIA's driver/CUDA/cuDNN runtime is an explicit host prerequisite.  PyInstaller
# may discover it transitively on a CUDA build host; never copy it into the artifact.
# CUDA backend libraries owned by ctranslate2/llama_cpp (for example
# libggml-cuda.so) are retained.
a.binaries = without_external_nvidia_runtime(a.binaries)
verify_no_forbidden_pyav_entries((*a.pure, *a.binaries, *a.datas))
pyz = PYZ(a.pure)

onefile = build_mode == "onefile"
exe = EXE(
    pyz,
    a.scripts,
    a.binaries if onefile else [],
    a.datas if onefile else [],
    [],
    name=executable_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(icon_path),
    exclude_binaries=not onefile,
    argv_emulation=False,
)

if not onefile:
    collection = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name=distribution_name,
    )
    if sys.platform == "darwin":
        app = BUNDLE(
            collection,
            name="Pretty Listener.app",
            icon=str(icon_path),
            bundle_identifier="io.prettylistener.desktop",
            version=project_version,
            info_plist={
                "CFBundleDisplayName": "Pretty Listener",
                "LSMinimumSystemVersion": "13.0",
                "NSHighResolutionCapable": True,
                "NSMicrophoneUsageDescription": (
                    "Pretty Listener records microphone audio to transcribe conversations locally."
                ),
                "NSScreenCaptureUsageDescription": (
                    "Pretty Listener captures system audio to transcribe remote speakers."
                ),
                "NSAudioCaptureUsageDescription": (
                    "Pretty Listener captures system audio to transcribe remote speakers."
                ),
            },
        )
