#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
RELEASE_API_BASE_URL="${PRETTY_LISTENER_RELEASE_API_BASE_URL:-}"
RELEASE_OIDC_ISSUER="${PRETTY_LISTENER_RELEASE_OIDC_ISSUER:-}"
RELEASE_OIDC_CLIENT_ID="${PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID:-pretty-listener-desktop}"
FFMPEG_MANIFEST="${PRETTY_LISTENER_FFMPEG_MANIFEST:-$ROOT/packaging/ffmpeg-manifest.json}"
PARAKEET_RUNTIME_MANIFEST="${PRETTY_LISTENER_PARAKEET_RUNTIME_MANIFEST:-$ROOT/packaging/parakeet-runtime-manifest.json}"
if [[ -z "$RELEASE_API_BASE_URL" || -z "$RELEASE_OIDC_ISSUER" ]]; then
    echo "Set PRETTY_LISTENER_RELEASE_API_BASE_URL and PRETTY_LISTENER_RELEASE_OIDC_ISSUER to production HTTPS URLs" >&2
    exit 2
fi
python3.11 packaging/release_tools.py validate-cloud-config \
    --api-base-url "$RELEASE_API_BASE_URL" \
    --oidc-issuer "$RELEASE_OIDC_ISSUER" \
    --oidc-client-id "$RELEASE_OIDC_CLIENT_ID"
python3.11 packaging/release_tools.py check-release-inputs \
    --ffmpeg-manifest "$FFMPEG_MANIFEST" \
    --parakeet-runtime-manifest "$PARAKEET_RUNTIME_MANIFEST"
SIGN_AND_NOTARIZE="$ROOT/packaging/macos/sign-and-notarize.sh"
"$SIGN_AND_NOTARIZE" check
EXPECTED_ARCH="${1:-$(uname -m)}"
if [[ "$EXPECTED_ARCH" != "arm64" && "$EXPECTED_ARCH" != "x86_64" ]]; then
    echo "Usage: packaging/build-macos.sh [arm64|x86_64]" >&2
    exit 2
fi
python3.11 packaging/release_tools.py check-arch "$EXPECTED_ARCH"
python3.11 packaging/fetch_ffmpeg_bundle.py \
    --manifest "$FFMPEG_MANIFEST" \
    --target "macos-$EXPECTED_ARCH" \
    --output "${PRETTY_LISTENER_FFMPEG_DIR:-$ROOT/packaging/vendor/ffmpeg/macos-$EXPECTED_ARCH/bin}"

VERSION="$(python3.11 packaging/release_tools.py version)"
BUILD_ROOT="$ROOT/.build/macos-$EXPECTED_ARCH"
VENV="$BUILD_ROOT/venv"
RELEASE_DIR="$ROOT/dist/release/$VERSION"
PYINSTALLER_DIST="$BUILD_ROOT/pyinstaller"
ICONS_DIR="$BUILD_ROOT/icons"
FFMPEG_DIR="${PRETTY_LISTENER_FFMPEG_DIR:-$ROOT/packaging/vendor/ffmpeg/macos-$EXPECTED_ARCH/bin}"
CAPABILITIES="$BUILD_ROOT/build-capabilities.json"
CLOUD_CONFIG="$BUILD_ROOT/cloud-config.json"
if [[ "$EXPECTED_ARCH" == x86_64 ]]; then
    PARAKEET_RUNTIME_TARGET=macos-x64-cpu
else
    PARAKEET_RUNTIME_TARGET=macos-arm64-cpu
fi
PARAKEET_RUNTIME_SOURCE_DIR="${PRETTY_LISTENER_PARAKEET_RUNTIME_SOURCE_DIR:-$ROOT/packaging/vendor/parakeet-runtime/$PARAKEET_RUNTIME_TARGET}"
PARAKEET_RUNTIME_DIR="$BUILD_ROOT/parakeet-runtime/$PARAKEET_RUNTIME_TARGET"

mkdir -p "$BUILD_ROOT" "$RELEASE_DIR" "$ICONS_DIR"
rm -rf "$VENV"
python3.11 -m venv "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" packaging/release_tools.py write-cloud-config \
    --output "$CLOUD_CONFIG" \
    --api-base-url "$RELEASE_API_BASE_URL" \
    --oidc-issuer "$RELEASE_OIDC_ISSUER" \
    --oidc-client-id "$RELEASE_OIDC_CLIENT_ID"
