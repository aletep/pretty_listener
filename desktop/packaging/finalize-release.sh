#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VERSION="$(python3 packaging/release_tools.py version)"
FFMPEG_MANIFEST="${PRETTY_LISTENER_FFMPEG_MANIFEST:-packaging/ffmpeg-manifest.json}"
PARAKEET_RUNTIME_MANIFEST="${PRETTY_LISTENER_PARAKEET_RUNTIME_MANIFEST:-packaging/parakeet-runtime-manifest.json}"
LINUXDEPLOY_MANIFEST="${PRETTY_LISTENER_LINUXDEPLOY_MANIFEST:-packaging/linuxdeploy-manifest.json}"
python3 packaging/release_tools.py check-release-inputs \
    --ffmpeg-manifest "$FFMPEG_MANIFEST" \
    --parakeet-runtime-manifest "$PARAKEET_RUNTIME_MANIFEST" \
    --linuxdeploy-manifest "$LINUXDEPLOY_MANIFEST"
python3 packaging/finalize_release.py \
    --version "$VERSION" \
    --release-dir "dist/release/$VERSION" \
    --ffmpeg-manifest "$FFMPEG_MANIFEST" \
    --parakeet-runtime-manifest "$PARAKEET_RUNTIME_MANIFEST" \
    --linuxdeploy-manifest "$LINUXDEPLOY_MANIFEST"
echo "Release manifest and checksums: dist/release/$VERSION"
