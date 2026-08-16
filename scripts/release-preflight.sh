#!/usr/bin/env bash
set -Eeuo pipefail

REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-code}"

usage() {
    cat <<'EOF'
Usage: scripts/release-preflight.sh [code|publish]

  code     Run reproducible source, test, build, UI-smoke, and manifest gates.
  publish  Run all code gates plus disposable PostgreSQL, production overlay,
           native release-input, signed-download, cloud-config, and clean-tree gates.

Required for publish mode:
  PRETTY_LISTENER_RELEASE_TEST_DATABASE_URL
      URL of a disposable PostgreSQL database. Migration tests modify this database.
  PRETTY_LISTENER_PRODUCTION_KUSTOMIZE_DIR
      Kustomize overlay with all production sentinels replaced.
  PRETTY_LISTENER_RELEASE_API_BASE_URL
  PRETTY_LISTENER_RELEASE_OIDC_ISSUER

Tool paths may be overridden with PRETTY_LISTENER_UV_BIN,
PRETTY_LISTENER_FLUTTER_BIN, PRETTY_LISTENER_NODE_BIN,
PRETTY_LISTENER_NPM_BIN, PRETTY_LISTENER_KUBECTL_BIN, and CHROME_PATH.
EOF
}

case "$MODE" in
    code | publish) ;;
    -h | --help | help)
        usage
        exit 0
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac

section() {
    printf '\n== %s ==\n' "$1"
}

fail() {
    printf 'release-preflight: %s\n' "$1" >&2
    exit 2
}

require_executable() {
    local value="$1"
    local label="$2"
    [[ -n "$value" && -x "$value" ]] || fail "$label executable was not found: ${value:-unset}"
}

require_environment() {
    local name="$1"
    [[ -n "${!name:-}" ]] || fail "$name is required in publish mode"
}

command_path() {
    command -v "$1" 2>/dev/null || true
}

toolchain_cache="${XDG_CACHE_HOME:-${HOME}/.cache}/pretty-listener/toolchains"
uv_bin="${PRETTY_LISTENER_UV_BIN:-$(command_path uv)}"
flutter_bin="${PRETTY_LISTENER_FLUTTER_BIN:-$(command_path flutter)}"
node_bin="${PRETTY_LISTENER_NODE_BIN:-$(command_path node)}"
npm_bin="${PRETTY_LISTENER_NPM_BIN:-$(command_path npm)}"

if [[ -z "$flutter_bin" && -x "$toolchain_cache/flutter/bin/flutter" ]]; then
    flutter_bin="$toolchain_cache/flutter/bin/flutter"
fi
if [[ -z "$node_bin" && -d "$toolchain_cache" ]]; then
    node_bin="$(find "$toolchain_cache" -maxdepth 3 -type f -path '*/bin/node' -perm -u+x \
        -print 2>/dev/null | sort -V | tail -n 1)"
fi
if [[ -z "$npm_bin" && -n "$node_bin" && -x "$(dirname "$node_bin")/npm" ]]; then
    npm_bin="$(dirname "$node_bin")/npm"
fi

backend_python="${PRETTY_LISTENER_BACKEND_PYTHON:-$REPOSITORY_ROOT/backend/.venv/bin/python}"
desktop_python="${PRETTY_LISTENER_DESKTOP_PYTHON:-$REPOSITORY_ROOT/desktop/.venv/bin/python}"
shellcheck_bin="${PRETTY_LISTENER_SHELLCHECK_BIN:-$(command_path shellcheck)}"
docker_bin="${PRETTY_LISTENER_DOCKER_BIN:-$(command_path docker)}"
rg_bin="${PRETTY_LISTENER_RG_BIN:-$(command_path rg)}"
kubectl_bin="${PRETTY_LISTENER_KUBECTL_BIN:-$(command_path kubectl)}"
k3s_bin="${PRETTY_LISTENER_K3S_BIN:-$(command_path k3s)}"

require_executable "$uv_bin" uv
require_executable "$flutter_bin" Flutter
require_executable "$node_bin" Node.js
require_executable "$npm_bin" npm
require_executable "$shellcheck_bin" shellcheck
require_executable "$docker_bin" Docker
require_executable "$rg_bin" ripgrep
if [[ -z "$kubectl_bin" && -z "$k3s_bin" ]]; then
    fail "kubectl or k3s is required to render Kubernetes overlays"
