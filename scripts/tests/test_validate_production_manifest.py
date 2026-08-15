from __future__ import annotations

import pytest

from scripts.validate_production_manifest import (
    ManifestPolicyError,
    validate_manifest_text,
)

PINNED_IMAGE = "registry.example.test/pretty-listener:v1@sha256:" + "a" * 64


def _deployment(
    *,
    image: str = PINNED_IMAGE,
    init_image: str | None = None,
    environment_value: str = "https://api.example.test",
) -> str:
    init_containers = ""
    if init_image is not None:
        init_containers = f"""
      initContainers:
        - name: migrate
          image: {init_image}
"""
    return f"""
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  template:
    spec:
{init_containers}      containers:
        - name: api
          image: {image}
          env:
            - name: API_BASE_URL
              value: {environment_value}
"""


def test_accepts_digest_pins_https_and_loopback_http() -> None:
    source = (
        _deployment(environment_value="http://127.0.0.1:8000")
        + """
---
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: backend
spec:
  refreshInterval: 1h
"""
    )

    result = validate_manifest_text(source)

    assert result.document_count == 2
    assert result.image_count == 1


@pytest.mark.parametrize(
    "image",
    [
        "registry.example.test/pretty-listener:latest",
        "registry.example.test/pretty-listener:v1",
        "registry.example.test/pretty-listener@sha256:" + "0" * 63,
        "registry.example.test/pretty-listener@sha256:" + "0" * 64,
        "registry.example.test/pretty-listener@sha512:" + "0" * 128,
        "registry.example.test/pretty listener@sha256:" + "a" * 64,
        "registry.example.test/repository@tag@sha256:" + "a" * 64,
    ],
)
def test_rejects_every_mutable_or_non_sha256_container_image(image: str) -> None:
    with pytest.raises(ManifestPolicyError, match=r"containers\[0\]\.image"):
        validate_manifest_text(_deployment(image=image))


def test_rejects_unpinned_init_container_image() -> None:
    with pytest.raises(ManifestPolicyError, match=r"initContainers\[0\]\.image"):
        validate_manifest_text(
            _deployment(init_image="registry.example.test/migrate:v1")
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.test/v1",
        "HTTP://10.0.0.8:8000",
        r'{"endpoint":"http:\/\/backend.default.svc:8000"}',
    ],
)
def test_rejects_plaintext_http_to_non_loopback_hosts(url: str) -> None:
    with pytest.raises(ManifestPolicyError, match="must use HTTPS") as caught:
        validate_manifest_text(_deployment(environment_value=url))

    assert url not in str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8000",
        "http://worker.localhost:8000",
        "http://127.42.0.1:8000",
        "http://[::1]:8000",
        "http://[::ffff:127.0.0.1]:8000",
    ],
)
def test_allows_plaintext_http_only_for_loopback_hosts(url: str) -> None:
    validate_manifest_text(_deployment(environment_value=url))


@pytest.mark.parametrize("secret_field", ["data", "stringData"])
def test_rejects_populated_core_secret_without_echoing_its_value(
    secret_field: str,
) -> None:
    secret_value = "do-not-print-this-secret"
    source = (
        _deployment()
        + f"""
---
apiVersion: v1
kind: Secret
metadata:
  name: backend
{secret_field}:
  password: {secret_value}
"""
    )

    with pytest.raises(ManifestPolicyError, match="populated core Secret") as caught:
        validate_manifest_text(source)

    assert secret_value not in str(caught.value)


def test_rejects_empty_core_secret_as_an_unsafe_secret_source() -> None:
    source = (
        _deployment()
        + """
---
apiVersion: v1
kind: Secret
metadata:
  name: runtime-placeholder
"""
    )

    with pytest.raises(ManifestPolicyError, match="core Secret"):
        validate_manifest_text(source)


def test_rejects_empty_or_non_resource_manifests() -> None:
    with pytest.raises(ManifestPolicyError, match="no Kubernetes objects"):
        validate_manifest_text("---\n")
    with pytest.raises(ManifestPolicyError, match="Kubernetes object mapping"):
        validate_manifest_text("- not\n- an\n- object\n")


def test_yaml_parse_error_does_not_echo_source_content() -> None:
    secret_value = "do-not-print-this-secret"

    with pytest.raises(ManifestPolicyError, match="not valid YAML") as caught:
        validate_manifest_text(f"key: [{secret_value}\n")

    assert secret_value not in str(caught.value)
