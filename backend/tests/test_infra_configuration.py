from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
IMAGE_SENTINEL = "pretty-listener-backend.invalid/repository@sha256:" + "0" * 64


def _oidc_client(realm: dict[str, object], client_id: str) -> dict[str, object]:
    clients = realm["clients"]
    assert isinstance(clients, list)
    return next(
        client
        for client in clients
        if isinstance(client, dict) and client.get("clientId") == client_id
    )


def _assert_api_audience_mapper(client: dict[str, object]) -> None:
    mappers = client["protocolMappers"]
    assert isinstance(mappers, list)
    mapper = next(
        item
        for item in mappers
        if isinstance(item, dict) and item.get("name") == "pretty-listener-api-audience"
    )
    assert mapper["protocolMapper"] == "oidc-audience-mapper"
    assert mapper["config"] == {
        "included.client.audience": "pretty-listener-api",
        "id.token.claim": "false",
        "access.token.claim": "true",
        "introspection.token.claim": "true",
    }


def test_keycloak_desktop_client_accepts_ephemeral_loopback_port_with_pkce() -> None:
    realm_path = REPOSITORY_ROOT / "infra/keycloak/pretty-listener-realm.json"
    realm = json.loads(realm_path.read_text(encoding="utf-8"))
    client = _oidc_client(realm, "pretty-listener-desktop")

    # The native client binds an OS-selected port at 127.0.0.1:<port>/callback.
    # Keycloak 26 treats a trailing authority wildcard as the dynamic-port
    # pattern; a path wildcard after an omitted port does not match it.
    assert client["redirectUris"] == ["http://127.0.0.1:*"]
    assert client["publicClient"] is True
    assert client["directAccessGrantsEnabled"] is False
    assert client["attributes"] == {"pkce.code.challenge.method": "S256"}
    _assert_api_audience_mapper(client)


def test_keycloak_mobile_client_uses_exact_fixed_loopback_redirect_with_pkce() -> None:
    realm_path = REPOSITORY_ROOT / "infra/keycloak/pretty-listener-realm.json"
    realm = json.loads(realm_path.read_text(encoding="utf-8"))
    client = _oidc_client(realm, "pretty-listener-mobile")

    # The Flutter native flow binds this fixed port and callback path. Keeping
    # the registration exact avoids granting the mobile client arbitrary
    # loopback ports or paths.
    assert client["redirectUris"] == ["http://127.0.0.1:43871/"]
    assert client["publicClient"] is True
    assert client["standardFlowEnabled"] is True
    assert client["directAccessGrantsEnabled"] is False
    assert client["attributes"] == {"pkce.code.challenge.method": "S256"}
    assert client.get("webOrigins") in (None, [])
    _assert_api_audience_mapper(client)


def test_embedded_development_realm_matches_canonical_keycloak_realm() -> None:
    realm_path = REPOSITORY_ROOT / "infra/keycloak/pretty-listener-realm.json"
    canonical = json.loads(realm_path.read_text(encoding="utf-8"))
    dependencies_path = REPOSITORY_ROOT / "infra/k8s/dev/dependencies.yaml"
    embedded_line = next(
        line.strip()
        for line in dependencies_path.read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith('{"realm":"pretty-listener"')
    )

    assert json.loads(embedded_line) == canonical