fi

temporary_root="$(mktemp -d /tmp/pretty-listener-release-preflight.XXXXXX)"
preview_pid=""

cleanup() {
    if [[ -n "$preview_pid" ]]; then
        kill "$preview_pid" 2>/dev/null || true
        wait "$preview_pid" 2>/dev/null || true
    fi
    case "$temporary_root" in
        /tmp/pretty-listener-release-preflight.*)
            rm -rf -- "$temporary_root"
            ;;
    esac
}
trap cleanup EXIT INT TERM

render_kustomize() {
    local source="$1"
    local output="$2"
    if [[ -n "$kubectl_bin" ]]; then
        "$kubectl_bin" kustomize "$source" >"$output"
    else
        "$k3s_bin" kubectl kustomize "$source" >"$output"
    fi
    [[ -s "$output" ]] || fail "Kustomize rendered an empty manifest for $source"
}

section "Repository integrity"
git -C "$REPOSITORY_ROOT" diff --check
source_revision="$(git -C "$REPOSITORY_ROOT" rev-parse HEAD)"
[[ "$source_revision" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]] || \
    fail "Git did not return a full source revision"

section "Backend lock, quality, and tests"
(
    cd "$REPOSITORY_ROOT/backend"
    "$uv_bin" lock --check
    "$uv_bin" sync --locked --extra dev
    require_executable "$backend_python" "backend Python"
    "$uv_bin" pip check --python "$backend_python"
    "$backend_python" -m ruff format --check .
    "$backend_python" -m ruff check .
    "$backend_python" -m mypy pretty_listener_backend
    "$backend_python" -m pytest -q
)

section "Repository credential-pattern audit"
"$backend_python" - "$REPOSITORY_ROOT" <<'PY'
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
listed = subprocess.check_output(
    ["git", "ls-files", "-co", "--exclude-standard", "-z"],
    cwd=root,
)
patterns = {
    "private key": re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    ),
    "JWT": re.compile(
        r"\beyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\."
        r"[A-Za-z0-9_-]{10,}\b"
    ),
    "GitHub token": re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]{20,}\b"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "OpenAI API key": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
}
findings: list[str] = []
checked = 0
for raw_path in listed.split(b"\0"):
    if not raw_path:
        continue
    path = root / raw_path.decode()
    if not path.is_file() or any(
        part in {".venv", "node_modules", "build", "dist"} for part in path.parts
    ):
        continue
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        continue
    checked += 1
    for label, pattern in patterns.items():
        if pattern.search(source):
            findings.append(f"{path.relative_to(root)}: possible {label}")
if findings:
    raise SystemExit("Credential-pattern audit failed:\n" + "\n".join(findings))
print(f"credential-pattern audit: {checked} text files checked")
PY

section "Desktop lock, tests, and source self-test"
(
    cd "$REPOSITORY_ROOT/desktop"
    "$uv_bin" lock --check
    "$uv_bin" sync --locked --extra dev
    require_executable "$desktop_python" "desktop Python"
    "$uv_bin" pip check --python "$desktop_python"
    QT_QPA_PLATFORM=offscreen "$desktop_python" -m pytest -q
    QT_QPA_PLATFORM=offscreen \
        XDG_CONFIG_HOME="$temporary_root/desktop-config" \
        XDG_DATA_HOME="$temporary_root/desktop-data" \
        XDG_CACHE_HOME="$temporary_root/desktop-cache" \
        "$desktop_python" -m pretty_listener --self-test \
        --data-dir "$temporary_root/desktop-self-test" \
        --self-test-report "$temporary_root/desktop-self-test.json"
)

section "Flutter analysis, tests, and production web build"
# Dart's analysis-server LSP transport is currently unreliable when the project
# path contains non-ASCII characters. Run static analysis from an isolated
# ASCII-only copy so the release gate is deterministic on localized developer
# workstations; tests/build still run against the actual checkout below.
flutter_analysis_root="$temporary_root/flutter-app"
mkdir -p "$flutter_analysis_root"
tar \
    --exclude='./.dart_tool' \
    --exclude='./build' \
    --exclude='./.git' \
    -C "$REPOSITORY_ROOT/frontend/app" -cf - . \
    | tar -C "$flutter_analysis_root" -xf -
