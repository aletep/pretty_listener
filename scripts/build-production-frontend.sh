#!/usr/bin/env bash
set -Eeuo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLCHAIN_CACHE="${XDG_CACHE_HOME:-${HOME}/.cache}/pretty-listener/toolchains"

fail() {
    printf 'build-production-frontend: %s\n' "$1" >&2
    exit 2
}

require_environment() {
    local name="$1"
    [[ -n "${!name:-}" ]] || fail "$name is required"
}

command_path() {
    command -v "$1" 2>/dev/null || true
}

require_executable() {
    local value="$1"
    local label="$2"
    [[ -n "$value" && -x "$value" ]] || fail "$label executable was not found: ${value:-unset}"
}

require_environment SITE_URL
require_environment PRETTY_LISTENER_RELEASE_API_BASE_URL
require_environment PRETTY_LISTENER_RELEASE_OIDC_ISSUER

flutter_bin="${PRETTY_LISTENER_FLUTTER_BIN:-$(command_path flutter)}"
node_bin="${PRETTY_LISTENER_NODE_BIN:-$(command_path node)}"
npm_bin="${PRETTY_LISTENER_NPM_BIN:-$(command_path npm)}"
python_bin="${PRETTY_LISTENER_BUILD_PYTHON:-$(command_path python3)}"

if [[ -z "$flutter_bin" && -x "$TOOLCHAIN_CACHE/flutter/bin/flutter" ]]; then
    flutter_bin="$TOOLCHAIN_CACHE/flutter/bin/flutter"
fi
if [[ -z "$node_bin" && -d "$TOOLCHAIN_CACHE" ]]; then
    node_bin="$(find "$TOOLCHAIN_CACHE" -maxdepth 3 -type f -path '*/bin/node' -perm -u+x \
        -print 2>/dev/null | sort -V | tail -n 1)"
fi
if [[ -z "$npm_bin" && -n "$node_bin" && -x "$(dirname "$node_bin")/npm" ]]; then
    npm_bin="$(dirname "$node_bin")/npm"
fi

require_executable "$flutter_bin" Flutter
require_executable "$node_bin" Node.js
require_executable "$npm_bin" npm
require_executable "$python_bin" Python

source_revision="$(git -C "$REPOSITORY_ROOT" rev-parse HEAD)"
[[ "$source_revision" =~ ^([0-9a-fA-F]{40}|[0-9a-fA-F]{64})$ ]] || \
    fail "Git did not return a full source revision"
if [[ -n "$(git -C "$REPOSITORY_ROOT" status --porcelain=v1 --untracked-files=all --ignore-submodules=none)" ]]; then
    fail "production frontend must be built from a clean source checkout"
fi

validator="$REPOSITORY_ROOT/scripts/validate_frontend_release.py"
"$python_bin" "$validator" \
    --site-url "$SITE_URL" \
    --api-base-url "$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
    --oidc-issuer "$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
    --source-revision "$source_revision"

SITE_URL="${SITE_URL%/}"
PRETTY_LISTENER_RELEASE_API_BASE_URL="${PRETTY_LISTENER_RELEASE_API_BASE_URL%/}"
PRETTY_LISTENER_RELEASE_OIDC_ISSUER="${PRETTY_LISTENER_RELEASE_OIDC_ISSUER%/}"
oidc_google_enabled=false
oidc_yandex_enabled=false

flutter_no_proxy="127.0.0.1,localhost,::1"
if [[ -n "${NO_PROXY:-}" ]]; then
    flutter_no_proxy="${NO_PROXY},${flutter_no_proxy}"
fi

(
    cd "$REPOSITORY_ROOT/frontend/app"
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" pub get --enforce-lockfile
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" build web --release --base-href /app/ \
        --dart-define=DEMO_MODE=false \
        --dart-define=API_BASE_URL="$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
        --dart-define=OIDC_ISSUER="$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
        --dart-define=OIDC_WEB_CLIENT_ID=pretty-listener-web \
        --dart-define=OIDC_MOBILE_CLIENT_ID=pretty-listener-mobile \
        --dart-define=OIDC_GOOGLE_ENABLED="$oidc_google_enabled" \
        --dart-define=OIDC_YANDEX_ENABLED="$oidc_yandex_enabled" \
        --dart-define=ALLOW_INSECURE_LOCAL_HTTP=false \
        --dart-define=BUILD_SOURCE_REVISION="$source_revision"
)

node_toolchain_dir="$(dirname "$node_bin")"
(
    cd "$REPOSITORY_ROOT/frontend/landing"
    env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" ci --ignore-scripts
    env \
        PRETTY_LISTENER_LANDING_ROOT="$REPOSITORY_ROOT/frontend/landing" \
        PRETTY_LISTENER_REPOSITORY_ROOT="$REPOSITORY_ROOT" \
        PATH="$node_toolchain_dir:${PATH}" \
        "$npm_bin" run validate:downloads
    env SITE_URL="$SITE_URL" \
        PRETTY_LISTENER_LANDING_ROOT="$REPOSITORY_ROOT/frontend/landing" \
        PRETTY_LISTENER_REPOSITORY_ROOT="$REPOSITORY_ROOT" \
        PATH="$node_toolchain_dir:${PATH}" \
        "$npm_bin" run build
    env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run mount:app
)

"$python_bin" "$validator" \
    --site-url "$SITE_URL" \
    --api-base-url "$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
    --oidc-issuer "$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
    --source-revision "$source_revision" \
    --directory "$REPOSITORY_ROOT/frontend/landing/dist" \
    --rewrite-known-openid-default

printf 'Production frontend %s built at %s\n' \
    "$source_revision" "$REPOSITORY_ROOT/frontend/landing/dist"