def test_local_cluster_templates_are_portable_and_reconcile_existing_realm() -> None:
    local_paths = [
        REPOSITORY_ROOT / "infra/k8s/local/backend-config-patch.yaml",
        REPOSITORY_ROOT / "infra/k8s/local/ingress.yaml",
        REPOSITORY_ROOT / "infra/k8s/local/keycloak-patch.yaml",
        REPOSITORY_ROOT / "infra/keycloak/pretty-listener-realm.json",
    ]
    local_templates = "\n".join(path.read_text(encoding="utf-8") for path in local_paths)
    assert "192.168.0.237" not in local_templates
    assert "pretty-listener.local.invalid" in local_templates

    renderer = REPOSITORY_ROOT / "infra/scripts/render-local-manifests.py"
    sample = " ".join(
        (
            "pretty-listener.local.invalid",
            "admin.pretty-listener.local.invalid",
            "auth.pretty-listener.local.invalid",
            "objects.pretty-listener.local.invalid",
            "minio.pretty-listener.local.invalid",
            "PRETTY_LISTENER_LOCAL_IP.invalid",
        )
    )
    rendered = subprocess.run(
        [
            sys.executable,
            str(renderer),
            "--ip",
            "10.20.30.40",
            "--host",
            "listener.dev.test",
        ],
        input=sample,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert rendered == (
        "listener.dev.test admin.listener.dev.test auth.listener.dev.test "
        "objects.listener.dev.test minio.listener.dev.test 10.20.30.40"
    )
    unresolved = subprocess.run(
        [
            sys.executable,
            str(renderer),
            "--ip",
            "10.20.30.40",
            "--host",
            "listener.dev.test",
        ],
        input="unknown.local.invalid",
        capture_output=True,
        text=True,
    )
    assert unresolved.returncode != 0
    assert "unresolved local-cluster manifest sentinel" in unresolved.stderr

    runtime_placeholder = subprocess.run(
        [
            sys.executable,
            str(renderer),
            "--ip",
            "10.20.30.40",
            "--host",
            "listener.dev.test",
        ],
        input="data:\n  S3_BUCKET: CHANGE_ME_BUCKET\n",
        capture_output=True,
        text=True,
    )
    assert runtime_placeholder.returncode != 0
    assert "unresolved local runtime placeholder: S3_BUCKET" in runtime_placeholder.stderr

    development_config = (REPOSITORY_ROOT / "infra/k8s/dev/backend-config-patch.yaml").read_text(
        encoding="utf-8"
    )
    dependencies = (REPOSITORY_ROOT / "infra/k8s/dev/dependencies.yaml").read_text(encoding="utf-8")
    configured_bucket = re.search(r"^  S3_BUCKET: ([A-Za-z0-9.-]+)$", development_config, re.M)
    lifecycle_buckets = set(re.findall(r"local/([A-Za-z0-9.-]+)", dependencies))
    assert configured_bucket is not None
    assert configured_bucket.group(1) == "pretty-listener-audio"
    assert lifecycle_buckets == {configured_bucket.group(1)}

    kubectl_bin = shutil.which("kubectl") or shutil.which("k3s")
    rootless_k3s = Path.home() / ".local/bin/k3s"
    if kubectl_bin is None and rootless_k3s.is_file():
        kubectl_bin = str(rootless_k3s)
    if kubectl_bin is not None:
        render_environment = os.environ.copy()
        render_environment.update(
            PRETTY_LISTENER_KUBECTL_BIN=kubectl_bin,
            PRETTY_LISTENER_LOCAL_IP="10.20.30.40",
            PRETTY_LISTENER_LOCAL_HOST="listener.dev.test",
        )
        local_render = subprocess.run(
            [str(REPOSITORY_ROOT / "infra/scripts/render-local-manifests.sh")],
            check=True,
            capture_output=True,
            env=render_environment,
            text=True,
        ).stdout
        assert "S3_BUCKET: pretty-listener-audio" in local_render
        assert not re.search(
            r"^\s*S3_BUCKET:\s*(?:CHANGE_ME|.*example\.invalid)", local_render, re.M
        )

    bootstrap = (REPOSITORY_ROOT / "infra/scripts/bootstrap-local-cluster.sh").read_text(
        encoding="utf-8"
    )
    render_shell = (REPOSITORY_ROOT / "infra/scripts/render-local-manifests.sh").read_text(
        encoding="utf-8"
    )
    reconcile = (REPOSITORY_ROOT / "infra/scripts/reconcile-local-keycloak.py").read_text(
        encoding="utf-8"
    )
    compose = (REPOSITORY_ROOT / "infra/compose.yaml").read_text(encoding="utf-8")
    assert "render-local-manifests.sh" in bootstrap
    assert "reconcile-local-keycloak.sh" in bootstrap
    lifecycle_delete = '"${K3S}" kubectl delete job minio-lifecycle'
    dependencies_apply = '"${ROOT}/infra/k8s/dev/dependencies.yaml"'
    assert lifecycle_delete in bootstrap
    assert "-n pretty-listener-data --ignore-not-found" in bootstrap
    assert bootstrap.index(lifecycle_delete) < bootstrap.index(dependencies_apply)
    assert "PRETTY_LISTENER_KUBECTL_BIN" in render_shell
    assert "command -v kubectl" in render_shell
    assert '"pretty-listener-mobile"' in reconcile
    assert 'method="PUT"' in reconcile
    assert re.search(r"^  keycloak-config:$", compose, re.M)
    assert "python /config/reconcile-local-keycloak.py" in compose
    assert re.search(
        r"^      keycloak-config:\n        condition: service_completed_successfully$",
        compose,
        re.M,
    )


def test_backend_container_and_production_manifests_are_reproducible() -> None:
    dockerfile = (REPOSITORY_ROOT / "backend/Dockerfile").read_text(encoding="utf-8")
    dockerignore = (REPOSITORY_ROOT / ".dockerignore").read_text(encoding="utf-8")
    for excluded in (
        "/INDEX.md",
        "/WEBSITE_AGENT_PROMPT.md",
        "/recovery.passphrase",
        "/website-agent-handoff-*.tar.gz.gpg",
        "/release-signing-backup-*.tar.gz.gpg",
        "**/.build/",
        "**/.dart_tool/",
        "**/.gradle/",
    ):
        assert excluded in dockerignore
    assert re.search(
        r"^FROM ghcr\.io/astral-sh/uv:0\.12\.1@sha256:[0-9a-f]{64} AS uv$",
        dockerfile,
        re.M,
    )
    assert re.search(r"^FROM python:3\.11-slim@sha256:[0-9a-f]{64} AS runtime$", dockerfile, re.M)
    assert "COPY backend/uv.lock ./" in dockerfile
    assert (
        "COPY backend/pyproject.toml backend/README.md backend/build-constraints.txt ./"
        in dockerfile
    )
    assert "uv build --wheel" in dockerfile
    assert "--build-constraints /src/build-constraints.txt" in dockerfile
    assert "--require-hashes" in dockerfile
    assert "uv sync --locked --no-dev --no-install-project" in dockerfile
    assert "COPY --from=builder /dist/*.whl /tmp/" in dockerfile
    assert 'set -- /tmp/*.whl \\\n    && [ "$#" -eq 1 ]' in dockerfile
    assert 'uv pip install --no-deps "$1"' in dockerfile
    assert "pretty_listener_backend-0.1.0-py3-none-any.whl" not in dockerfile
    assert "uv pip check --python /app/.venv/bin/python" in dockerfile
    assert not re.search(r"^RUN\s+(?:python(?:3)?\s+-m\s+)?pip\s+install", dockerfile, re.M)
    assert "uv pip install --upgrade" not in dockerfile

    lock = (REPOSITORY_ROOT / "backend/uv.lock").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.11"' in lock

    for relative_path in ("infra/compose.yaml", "infra/k8s/dev/dependencies.yaml"):
        content = (REPOSITORY_ROOT / relative_path).read_text(encoding="utf-8")
        images = re.findall(r"^\s+image:\s+(\S+)$", content, re.M)
        assert images
        assert all(re.search(r"@sha256:[0-9a-f]{64}$", image) for image in images)

    manifests = [
        REPOSITORY_ROOT / f"infra/k8s/base/{name}.yaml"
        for name in ("api", "worker", "outbox", "cleanup", "migration-job")
    ]
    for manifest in manifests:
        content = manifest.read_text(encoding="utf-8")
        assert f"image: {IMAGE_SENTINEL}" in content
        assert ":latest" not in content


def test_production_manifest_keeps_required_inputs_as_failing_sentinels() -> None:
    config = (REPOSITORY_ROOT / "infra/k8s/base/configmap.yaml").read_text(encoding="utf-8")
    secret = (REPOSITORY_ROOT / "infra/k8s/base/secret.example.yaml").read_text(encoding="utf-8")
    for key in (
        "AUTH_ISSUER",
        "AUTH_JWKS_URL",
        "S3_ENDPOINT_URL",
        "S3_PUBLIC_ENDPOINT_URL",
        "S3_BUCKET",
        "SUMMARY_ENDPOINT_URL",
        "SUMMARY_MODEL",
        "BOOTSTRAP_PROVIDER_NAME",
        "BOOTSTRAP_PROVIDER_ENDPOINT",
        "BOOTSTRAP_PROVIDER_MODEL",
        "BOOTSTRAP_PROVIDER_SECRET_NAMESPACE",
        "BOOTSTRAP_PROVIDER_SECRET_NAME",
        "BOOTSTRAP_PROVIDER_SECRET_KEY",
        "BOOTSTRAP_ROUTE_NAME",
    ):
        assert re.search(rf"^  {key}: .*(?:example\.invalid|CHANGE_ME)", config, re.M)
    for key in (
        "DATABASE_URL",
        "CURSOR_SIGNING_KEY",
        "VOICEPRINT_MASTER_KEY",
        "S3_ACCESS_KEY",
        "S3_SECRET_KEY",
        "SUMMARY_API_KEY",
    ):
        assert re.search(rf"^  {key}: CHANGE_ME", secret, re.M)


def test_migration_job_bootstraps_provider_before_api_can_become_ready() -> None:
    migration = (REPOSITORY_ROOT / "infra/k8s/base/migration-job.yaml").read_text(encoding="utf-8")
    development = (REPOSITORY_ROOT / "infra/k8s/dev/backend-config-patch.yaml").read_text(
        encoding="utf-8"
    )

    assert "alembic -c /app/alembic.ini upgrade head" in migration
    assert "&& exec pretty-listener-bootstrap-provider" in migration
    assert re.search(r'^  BOOTSTRAP_PROVIDER_ENABLED: "false"$', development, re.M)
