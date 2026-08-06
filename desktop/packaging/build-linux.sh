#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ "${1:-}" != "--inside-container" ]]; then
    REPOSITORY_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || printf '%s\n' "$ROOT")"
    CONTAINER_ROOT=/workspace
    if [[ "$ROOT" != "$REPOSITORY_ROOT" ]]; then
        CONTAINER_ROOT="/workspace/${ROOT#"$REPOSITORY_ROOT"/}"
    fi

    python3 packaging/release_tools.py check-arch x86_64
    docker build -t pretty-listener-release-linux -f packaging/linux/Dockerfile .
    DOCKER_RUN_ARGS=(
        --rm
        --user "$(id -u):$(id -g)"
        --workdir "$CONTAINER_ROOT"
        -e HOME=/tmp/pretty-listener-home
        -e PRETTY_LISTENER_FFMPEG_DIR="$CONTAINER_ROOT/packaging/vendor/ffmpeg/linux-x64/bin"
        -e PRETTY_LISTENER_FFMPEG_MANIFEST="$CONTAINER_ROOT/packaging/ffmpeg-manifest.json"
        -v "$REPOSITORY_ROOT:/workspace"
    )
    USE_HOST_NETWORK=0
    for PROXY_VARIABLE in HTTP_PROXY HTTPS_PROXY NO_PROXY http_proxy https_proxy no_proxy; do
        PROXY_VALUE="${!PROXY_VARIABLE:-}"
        if [[ -n "$PROXY_VALUE" ]]; then
            DOCKER_RUN_ARGS+=(-e "$PROXY_VARIABLE=$PROXY_VALUE")
        fi
        if [[ "$PROXY_VALUE" =~ ^https?://(127\.0\.0\.1|localhost)(:[0-9]+)?(/|$) ]]; then
            USE_HOST_NETWORK=1
        fi
    done
    if [[ "$USE_HOST_NETWORK" == 1 ]]; then
        DOCKER_RUN_ARGS+=(--network host)
    fi
    docker run "${DOCKER_RUN_ARGS[@]}" pretty-listener-release-linux
    exit 0
fi

VERSION="$(python3.11 packaging/release_tools.py version)"
BUILD_ROOT="$ROOT/.build/linux-x64"
VENV="$BUILD_ROOT/venv"
RELEASE_DIR="$ROOT/dist/release/$VERSION"
PYINSTALLER_DIST="$BUILD_ROOT/pyinstaller"
ICONS_DIR="$BUILD_ROOT/icons"
FFMPEG_DIR="${PRETTY_LISTENER_FFMPEG_DIR:-$ROOT/packaging/vendor/ffmpeg/linux-x64/bin}"
FFMPEG_MANIFEST="${PRETTY_LISTENER_FFMPEG_MANIFEST:-$ROOT/packaging/ffmpeg-manifest.json}"
LINUXDEPLOY="${PRETTY_LISTENER_LINUXDEPLOY:-$ROOT/packaging/vendor/tools/linuxdeploy-x86_64.AppImage}"
CAPABILITIES="$BUILD_ROOT/build-capabilities.json"

mkdir -p "$BUILD_ROOT" "$RELEASE_DIR" "$ICONS_DIR" /tmp/pretty-listener-home
if [[ ! -x "$VENV/bin/python" ]]; then
    rm -rf "$VENV"
    python3.11 -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" -m pip install -c packaging/locks/linux-py311.txt ".[dev,build]"
"$VENV/bin/python" packaging/release_tools.py check-clean
"$VENV/bin/python" -m pytest -q
"$VENV/bin/python" packaging/prepare_icons.py --source packaging/assets/pretty-listener-1024.png --destination "$ICONS_DIR"
"$VENV/bin/python" packaging/release_tools.py verify-ffmpeg --target linux-x64 --manifest "$FFMPEG_MANIFEST" --binary-dir "$FFMPEG_DIR"
"$VENV/bin/python" packaging/release_tools.py write-capabilities --output "$CAPABILITIES" --platform linux --architecture x86_64 --audio-backend PulseAudio --summary-accelerator cpu --binary-dir "$FFMPEG_DIR"

export PRETTY_LISTENER_FFMPEG_DIR="$FFMPEG_DIR"
export PRETTY_LISTENER_FFMPEG_MANIFEST="$FFMPEG_MANIFEST"
export PRETTY_LISTENER_BUILD_CAPABILITIES="$CAPABILITIES"
export PRETTY_LISTENER_ICON="$ICONS_DIR/pretty-listener-256.png"
export PRETTY_LISTENER_BUILD_MODE=onedir
export PRETTY_LISTENER_EXECUTABLE_NAME=pretty-listener
export PRETTY_LISTENER_DISTRIBUTION_NAME=PrettyListener
rm -rf "$PYINSTALLER_DIST"
"$VENV/bin/python" -m PyInstaller --noconfirm --clean --distpath "$PYINSTALLER_DIST" --workpath "$BUILD_ROOT/work" packaging/pretty_listener.spec
xvfb-run -a env QT_QPA_PLATFORM=xcb "$PYINSTALLER_DIST/PrettyListener/pretty-listener" --self-test --data-dir "$BUILD_ROOT/self-test-payload" --self-test-report "$BUILD_ROOT/self-test-linux-payload.json"

DEB_ROOT="$BUILD_ROOT/deb"
rm -rf "$DEB_ROOT"
mkdir -p "$DEB_ROOT/DEBIAN" "$DEB_ROOT/opt/pretty-listener" "$DEB_ROOT/usr/bin" "$DEB_ROOT/usr/share/applications" "$DEB_ROOT/usr/share/icons/hicolor/256x256/apps"
cp -a "$PYINSTALLER_DIST/PrettyListener/." "$DEB_ROOT/opt/pretty-listener/"
sed "s/@VERSION@/$VERSION/g" packaging/linux/control.in > "$DEB_ROOT/DEBIAN/control"
install -m 0755 packaging/linux/pretty-listener-launcher "$DEB_ROOT/usr/bin/pretty-listener"
install -m 0644 packaging/linux/pretty-listener.desktop "$DEB_ROOT/usr/share/applications/pretty-listener.desktop"
install -m 0644 "$ICONS_DIR/pretty-listener-256.png" "$DEB_ROOT/usr/share/icons/hicolor/256x256/apps/pretty-listener.png"
DEB_ARTIFACT="$RELEASE_DIR/pretty-listener_${VERSION}_amd64.deb"
dpkg-deb --build --root-owner-group "$DEB_ROOT" "$DEB_ARTIFACT"
DEB_SMOKE_ROOT="$BUILD_ROOT/deb-smoke"
rm -rf "$DEB_SMOKE_ROOT"
dpkg-deb -x "$DEB_ARTIFACT" "$DEB_SMOKE_ROOT"
xvfb-run -a env \
    QT_QPA_PLATFORM=xcb \
    PRETTY_LISTENER_APP_ROOT="$DEB_SMOKE_ROOT/opt/pretty-listener" \
    "$DEB_SMOKE_ROOT/usr/bin/pretty-listener" \
    --self-test \
    --data-dir "$BUILD_ROOT/self-test-deb" \
    --self-test-report "$RELEASE_DIR/self-test-linux-deb.json"

if [[ ! -x "$LINUXDEPLOY" ]]; then
    echo "linuxdeploy is missing or not executable: $LINUXDEPLOY" >&2
    exit 1
fi
APPDIR="$BUILD_ROOT/AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib/pretty-listener" "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a "$PYINSTALLER_DIST/PrettyListener/." "$APPDIR/usr/lib/pretty-listener/"
install -m 0755 packaging/linux/pretty-listener-launcher "$APPDIR/usr/bin/pretty-listener"
install -m 0755 "$(command -v pactl)" "$APPDIR/usr/bin/pactl"
install -m 0755 "$(command -v parec)" "$APPDIR/usr/bin/parec"
install -m 0644 packaging/linux/pretty-listener.desktop "$APPDIR/usr/share/applications/pretty-listener.desktop"
install -m 0644 "$ICONS_DIR/pretty-listener-256.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/pretty-listener.png"
export APPIMAGE_EXTRACT_AND_RUN=1
export OUTPUT="$RELEASE_DIR/PrettyListener-${VERSION}-x86_64.AppImage"
APPIMAGE_LIBRARY_PATH="$APPDIR/usr/lib/pretty-listener/_internal/pillow.libs:$APPDIR/usr/lib/pretty-listener/_internal${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
env LD_LIBRARY_PATH="$APPIMAGE_LIBRARY_PATH" "$LINUXDEPLOY" --appdir "$APPDIR" \
    --desktop-file "$APPDIR/usr/share/applications/pretty-listener.desktop" \
    --icon-file "$APPDIR/usr/share/icons/hicolor/256x256/apps/pretty-listener.png" \
    --output appimage
chmod +x "$OUTPUT"
xvfb-run -a env QT_QPA_PLATFORM=xcb "$OUTPUT" --self-test --data-dir "$BUILD_ROOT/self-test-appimage" --self-test-report "$RELEASE_DIR/self-test-linux-appimage.json"
echo "Linux artifacts: $RELEASE_DIR"
