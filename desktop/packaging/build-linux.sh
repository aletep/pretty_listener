#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
SUMMARY_ACCELERATOR="${PRETTY_LISTENER_SUMMARY_ACCELERATOR:-cpu}"
INCLUDE_PARAKEET_RUNTIME="${PRETTY_LISTENER_INCLUDE_PARAKEET_RUNTIME:-0}"
RELEASE_API_BASE_URL="${PRETTY_LISTENER_RELEASE_API_BASE_URL:-}"
RELEASE_OIDC_ISSUER="${PRETTY_LISTENER_RELEASE_OIDC_ISSUER:-}"
RELEASE_OIDC_CLIENT_ID="${PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID:-pretty-listener-desktop}"
FFMPEG_MANIFEST="${PRETTY_LISTENER_FFMPEG_MANIFEST:-$ROOT/packaging/ffmpeg-manifest.json}"
PARAKEET_RUNTIME_MANIFEST="${PRETTY_LISTENER_PARAKEET_RUNTIME_MANIFEST:-$ROOT/packaging/parakeet-runtime-manifest.json}"
LINUXDEPLOY_MANIFEST="${PRETTY_LISTENER_LINUXDEPLOY_MANIFEST:-$ROOT/packaging/linuxdeploy-manifest.json}"
if [[ -z "$RELEASE_API_BASE_URL" || -z "$RELEASE_OIDC_ISSUER" ]]; then
    echo "Set PRETTY_LISTENER_RELEASE_API_BASE_URL and PRETTY_LISTENER_RELEASE_OIDC_ISSUER to production HTTPS URLs" >&2
    exit 2
fi
python3 packaging/release_tools.py validate-cloud-config \
    --api-base-url "$RELEASE_API_BASE_URL" \
    --oidc-issuer "$RELEASE_OIDC_ISSUER" \
    --oidc-client-id "$RELEASE_OIDC_CLIENT_ID"
case "$SUMMARY_ACCELERATOR" in
    cpu|cuda) ;;
    *)
        echo "PRETTY_LISTENER_SUMMARY_ACCELERATOR must be cpu or cuda" >&2
        exit 2
        ;;
esac
case "$INCLUDE_PARAKEET_RUNTIME" in
    0|1) ;;
    *)
        echo "PRETTY_LISTENER_INCLUDE_PARAKEET_RUNTIME must be 0 or 1" >&2
        exit 2
        ;;
esac
LINUX_READINESS_ARGS=(
    check-linux-release-inputs
    --ffmpeg-manifest "$FFMPEG_MANIFEST"
    --linuxdeploy-manifest "$LINUXDEPLOY_MANIFEST"
    --parakeet-runtime-manifest "$PARAKEET_RUNTIME_MANIFEST"
)
if [[ "$INCLUDE_PARAKEET_RUNTIME" == "1" ]]; then
    LINUX_READINESS_ARGS+=(--include-parakeet)
fi
python3 packaging/release_tools.py "${LINUX_READINESS_ARGS[@]}"
FLAVOR_SUFFIX=""
if [[ "$SUMMARY_ACCELERATOR" == "cuda" ]]; then
    FLAVOR_SUFFIX="-nvidia"
fi

