#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
EXPECTED_ARCH="${1:-$(uname -m)}"
if [[ "$EXPECTED_ARCH" != "arm64" && "$EXPECTED_ARCH" != "x86_64" ]]; then
    echo "Usage: packaging/build-macos.sh [arm64|x86_64]" >&2
    exit 2
fi
python3.11 packaging/release_tools.py check-arch "$EXPECTED_ARCH"

VERSION="$(python3.11 packaging/release_tools.py version)"
BUILD_ROOT="$ROOT/.build/macos-$EXPECTED_ARCH"
VENV="$BUILD_ROOT/venv"
RELEASE_DIR="$ROOT/dist/release/$VERSION"
PYINSTALLER_DIST="$BUILD_ROOT/pyinstaller"
ICONS_DIR="$BUILD_ROOT/icons"
FFMPEG_DIR="${PRETTY_LISTENER_FFMPEG_DIR:-$ROOT/packaging/vendor/ffmpeg/macos-$EXPECTED_ARCH/bin}"
FFMPEG_MANIFEST="${PRETTY_LISTENER_FFMPEG_MANIFEST:-$ROOT/packaging/ffmpeg-manifest.json}"
CAPABILITIES="$BUILD_ROOT/build-capabilities.json"

mkdir -p "$BUILD_ROOT" "$RELEASE_DIR" "$ICONS_DIR"
if [[ ! -x "$VENV/bin/python" ]]; then
    python3.11 -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" -m pip install -c packaging/locks/macos-py311.txt -e ".[macos,dev,build]"
"$VENV/bin/python" packaging/release_tools.py check-clean
CMAKE_ARGS="-DGGML_METAL=on" "$VENV/bin/python" -m pip install \
    --force-reinstall \
    --no-cache-dir \
    --no-binary llama-cpp-python \
    -c packaging/locks/macos-py311.txt \
    llama-cpp-python==0.3.25
"$VENV/bin/python" -m pytest -q
"$VENV/bin/python" packaging/prepare_icons.py --source packaging/assets/pretty-listener-1024.png --destination "$ICONS_DIR"
"$VENV/bin/python" packaging/release_tools.py verify-ffmpeg --target "macos-$EXPECTED_ARCH" --manifest "$FFMPEG_MANIFEST" --binary-dir "$FFMPEG_DIR"
"$VENV/bin/python" packaging/release_tools.py write-capabilities --output "$CAPABILITIES" --platform macos --architecture "$EXPECTED_ARCH" --audio-backend "CoreAudio + ScreenCaptureKit" --summary-accelerator metal --binary-dir "$FFMPEG_DIR"

export MACOSX_DEPLOYMENT_TARGET=13.0
export PRETTY_LISTENER_FFMPEG_DIR="$FFMPEG_DIR"
export PRETTY_LISTENER_FFMPEG_MANIFEST="$FFMPEG_MANIFEST"
export PRETTY_LISTENER_BUILD_CAPABILITIES="$CAPABILITIES"
export PRETTY_LISTENER_ICON="$ICONS_DIR/pretty-listener.icns"
export PRETTY_LISTENER_BUILD_MODE=onedir
export PRETTY_LISTENER_EXECUTABLE_NAME="Pretty Listener"
export PRETTY_LISTENER_DISTRIBUTION_NAME=PrettyListener
rm -rf "$PYINSTALLER_DIST"
"$VENV/bin/pyinstaller" --noconfirm --clean --distpath "$PYINSTALLER_DIST" --workpath "$BUILD_ROOT/work" packaging/pretty_listener.spec
APP="$PYINSTALLER_DIST/Pretty Listener.app"
if [[ ! -d "$APP" ]]; then
    echo "PyInstaller did not produce $APP" >&2
    exit 1
fi
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"
"$APP/Contents/MacOS/Pretty Listener" --self-test --data-dir "$BUILD_ROOT/self-test-app" --self-test-report "$BUILD_ROOT/self-test-macos-app.json"

DMG_STAGE="$BUILD_ROOT/dmg"
DMG="$RELEASE_DIR/PrettyListener-${VERSION}-macos-${EXPECTED_ARCH}.dmg"
rm -rf "$DMG_STAGE" "$DMG"
mkdir -p "$DMG_STAGE"
cp -a "$APP" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"
hdiutil create -volname "Pretty Listener" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG"
DMG_MOUNT="$BUILD_ROOT/dmg-mount"
rm -rf "$DMG_MOUNT"
mkdir -p "$DMG_MOUNT"
hdiutil attach "$DMG" -nobrowse -readonly -mountpoint "$DMG_MOUNT"
cleanup_dmg_mount() {
    hdiutil detach "$DMG_MOUNT" >/dev/null 2>&1 || true
}
trap cleanup_dmg_mount EXIT
"$DMG_MOUNT/Pretty Listener.app/Contents/MacOS/Pretty Listener" \
    --self-test \
    --data-dir "$BUILD_ROOT/self-test-dmg" \
    --self-test-report "$RELEASE_DIR/self-test-macos-${EXPECTED_ARCH}.json"
cleanup_dmg_mount
trap - EXIT
echo "macOS artifact: $DMG"