flutter_no_proxy="127.0.0.1,localhost,::1"
if [[ -n "${NO_PROXY:-}" ]]; then
    flutter_no_proxy="${NO_PROXY},${flutter_no_proxy}"
fi
(
    cd "$flutter_analysis_root"
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" pub get --enforce-lockfile
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" analyze
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" test
)
(
    cd "$REPOSITORY_ROOT/frontend/app"
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" pub get --enforce-lockfile
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" build web --release --base-href /app/ \
        --dart-define=DEMO_MODE=false \
        --dart-define=API_BASE_URL=https://api.release-preflight.test \
        --dart-define=OIDC_ISSUER=https://identity.release-preflight.test/realms/pretty-listener \
        --dart-define=OIDC_WEB_CLIENT_ID=pretty-listener-web \
        --dart-define=OIDC_MOBILE_CLIENT_ID=pretty-listener-mobile \
        --dart-define=OIDC_GOOGLE_ENABLED=false \
        --dart-define=OIDC_YANDEX_ENABLED=false \
        --dart-define=BUILD_SOURCE_REVISION="$source_revision"
)

section "Landing lock, release validation, and static build"
node_toolchain_dir="$(dirname "$node_bin")"
(
    cd "$REPOSITORY_ROOT/frontend/landing"
    env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" ci --ignore-scripts
    env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run test:release
    env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run check
    env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run build
    env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run mount:app
)

run_landing_smoke() {
    local site_root="$1"
    local functional_mode="$2"
    local output_root="$3"
    local preview_port

    preview_port="$("$backend_python" - <<'PY'
import socket

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    print(listener.getsockname()[1])
PY
)"
    (
    cd "$REPOSITORY_ROOT/frontend/landing"
    HOST=127.0.0.1 PORT="$preview_port" PREVIEW_ROOT="$site_root" \
        env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run preview:site \
        >"$temporary_root/landing-preview.log" 2>&1
) &
    preview_pid=$!
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$backend_python" - "$preview_port" <<'PY'
import sys
import time
import urllib.request

url = f"http://127.0.0.1:{sys.argv[1]}/"
for _ in range(100):
    try:
        with urllib.request.urlopen(url, timeout=1) as response:
            if response.status == 200:
                break
    except OSError:
        time.sleep(0.1)
else:
    raise SystemExit(f"Landing preview did not become ready: {url}")
PY
    (
    cd "$REPOSITORY_ROOT/frontend/landing"
    BASE_URL="http://127.0.0.1:$preview_port" \
        FUNCTIONAL_MODE="$functional_mode" \
        FUNCTIONAL_OUTPUT="$output_root" \
        env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run test:functional
    )
    kill "$preview_pid" 2>/dev/null || true
    wait "$preview_pid" 2>/dev/null || true
    preview_pid=""
}

section "Landing production browser auth smoke"
run_landing_smoke \
    "$REPOSITORY_ROOT/frontend/landing/dist" \
    production \
    "$temporary_root/browser-production-smoke"

section "Flutter demo interaction build and browser smoke"
(
    cd "$flutter_analysis_root"
    env NO_PROXY="$flutter_no_proxy" no_proxy="$flutter_no_proxy" \
        "$flutter_bin" build web --profile --base-href /app/ \
        --dart-define=DEMO_MODE=true
)
browser_site_root="$temporary_root/browser-demo-site"
cp -a "$REPOSITORY_ROOT/frontend/landing/dist" "$browser_site_root"
rm -rf -- "$browser_site_root/app"
cp -a "$flutter_analysis_root/build/web" "$browser_site_root/app"
run_landing_smoke \
    "$browser_site_root" \
    demo \
    "$temporary_root/browser-demo-smoke"

