#!/usr/bin/env bash
set -euo pipefail

if ! command -v skopeo >/dev/null; then
  echo "Missing skopeo; run infra/scripts/prepare-rootless-host.sh first." >&2
  exit 1
fi

image_dir="${HOME}/.local/share/pretty-listener/k3s/agent/images"
blob_cache="${HOME}/.cache/pretty-listener/image-blobs"
mkdir -p "${image_dir}" "${blob_cache}"

containerd_images=
for socket in /proc/[0-9]*/root/run/k3s/containerd/containerd.sock; do
  if [[ -S ${socket} ]]; then
    containerd_images=$("${HOME}/.local/bin/k3s" ctr \
      --address "${socket}" \
      --namespace k8s.io \
      images list -q 2>/dev/null || true)
    [[ -n ${containerd_images} ]] && break
  fi
done

if [[ $# -gt 0 ]]; then
  images=("$@")
else
  images=(
    docker.io/rancher/local-path-provisioner:v0.0.36
    docker.io/library/postgres:16-alpine
    docker.io/apache/kafka:3.9.0
    quay.io/minio/minio:RELEASE.2025-04-22T22-12-26Z
    quay.io/minio/mc:RELEASE.2025-04-16T18-13-26Z
    docker.io/library/redis:7.4-alpine
    quay.io/keycloak/keycloak:26.2.5
  )
fi

for image in "${images[@]}"; do
  archive_name=${image//\//_}
  archive_name=${archive_name//:/_}
  archive_name=${archive_name//@/_}
  archive="${image_dir}/${archive_name}.tar"
  partial="${archive}.part"

  if [[ ${FORCE_IMAGE_PREFETCH:-0} != 1 ]] \
    && grep -Fxq "${image}" <<<"${containerd_images}"; then
    echo "Using containerd image ${image}."
    continue
  fi
  if [[ -s ${archive} && ${FORCE_IMAGE_PREFETCH:-0} != 1 ]]; then
    echo "Using cached ${image}."
    continue
  fi

  echo "Fetching ${image}..."
  rm -f "${partial}"
  skopeo \
    --override-arch amd64 \
    --override-os linux \
    copy \
    --quiet \
    --retry-times 3 \
    --src-shared-blob-dir "${blob_cache}" \
    "docker://${image}" \
    "oci-archive:${partial}:${image}"
  mv "${partial}" "${archive}"
done

echo "Local image archives are ready for K3s import."
