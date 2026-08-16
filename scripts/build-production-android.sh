#!/usr/bin/env bash
set -Eeuo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_ROOT="$REPOSITORY_ROOT/frontend/app"
VALIDATOR="$REPOSITORY_ROOT/scripts/validate_android_release.py"
PINNED_CERTIFICATE="$REPOSITORY_ROOT/release/keys/android-release-certificate.pem"
APK_PATH="$APP_ROOT/build/app/outputs/flutter-apk/app-release.apk"
APK_METADATA_PATH="$APP_ROOT/build/app/outputs/apk/release/output-metadata.json"

fail() {
    printf 'build-production-android: %s\n' "$1" >&2
    exit 2
}

require_environment() {
    local name="$1"
    [[ -n "${!name:-}" ]] || fail "$name is required"
}

require_executable() {
    local value="$1"
    local label="$2"
    [[ -n "$value" && -x "$value" ]] || fail "$label executable was not found: ${value:-unset}"
}

command_path() {
    command -v "$1" 2>/dev/null || true
}

latest_android_tool() {
    local tool_name="$1"
    local sdk_root="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-}}"
    if [[ -z "$sdk_root" && -f "$APP_ROOT/android/local.properties" ]]; then
        sdk_root="$(sed -n 's/^sdk\.dir=//p' "$APP_ROOT/android/local.properties" | tail -n 1)"
    fi
    if [[ -z "$sdk_root" ]]; then
        sdk_root="${XDG_CACHE_HOME:-${HOME}/.cache}/pretty-listener/toolchains/android-sdk"
    fi
    [[ -d "$sdk_root/build-tools" ]] || return 0
    find "$sdk_root/build-tools" -mindepth 2 -maxdepth 2 -type f \
        -name "$tool_name" -perm -u+x -print 2>/dev/null | sort -V | tail -n 1
}

require_environment PRETTY_LISTENER_RELEASE_API_BASE_URL
require_environment PRETTY_LISTENER_RELEASE_OIDC_ISSUER
require_environment PRETTY_LISTENER_ANDROID_KEYSTORE
require_environment PRETTY_LISTENER_ANDROID_STORE_PASSWORD
require_environment PRETTY_LISTENER_ANDROID_KEY_ALIAS
require_environment PRETTY_LISTENER_ANDROID_KEY_PASSWORD
require_environment PRETTY_LISTENER_ANDROID_RELEASE_CERT_SHA256

if [[ "${PRETTY_LISTENER_ALLOW_DEBUG_RELEASE_SIGNING:-false}" =~ ^([Tt][Rr][Uu][Ee]|1|yes)$ ]]; then
    fail "PRETTY_LISTENER_ALLOW_DEBUG_RELEASE_SIGNING must not be enabled"
fi

toolchain_cache="${XDG_CACHE_HOME:-${HOME}/.cache}/pretty-listener/toolchains"
flutter_bin="${PRETTY_LISTENER_FLUTTER_BIN:-$(command_path flutter)}"
if [[ -z "$flutter_bin" && -x "$toolchain_cache/flutter/bin/flutter" ]]; then
    flutter_bin="$toolchain_cache/flutter/bin/flutter"
fi
keytool_bin="${PRETTY_LISTENER_KEYTOOL:-$(command_path keytool)}"
if [[ -z "$keytool_bin" && -n "${JAVA_HOME:-}" && -x "$JAVA_HOME/bin/keytool" ]]; then
    keytool_bin="$JAVA_HOME/bin/keytool"
fi
if [[ -z "$keytool_bin" && -x "$toolchain_cache/jdk-17/bin/keytool" ]]; then
    keytool_bin="$toolchain_cache/jdk-17/bin/keytool"
fi
apksigner_bin="${PRETTY_LISTENER_APKSIGNER:-$(command_path apksigner)}"
if [[ -z "$apksigner_bin" ]]; then
    apksigner_bin="$(latest_android_tool apksigner)"
fi
aapt_bin="${PRETTY_LISTENER_AAPT:-$(command_path aapt)}"
if [[ -z "$aapt_bin" ]]; then
    aapt_bin="$(latest_android_tool aapt)"
fi
python_bin="${PRETTY_LISTENER_BACKEND_PYTHON:-$REPOSITORY_ROOT/backend/.venv/bin/python}"
if [[ ! -x "$python_bin" ]]; then
    python_bin="$(command_path python3)"
fi

require_executable "$flutter_bin" Flutter
require_executable "$keytool_bin" keytool
require_executable "$apksigner_bin" apksigner
require_executable "$aapt_bin" aapt
require_executable "$python_bin" Python
[[ -f "$VALIDATOR" ]] || fail "Android release validator is missing"
[[ -f "$PINNED_CERTIFICATE" ]] || fail "pinned Android release certificate is missing"

java_home="${JAVA_HOME:-$(cd "$(dirname "$keytool_bin")/.." && pwd)}"
require_executable "$java_home/bin/java" Java
export JAVA_HOME="$java_home"
export PATH="$JAVA_HOME/bin:$PATH"

source_revision="$(git -C "$REPOSITORY_ROOT" rev-parse HEAD)"

validate_preflight() {
    "$python_bin" "$VALIDATOR" preflight \
        --repository-root "$REPOSITORY_ROOT" \
        --api-base-url "$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
        --oidc-issuer "$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
        --source-revision "$source_revision" \
        --expected-cert-sha256 "$PRETTY_LISTENER_ANDROID_RELEASE_CERT_SHA256" \
        --keystore "$PRETTY_LISTENER_ANDROID_KEYSTORE" \
        --key-alias "$PRETTY_LISTENER_ANDROID_KEY_ALIAS" \
        --pinned-certificate "$PINNED_CERTIFICATE" \
        --keytool "$keytool_bin"
}

umask 077
validate_preflight

flutter_no_proxy="127.0.0.1,localhost,::1"
if [[ -n "${NO_PROXY:-}" ]]; then
    flutter_no_proxy="${NO_PROXY},${flutter_no_proxy}"
fi

(
    cd "$APP_ROOT"
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" pub get --enforce-lockfile
)

# pub get must not have rewritten any committed generated or lock files.
validate_preflight

(
    cd "$APP_ROOT"
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        PRETTY_LISTENER_ALLOW_DEBUG_RELEASE_SIGNING=false \
        "$flutter_bin" build apk --release \
        --dart-define=DEMO_MODE=false \
        --dart-define=DEV_USER= \
        --dart-define=ALLOW_INSECURE_LOCAL_HTTP=false \
        --dart-define="API_BASE_URL=$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
        --dart-define="OIDC_ISSUER=$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
        --dart-define=OIDC_MOBILE_CLIENT_ID=pretty-listener-mobile \
        --dart-define=OIDC_GOOGLE_ENABLED=false \
        --dart-define=OIDC_YANDEX_ENABLED=false \
        --dart-define="BUILD_SOURCE_REVISION=$source_revision"
)

"$python_bin" "$VALIDATOR" artifact \
    --api-base-url "$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
    --oidc-issuer "$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
    --source-revision "$source_revision" \
    --expected-cert-sha256 "$PRETTY_LISTENER_ANDROID_RELEASE_CERT_SHA256" \
    --apk "$APK_PATH" \
    --metadata "$APK_METADATA_PATH" \
    --apksigner "$apksigner_bin" \
    --aapt "$aapt_bin"

printf 'Production Android artifacts are ready:\n  %s\n  %s\n' \
    "$APK_PATH" "$APK_METADATA_PATH"
