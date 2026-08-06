#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
if ! command -v buildah >/dev/null; then
  echo "Missing buildah; run infra/scripts/prepare-rootless-host.sh first." >&2
  exit 1
fi
if [[ ! -f ${ROOT}/frontend/landing/dist/index.html ]]; then
  echo "Integrated frontend build is missing; build and mount it before creating the image." >&2
  exit 1
fi

image=docker.io/library/pretty-listener-frontend:local
storage_root="${HOME}/.local/share/pretty-listener/buildah"
run_root="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/pretty-listener-buildah"
image_dir="${HOME}/.local/share/pretty-listener/k3s/agent/images"
archive="${image_dir}/frontend.tar"
partial="${archive}.part"

mkdir -p "${storage_root}" "${run_root}" "${image_dir}"
rm -f "${partial}"

buildah \
  --root "${storage_root}" \
  --runroot "${run_root}" \
  --storage-driver vfs \
  bud \
  --isolation chroot \
  --layers \
  --tag "${image}" \
  --file "${ROOT}/frontend/landing/Dockerfile" \
  "${ROOT}"

buildah \
  --root "${storage_root}" \
  --runroot "${run_root}" \
  --storage-driver vfs \
  push \
  --quiet \
  "${image}" \
  "oci-archive:${partial}:${image}"
mv "${partial}" "${archive}"

echo "Frontend image archive is ready for K3s import: ${archive}"
