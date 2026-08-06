from __future__ import annotations

import os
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
capabilities_path = project_path(os.environ["PRETTY_LISTENER_BUILD_CAPABILITIES"])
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
    (
        str(project_root / "assets" / "pretty-listener.png"),
        "assets",
    ),
    (str(project_root / "THIRD_PARTY_NOTICES.md"), "."),
    (str(ffmpeg_manifest), "licenses"),
    (str(project_root / "packaging" / "licenses" / "LGPL-2.1.txt"), "licenses"),
    (str(project_root / "packaging" / "licenses" / "LGPL-3.0.txt"), "licenses"),
    (str(project_root / "packaging" / "licenses" / "GPL-3.0.txt"), "licenses"),
]
binaries = []
hiddenimports = []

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
    "webrtcvad",
]

for distribution in (
    "pretty-listener",
    "faster-whisper",
    "ctranslate2",
    "onnxruntime",
    "llama-cpp-python",
    "huggingface-hub",
    "hf-xet",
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
    excludes=["pytest", "tkinter"],
    noarchive=False,
)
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
