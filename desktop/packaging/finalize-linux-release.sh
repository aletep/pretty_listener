#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

SIGNING_KEY="${PRETTY_LISTENER_LINUX_SIGNING_KEY:-}"
if [[ -z "$SIGNING_KEY" || ! -f "$SIGNING_KEY" ]]; then
    echo "PRETTY_LISTENER_LINUX_SIGNING_KEY must point to the Ed25519 private key" >&2
    exit 2
fi

VERSION="$(python3 packaging/release_tools.py version)"
python3 packaging/finalize_linux_release.py \
    --version "$VERSION" \
    --release-dir "dist/release/$VERSION" \
    --private-key "$SIGNING_KEY" \
    --public-key "$ROOT/../release/keys/linux-ed25519-public.pem" \
    --ffmpeg-manifest packaging/ffmpeg-manifest.json \
    --linuxdeploy-manifest packaging/linuxdeploy-manifest.json

echo "Signed Linux release: dist/release/$VERSION"