if [[ "${1:-}" != "--inside-container" ]]; then
    REPOSITORY_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || printf '%s\n' "$ROOT")"
    CONTAINER_ROOT=/workspace
    if [[ "$ROOT" != "$REPOSITORY_ROOT" ]]; then
        CONTAINER_ROOT="/workspace/${ROOT#"$REPOSITORY_ROOT"/}"
    fi

    python3 packaging/release_tools.py check-arch x86_64
    HOST_FFMPEG_DIR="${PRETTY_LISTENER_FFMPEG_DIR:-$ROOT/packaging/vendor/ffmpeg/linux-x64/bin}"
    HOST_PARAKEET_RUNTIME_SOURCE_DIR="${PRETTY_LISTENER_PARAKEET_RUNTIME_SOURCE_DIR:-$ROOT/packaging/vendor/parakeet-runtime/linux-x64-cpu}"
    HOST_LLAMA_CUDA_WHEEL="${PRETTY_LISTENER_LLAMA_CUDA_WHEEL:-$ROOT/packaging/vendor/llama-cpp-cuda/llama_cpp_python-0.3.25-py3-none-linux_x86_64.whl}"
    HOST_LLAMA_CUDA_MANIFEST="${PRETTY_LISTENER_LLAMA_CUDA_MANIFEST:-$ROOT/packaging/llama-cuda-wheel-manifest.json}"
    HOST_LINUXDEPLOY="${PRETTY_LISTENER_LINUXDEPLOY:-$ROOT/packaging/vendor/tools/linuxdeploy-x86_64.AppImage}"
    python3 packaging/fetch_ffmpeg_bundle.py \
        --manifest "$FFMPEG_MANIFEST" \
        --target linux-x64 \
        --output "$HOST_FFMPEG_DIR"
    if [[ "$SUMMARY_ACCELERATOR" == "cuda" ]]; then
        python3 packaging/release_tools.py verify-llama-cuda-wheel \
            --target linux-x64 \
            --manifest "$HOST_LLAMA_CUDA_MANIFEST" \
            --wheel "$HOST_LLAMA_CUDA_WHEEL"
    fi
    python3 packaging/fetch_linuxdeploy.py \
        --manifest "$LINUXDEPLOY_MANIFEST" \
        --output "$HOST_LINUXDEPLOY"
    BASE_IMAGE="ubuntu:22.04@sha256:0199853f6d6b20b0424f3c5694a72a62764f01e6a771b1eb48a4197848986c7e"
    if [[ "$SUMMARY_ACCELERATOR" == "cuda" ]]; then
        BASE_IMAGE="nvidia/cuda:12.4.1-runtime-ubuntu22.04@sha256:cff3a0d82d2c2b47bab252d67fa9b34a20ef4c50781d98501b5c7367ea9afd10"
    fi
    CONTAINER_ENGINE="${PRETTY_LISTENER_CONTAINER_ENGINE:-auto}"
    if [[ "$CONTAINER_ENGINE" == "auto" ]]; then
        if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
            CONTAINER_ENGINE=docker
        elif command -v buildah >/dev/null 2>&1; then
            CONTAINER_ENGINE=buildah
        else
            echo "A working Docker daemon or rootless Buildah is required" >&2
            exit 2
        fi
    fi
    case "$CONTAINER_ENGINE" in
        docker)
            docker info >/dev/null
            docker build \
                --build-arg "BASE_IMAGE=$BASE_IMAGE" \
                -t "pretty-listener-release-linux${FLAVOR_SUFFIX}" \
                -f packaging/linux/Dockerfile .
            CONTAINER_RUN_ARGS=(
                --rm
                --user "$(id -u):$(id -g)"
                --workdir "$CONTAINER_ROOT"
            )
            ;;
        buildah)
            buildah bud --layers \
                --build-arg "BASE_IMAGE=$BASE_IMAGE" \
                -t "pretty-listener-release-linux${FLAVOR_SUFFIX}" \
                -f packaging/linux/Dockerfile .
            CONTAINER_RUN_ARGS=(--workingdir "$CONTAINER_ROOT")
            ;;
        *)
            echo "PRETTY_LISTENER_CONTAINER_ENGINE must be auto, docker, or buildah" >&2
            exit 2
            ;;
    esac
    CONTAINER_RUN_ARGS+=(
        -e HOME=/tmp/pretty-listener-home
        -e PRETTY_LISTENER_SUMMARY_ACCELERATOR="$SUMMARY_ACCELERATOR"
        -e PRETTY_LISTENER_INCLUDE_PARAKEET_RUNTIME="$INCLUDE_PARAKEET_RUNTIME"
        -e PRETTY_LISTENER_RELEASE_API_BASE_URL="$RELEASE_API_BASE_URL"
        -e PRETTY_LISTENER_RELEASE_OIDC_ISSUER="$RELEASE_OIDC_ISSUER"
        -e PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID="$RELEASE_OIDC_CLIENT_ID"
        -v "$REPOSITORY_ROOT:/workspace"
    )

    map_release_input() {
        local host_path="$1"
        local label="$2"
        local resolved
        resolved="$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$host_path")"
        if [[ ! -e "$resolved" ]]; then
            echo "Release input is missing: $resolved" >&2
            exit 2
        fi
        if [[ "$resolved" == "$REPOSITORY_ROOT" ]]; then
            MAPPED_RELEASE_INPUT=/workspace
        elif [[ "$resolved" == "$REPOSITORY_ROOT/"* ]]; then
            MAPPED_RELEASE_INPUT="/workspace/${resolved#"$REPOSITORY_ROOT"/}"
        else
            MAPPED_RELEASE_INPUT="/release-inputs/$label"
            CONTAINER_RUN_ARGS+=(-v "$resolved:$MAPPED_RELEASE_INPUT:ro")
        fi
    }

    map_release_input "$HOST_FFMPEG_DIR" ffmpeg-bin
    CONTAINER_FFMPEG_DIR="$MAPPED_RELEASE_INPUT"
    map_release_input "$FFMPEG_MANIFEST" ffmpeg-manifest.json
    CONTAINER_FFMPEG_MANIFEST="$MAPPED_RELEASE_INPUT"
    map_release_input "$HOST_LINUXDEPLOY" linuxdeploy-x86_64.AppImage
    CONTAINER_LINUXDEPLOY="$MAPPED_RELEASE_INPUT"
    map_release_input "$LINUXDEPLOY_MANIFEST" linuxdeploy-manifest.json
    CONTAINER_LINUXDEPLOY_MANIFEST="$MAPPED_RELEASE_INPUT"
    CONTAINER_RUN_ARGS+=(
        -e PRETTY_LISTENER_FFMPEG_DIR="$CONTAINER_FFMPEG_DIR"
        -e PRETTY_LISTENER_FFMPEG_MANIFEST="$CONTAINER_FFMPEG_MANIFEST"
        -e PRETTY_LISTENER_LINUXDEPLOY="$CONTAINER_LINUXDEPLOY"
        -e PRETTY_LISTENER_LINUXDEPLOY_MANIFEST="$CONTAINER_LINUXDEPLOY_MANIFEST"
    )
    if [[ "$INCLUDE_PARAKEET_RUNTIME" == "1" ]]; then
        map_release_input "$HOST_PARAKEET_RUNTIME_SOURCE_DIR" parakeet-runtime
        CONTAINER_PARAKEET_RUNTIME_SOURCE_DIR="$MAPPED_RELEASE_INPUT"
        map_release_input "$PARAKEET_RUNTIME_MANIFEST" parakeet-manifest.json
        CONTAINER_PARAKEET_RUNTIME_MANIFEST="$MAPPED_RELEASE_INPUT"
        CONTAINER_RUN_ARGS+=(
            -e PRETTY_LISTENER_PARAKEET_RUNTIME_SOURCE_DIR="$CONTAINER_PARAKEET_RUNTIME_SOURCE_DIR"
            -e PRETTY_LISTENER_PARAKEET_RUNTIME_MANIFEST="$CONTAINER_PARAKEET_RUNTIME_MANIFEST"
        )
    fi
    if [[ "$SUMMARY_ACCELERATOR" == "cuda" ]]; then
        map_release_input "$HOST_LLAMA_CUDA_WHEEL" llama-cuda.whl
        CONTAINER_LLAMA_CUDA_WHEEL="$MAPPED_RELEASE_INPUT"
        map_release_input "$HOST_LLAMA_CUDA_MANIFEST" llama-cuda-manifest.json
        CONTAINER_LLAMA_CUDA_MANIFEST="$MAPPED_RELEASE_INPUT"
        CONTAINER_RUN_ARGS+=(
            -e PRETTY_LISTENER_LLAMA_CUDA_WHEEL="$CONTAINER_LLAMA_CUDA_WHEEL"
            -e PRETTY_LISTENER_LLAMA_CUDA_MANIFEST="$CONTAINER_LLAMA_CUDA_MANIFEST"
        )
    fi
    USE_HOST_NETWORK=0
    for PROXY_VARIABLE in HTTP_PROXY HTTPS_PROXY NO_PROXY http_proxy https_proxy no_proxy; do
        PROXY_VALUE="${!PROXY_VARIABLE:-}"
        if [[ -n "$PROXY_VALUE" ]]; then
            CONTAINER_RUN_ARGS+=(-e "$PROXY_VARIABLE=$PROXY_VALUE")
        fi
        if [[ "$PROXY_VALUE" =~ ^https?://(127\.0\.0\.1|localhost)(:[0-9]+)?(/|$) ]]; then
            USE_HOST_NETWORK=1
        fi
    done
    if [[ "$USE_HOST_NETWORK" == 1 ]]; then
        CONTAINER_RUN_ARGS+=(--network host)
    fi
    if [[ "$CONTAINER_ENGINE" == "docker" ]]; then
        docker run "${CONTAINER_RUN_ARGS[@]}" \
            "pretty-listener-release-linux${FLAVOR_SUFFIX}"
    else
        BUILD_CONTAINER="pretty-listener-release-linux-build-$$"
        cleanup_build_container() {
            buildah rm "$BUILD_CONTAINER" >/dev/null 2>&1 || true
        }
        trap cleanup_build_container EXIT INT TERM
        buildah from --pull-never --name "$BUILD_CONTAINER" \
            "pretty-listener-release-linux${FLAVOR_SUFFIX}" >/dev/null
        buildah run "${CONTAINER_RUN_ARGS[@]}" "$BUILD_CONTAINER" \
            bash packaging/build-linux.sh --inside-container
        cleanup_build_container
        trap - EXIT INT TERM
    fi
    exit 0
fi

VERSION="$(python3.11 packaging/release_tools.py version)"
BUILD_ROOT="$ROOT/.build/linux-x64${FLAVOR_SUFFIX}"
VENV="$BUILD_ROOT/venv"
RELEASE_DIR="$ROOT/dist/release/$VERSION"
PYINSTALLER_DIST="$BUILD_ROOT/pyinstaller"
ICONS_DIR="$BUILD_ROOT/icons"
FFMPEG_DIR="${PRETTY_LISTENER_FFMPEG_DIR:-$ROOT/packaging/vendor/ffmpeg/linux-x64/bin}"
LINUXDEPLOY="${PRETTY_LISTENER_LINUXDEPLOY:-$ROOT/packaging/vendor/tools/linuxdeploy-x86_64.AppImage}"
LINUXDEPLOY_MANIFEST="${PRETTY_LISTENER_LINUXDEPLOY_MANIFEST:-$ROOT/packaging/linuxdeploy-manifest.json}"
CAPABILITIES="$BUILD_ROOT/build-capabilities.json"
CLOUD_CONFIG="$BUILD_ROOT/cloud-config.json"
PARAKEET_RUNTIME_SOURCE_DIR="${PRETTY_LISTENER_PARAKEET_RUNTIME_SOURCE_DIR:-$ROOT/packaging/vendor/parakeet-runtime/linux-x64-cpu}"
PARAKEET_RUNTIME_DIR="$BUILD_ROOT/parakeet-runtime/linux-x64-cpu"
LLAMA_CUDA_WHEEL="${PRETTY_LISTENER_LLAMA_CUDA_WHEEL:-$ROOT/packaging/vendor/llama-cpp-cuda/llama_cpp_python-0.3.25-py3-none-linux_x86_64.whl}"
LLAMA_CUDA_MANIFEST="${PRETTY_LISTENER_LLAMA_CUDA_MANIFEST:-$ROOT/packaging/llama-cuda-wheel-manifest.json}"

mkdir -p "$BUILD_ROOT" "$RELEASE_DIR" "$ICONS_DIR" /tmp/pretty-listener-home
rm -rf "$VENV"
python3.11 -m venv "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" packaging/release_tools.py write-cloud-config \
    --output "$CLOUD_CONFIG" \
    --api-base-url "$RELEASE_API_BASE_URL" \
    --oidc-issuer "$RELEASE_OIDC_ISSUER" \
    --oidc-client-id "$RELEASE_OIDC_CLIENT_ID"
if [[ "$SUMMARY_ACCELERATOR" == "cuda" ]]; then
    "$VENV/bin/python" packaging/release_tools.py verify-llama-cuda-wheel \
        --target linux-x64 \
        --manifest "$LLAMA_CUDA_MANIFEST" \
        --wheel "$LLAMA_CUDA_WHEEL"
    "$VENV/bin/python" -m pip install --force-reinstall --no-deps "$LLAMA_CUDA_WHEEL"
fi
"$VENV/bin/python" -m pip install -c packaging/locks/linux-py311.txt ".[dev,build]"
"$VENV/bin/python" packaging/release_tools.py verify-installed-package-data
if [[ "$SUMMARY_ACCELERATOR" == "cuda" ]]; then
    "$VENV/bin/python" -c 'from pretty_listener.runtime import probe_builtin_summary_accelerator; detected = probe_builtin_summary_accelerator(); assert detected == "cuda", f"llama.cpp CUDA runtime probe returned {detected}"'
fi
"$VENV/bin/python" packaging/release_tools.py check-clean
"$VENV/bin/python" -m pytest -q
"$VENV/bin/python" packaging/prepare_icons.py --source packaging/assets/pretty-listener-1024.png --destination "$ICONS_DIR"
"$VENV/bin/python" packaging/release_tools.py verify-ffmpeg --target linux-x64 --manifest "$FFMPEG_MANIFEST" --binary-dir "$FFMPEG_DIR"
rm -rf "$PARAKEET_RUNTIME_DIR"
CAPABILITY_ARGS=(
    --output "$CAPABILITIES"
    --platform linux
    --architecture x86_64
    --audio-backend PulseAudio
    --summary-accelerator "$SUMMARY_ACCELERATOR"
    --binary-dir "$FFMPEG_DIR"
)
if [[ "$INCLUDE_PARAKEET_RUNTIME" == "1" ]]; then
    "$VENV/bin/python" packaging/release_tools.py stage-parakeet-runtime \
        --target linux-x64-cpu \
        --manifest "$PARAKEET_RUNTIME_MANIFEST" \
        --runtime-dir "$PARAKEET_RUNTIME_SOURCE_DIR" \
        --output "$PARAKEET_RUNTIME_DIR"
    CAPABILITY_ARGS+=(--parakeet-runtime-dir "$PARAKEET_RUNTIME_DIR")
fi
"$VENV/bin/python" packaging/release_tools.py write-capabilities \
    "${CAPABILITY_ARGS[@]}"

export PRETTY_LISTENER_FFMPEG_DIR="$FFMPEG_DIR"
export PRETTY_LISTENER_FFMPEG_MANIFEST="$FFMPEG_MANIFEST"
export PRETTY_LISTENER_BUILD_CAPABILITIES="$CAPABILITIES"
export PRETTY_LISTENER_CLOUD_CONFIG="$CLOUD_CONFIG"
if [[ "$INCLUDE_PARAKEET_RUNTIME" == "1" ]]; then
    export PRETTY_LISTENER_PARAKEET_RUNTIME_DIR="$PARAKEET_RUNTIME_DIR"
    export PRETTY_LISTENER_PARAKEET_RUNTIME_TARGET=linux-x64-cpu
else
    unset PRETTY_LISTENER_PARAKEET_RUNTIME_DIR
    unset PRETTY_LISTENER_PARAKEET_RUNTIME_TARGET
fi
export PRETTY_LISTENER_ICON="$ICONS_DIR/pretty-listener-256.png"
export PRETTY_LISTENER_BUILD_MODE=onedir
export PRETTY_LISTENER_EXECUTABLE_NAME=pretty-listener
export PRETTY_LISTENER_DISTRIBUTION_NAME=PrettyListener
rm -rf "$PYINSTALLER_DIST"
"$VENV/bin/python" -m PyInstaller --noconfirm --clean --distpath "$PYINSTALLER_DIST" --workpath "$BUILD_ROOT/work" packaging/pretty_listener.spec
"$VENV/bin/python" packaging/release_tools.py verify-no-bundled-nvidia-runtime --root "$PYINSTALLER_DIST/PrettyListener"
"$VENV/bin/python" packaging/release_tools.py verify-no-bundled-pyav --root "$PYINSTALLER_DIST/PrettyListener"
rm -rf "$BUILD_ROOT/self-test-payload"
xvfb-run -a env QT_QPA_PLATFORM=xcb "$PYINSTALLER_DIST/PrettyListener/pretty-listener" --self-test --data-dir "$BUILD_ROOT/self-test-payload" --self-test-report "$BUILD_ROOT/self-test-linux-payload.json"

DEB_ROOT="$BUILD_ROOT/deb"
rm -rf "$DEB_ROOT"
mkdir -p "$DEB_ROOT/DEBIAN" "$DEB_ROOT/opt/pretty-listener" "$DEB_ROOT/usr/bin" "$DEB_ROOT/usr/share/applications" "$DEB_ROOT/usr/share/icons/hicolor/256x256/apps"
cp -a "$PYINSTALLER_DIST/PrettyListener/." "$DEB_ROOT/opt/pretty-listener/"
sed "s/@VERSION@/$VERSION/g" packaging/linux/control.in > "$DEB_ROOT/DEBIAN/control"
install -m 0755 packaging/linux/pretty-listener-launcher "$DEB_ROOT/usr/bin/pretty-listener"
install -m 0644 packaging/linux/pretty-listener.desktop "$DEB_ROOT/usr/share/applications/pretty-listener.desktop"
install -m 0644 "$ICONS_DIR/pretty-listener-256.png" "$DEB_ROOT/usr/share/icons/hicolor/256x256/apps/pretty-listener.png"
DEB_ARTIFACT="$RELEASE_DIR/pretty-listener${FLAVOR_SUFFIX}_${VERSION}_amd64.deb"
dpkg-deb --build --root-owner-group "$DEB_ROOT" "$DEB_ARTIFACT"
DEB_SMOKE_ROOT="$BUILD_ROOT/deb-smoke"
rm -rf "$DEB_SMOKE_ROOT"
dpkg-deb -x "$DEB_ARTIFACT" "$DEB_SMOKE_ROOT"
rm -rf "$BUILD_ROOT/self-test-deb"
xvfb-run -a env \
    QT_QPA_PLATFORM=xcb \
    PRETTY_LISTENER_APP_ROOT="$DEB_SMOKE_ROOT/opt/pretty-listener" \
    "$DEB_SMOKE_ROOT/usr/bin/pretty-listener" \
    --self-test \
    --data-dir "$BUILD_ROOT/self-test-deb" \
    --self-test-report "$RELEASE_DIR/self-test-linux${FLAVOR_SUFFIX}-deb.json"

"$VENV/bin/python" packaging/fetch_linuxdeploy.py \
    --manifest "$LINUXDEPLOY_MANIFEST" \
    --output "$LINUXDEPLOY"
[[ -x "$LINUXDEPLOY" ]] || {
    echo "linuxdeploy is not executable: $LINUXDEPLOY" >&2
    exit 1
}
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
export OUTPUT="$RELEASE_DIR/PrettyListener-${VERSION}${FLAVOR_SUFFIX}-x86_64.AppImage"
APPIMAGE_LIBRARY_PATH="$APPDIR/usr/lib/pretty-listener/_internal/pillow.libs:$APPDIR/usr/lib/pretty-listener/_internal${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
env LD_LIBRARY_PATH="$APPIMAGE_LIBRARY_PATH" "$LINUXDEPLOY" --appdir "$APPDIR" \
    --desktop-file "$APPDIR/usr/share/applications/pretty-listener.desktop" \
    --icon-file "$APPDIR/usr/share/icons/hicolor/256x256/apps/pretty-listener.png" \
    --output appimage
if ! "$VENV/bin/python" packaging/release_tools.py \
    verify-no-bundled-nvidia-runtime --root "$APPDIR"; then
    rm -f "$OUTPUT"
    exit 1
fi
if ! "$VENV/bin/python" packaging/release_tools.py \
    verify-no-bundled-pyav --root "$APPDIR"; then
    rm -f "$OUTPUT"
    exit 1
fi
chmod +x "$OUTPUT"
rm -rf "$BUILD_ROOT/self-test-appimage"
xvfb-run -a env QT_QPA_PLATFORM=xcb "$OUTPUT" --self-test --data-dir "$BUILD_ROOT/self-test-appimage" --self-test-report "$RELEASE_DIR/self-test-linux${FLAVOR_SUFFIX}-appimage.json"
echo "Linux artifacts: $RELEASE_DIR"