"$VENV/bin/python" -m pip install -c packaging/locks/macos-py311.txt ".[macos,dev,build]"
"$VENV/bin/python" packaging/release_tools.py verify-installed-package-data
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
rm -rf "$PARAKEET_RUNTIME_DIR"
"$VENV/bin/python" packaging/release_tools.py stage-parakeet-runtime --target "$PARAKEET_RUNTIME_TARGET" --manifest "$PARAKEET_RUNTIME_MANIFEST" --runtime-dir "$PARAKEET_RUNTIME_SOURCE_DIR" --output "$PARAKEET_RUNTIME_DIR"
"$VENV/bin/python" packaging/release_tools.py write-capabilities --output "$CAPABILITIES" --platform macos --architecture "$EXPECTED_ARCH" --audio-backend "CoreAudio + ScreenCaptureKit" --summary-accelerator metal --binary-dir "$FFMPEG_DIR" --parakeet-runtime-dir "$PARAKEET_RUNTIME_DIR"

export MACOSX_DEPLOYMENT_TARGET=13.0
export PRETTY_LISTENER_FFMPEG_DIR="$FFMPEG_DIR"
export PRETTY_LISTENER_FFMPEG_MANIFEST="$FFMPEG_MANIFEST"
export PRETTY_LISTENER_BUILD_CAPABILITIES="$CAPABILITIES"
export PRETTY_LISTENER_CLOUD_CONFIG="$CLOUD_CONFIG"
export PRETTY_LISTENER_PARAKEET_RUNTIME_DIR="$PARAKEET_RUNTIME_DIR"
export PRETTY_LISTENER_PARAKEET_RUNTIME_TARGET="$PARAKEET_RUNTIME_TARGET"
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
"$VENV/bin/python" packaging/release_tools.py verify-no-bundled-pyav --root "$APP"
APP_NOTARY_ZIP="$BUILD_ROOT/PrettyListener-${VERSION}-macos-${EXPECTED_ARCH}-notary.zip"
APP_NOTARY_RESULT="$BUILD_ROOT/notary-app-macos-${EXPECTED_ARCH}.json"
"$SIGN_AND_NOTARIZE" app "$APP" "$APP_NOTARY_ZIP" "$APP_NOTARY_RESULT"
rm -rf "$BUILD_ROOT/self-test-app"
"$APP/Contents/MacOS/Pretty Listener" --self-test --data-dir "$BUILD_ROOT/self-test-app" --self-test-report "$BUILD_ROOT/self-test-macos-app.json"

DMG_STAGE="$BUILD_ROOT/dmg"
DMG="$RELEASE_DIR/PrettyListener-${VERSION}-macos-${EXPECTED_ARCH}.dmg"
rm -rf "$DMG_STAGE" "$DMG"
mkdir -p "$DMG_STAGE"
cp -a "$APP" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"
hdiutil create -volname "Pretty Listener" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG"
DMG_NOTARY_RESULT="$BUILD_ROOT/notary-dmg-macos-${EXPECTED_ARCH}.json"
"$SIGN_AND_NOTARIZE" dmg "$DMG" "$DMG_NOTARY_RESULT"
DMG_MOUNT="$BUILD_ROOT/dmg-mount"
rm -rf "$DMG_MOUNT"
mkdir -p "$DMG_MOUNT"
hdiutil attach "$DMG" -nobrowse -readonly -mountpoint "$DMG_MOUNT"
cleanup_dmg_mount() {
    hdiutil detach "$DMG_MOUNT" >/dev/null 2>&1 || true
}
trap cleanup_dmg_mount EXIT
rm -rf "$BUILD_ROOT/self-test-dmg"
"$DMG_MOUNT/Pretty Listener.app/Contents/MacOS/Pretty Listener" \
    --self-test \
    --data-dir "$BUILD_ROOT/self-test-dmg" \
    --self-test-report "$RELEASE_DIR/self-test-macos-${EXPECTED_ARCH}.json"
cleanup_dmg_mount
trap - EXIT
"$VENV/bin/python" packaging/release_tools.py write-signing-report \
    --output "$RELEASE_DIR/signing-macos-${EXPECTED_ARCH}.json" \
    --platform macos \
    --method apple-developer-id-notarized \
    --identity "$PRETTY_LISTENER_MACOS_SIGNING_IDENTITY" \
    --artifact "$DMG" \
    --notary-result "$APP_NOTARY_RESULT" \
    --notary-result "$DMG_NOTARY_RESULT"
echo "macOS artifact: $DMG"
