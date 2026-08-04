#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VERSION="$(python3 packaging/release_tools.py version)"
python3 packaging/finalize_release.py --version "$VERSION" --release-dir "dist/release/$VERSION"
echo "Release manifest and checksums: dist/release/$VERSION"