section "Infrastructure manifests and shell scripts"
"$docker_bin" compose -f "$REPOSITORY_ROOT/infra/compose.yaml" config --quiet
render_kustomize "$REPOSITORY_ROOT/infra/k8s/base" "$temporary_root/k8s-base.yaml"
render_kustomize "$REPOSITORY_ROOT/infra/k8s/dev" "$temporary_root/k8s-dev.yaml"
local_render_tool="${kubectl_bin:-$k3s_bin}"
PRETTY_LISTENER_KUBECTL_BIN="$local_render_tool" \
    "$REPOSITORY_ROOT/infra/scripts/render-local-manifests.sh" \
    >"$temporary_root/k8s-local.yaml"
[[ -s "$temporary_root/k8s-local.yaml" ]] || fail \
    "the resolved local Kubernetes manifest is empty"
if "$rg_bin" -n '\.local\.invalid|PRETTY_LISTENER_LOCAL_IP\.invalid' \
    "$temporary_root/k8s-local.yaml"; then
    fail "the resolved local Kubernetes manifest still contains sentinels"
fi
"$backend_python" -m compileall -q \
    "$REPOSITORY_ROOT/infra/scripts" \
    "$REPOSITORY_ROOT/scripts"
(
    cd "$REPOSITORY_ROOT"
    "$backend_python" -m pytest -q scripts/tests
)
while IFS= read -r -d '' script; do
    bash -n "$script"
    "$shellcheck_bin" -x "$script"
done < <(
    find "$REPOSITORY_ROOT/desktop/packaging" "$REPOSITORY_ROOT/infra/scripts" \
        "$REPOSITORY_ROOT/scripts" -type f -name '*.sh' -print0
)

if [[ "$MODE" == "publish" ]]; then
    section "Disposable PostgreSQL release tests"
    require_environment PRETTY_LISTENER_RELEASE_TEST_DATABASE_URL
    (
        cd "$REPOSITORY_ROOT/backend"
        TEST_DATABASE_URL="$PRETTY_LISTENER_RELEASE_TEST_DATABASE_URL" \
            "$backend_python" -m pytest -q \
            tests/test_desktop_cloud_postgres.py \
            tests/test_migrations.py::test_alembic_upgrade_on_empty_postgresql
    )

    section "Production Kubernetes overlay"
    require_environment PRETTY_LISTENER_PRODUCTION_KUSTOMIZE_DIR
    production_overlay="$PRETTY_LISTENER_PRODUCTION_KUSTOMIZE_DIR"
    [[ -d "$production_overlay" ]] || fail \
        "PRETTY_LISTENER_PRODUCTION_KUSTOMIZE_DIR is not a directory"
    render_kustomize "$production_overlay" "$temporary_root/k8s-production.yaml"
    if "$rg_bin" -n \
        'CHANGE_ME|example\.invalid|pretty-listener-backend\.invalid|sha256:0{64}|:[[:space:]]*latest([[:space:]]|$)' \
        "$temporary_root/k8s-production.yaml"; then
        fail "production Kubernetes overlay still contains release sentinels"
    fi
    "$backend_python" "$REPOSITORY_ROOT/scripts/validate_production_manifest.py" \
        "$temporary_root/k8s-production.yaml"

    section "Native release inputs and production cloud config"
    require_environment PRETTY_LISTENER_RELEASE_API_BASE_URL
    require_environment PRETTY_LISTENER_RELEASE_OIDC_ISSUER
    (
        cd "$REPOSITORY_ROOT/desktop"
        "$desktop_python" packaging/release_tools.py validate-cloud-config \
            --api-base-url "$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
            --oidc-issuer "$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
            --oidc-client-id "${PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID:-pretty-listener-desktop}"
        "$desktop_python" packaging/release_tools.py check-release-inputs
    )

    section "Signed public downloads"
    (
        cd "$REPOSITORY_ROOT/frontend/landing"
        env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run validate:downloads
        env PATH="$node_toolchain_dir:${PATH}" "$npm_bin" run build
    )

    section "Clean release checkout"
    (
        cd "$REPOSITORY_ROOT/desktop"
        "$desktop_python" packaging/release_tools.py check-clean
    )
fi

section "Final repository integrity"
git -C "$REPOSITORY_ROOT" diff --check
printf '\nPretty Listener %s preflight passed.\n' "$MODE"
