from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts.validate_android_release import (
    APPLICATION_ID,
    AndroidReleasePolicyError,
    certificate_sha256,
    normalize_fingerprint,
    parse_apk_metadata,
    parse_manifest_metadata,
    validate_apksigner_output,
    validate_clean_head,
    validate_keystore_identity,
    validate_output_metadata,
    validate_release_inputs,
)

REVISION = "a" * 40
FINGERPRINT = "b" * 64
API_BASE_URL = "https://prettylistener.ru/api"
OIDC_ISSUER = "https://prettylistener.ru/auth/realms/pretty-listener"


def test_accepts_canonical_public_release_inputs() -> None:
    result = validate_release_inputs(
        api_base_url=API_BASE_URL,
        oidc_issuer=OIDC_ISSUER,
        source_revision=REVISION.upper(),
        expected_certificate_sha256=":".join(["bb"] * 32),
    )

    assert result.api_base_url == API_BASE_URL
    assert result.oidc_issuer == OIDC_ISSUER
    assert result.source_revision == REVISION
    assert result.expected_certificate_sha256 == FINGERPRINT


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("api_base_url", "http://prettylistener.ru/api"),
        ("api_base_url", "https://prettylistener.ru"),
        ("api_base_url", "https://prettylistener.ru/v1"),
        ("api_base_url", "https://prettylistener.ru/api/"),
        ("api_base_url", "https://localhost/api"),
        ("api_base_url", "https://127.0.0.1/api"),
        ("api_base_url", "https://192.168.1.2/api"),
        ("api_base_url", "https://8.8.8.8/api"),
        ("api_base_url", "https://backend/api"),
        ("api_base_url", "https://api.release-preflight.test/api"),
        ("api_base_url", "https://prettylistener.ru:8443/api"),
        ("api_base_url", "https://prettylistener.ru/v1/../api"),
        ("api_base_url", "https://prettylistener.ru/api?"),
        ("oidc_issuer", "https://prettylistener.ru/auth/realms/demo"),
        ("oidc_issuer", "https://user:secret@prettylistener.ru/realms/pretty-listener"),
        ("oidc_issuer", "https://prettylistener.ru/realms/pretty-listener?debug=1"),
        ("source_revision", "main"),
        ("expected_certificate_sha256", "short"),
    ),
)
def test_rejects_nonproduction_or_ambiguous_inputs(field: str, value: str) -> None:
    arguments = {
        "api_base_url": API_BASE_URL,
        "oidc_issuer": OIDC_ISSUER,
        "source_revision": REVISION,
        "expected_certificate_sha256": FINGERPRINT,
    }
    arguments[field] = value

    with pytest.raises(AndroidReleasePolicyError):
        validate_release_inputs(**arguments)


def test_clean_head_gate_rejects_untracked_files(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", repository], check=True)
    subprocess.run(
        ["git", "-C", repository, "config", "user.email", "release@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", repository, "config", "user.name", "Release Test"],
        check=True,
    )
    (repository / "tracked.txt").write_text("release\n", encoding="utf-8")
    subprocess.run(["git", "-C", repository, "add", "tracked.txt"], check=True)
    subprocess.run(
        ["git", "-C", repository, "commit", "-qm", "test release"], check=True
    )
    revision = subprocess.run(
        ["git", "-C", repository, "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    validate_clean_head(repository, revision)
    (repository / "untracked.txt").write_text("unsafe\n", encoding="utf-8")

    with pytest.raises(AndroidReleasePolicyError, match="clean Git checkout"):
        validate_clean_head(repository, revision)


def test_keystore_identity_is_pinned_without_password_on_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    product_root = Path(__file__).resolve().parents[2]
    pinned = product_root / "release/keys/android-release-certificate.pem"
    expected = certificate_sha256(pinned.read_bytes())
    repository = tmp_path / "repository"
    repository.mkdir()
    keystore = tmp_path / "android-release.jks"
    keystore.write_bytes(b"not read by the mocked keytool")
    keystore.chmod(0o600)
    monkeypatch.setenv("PRETTY_LISTENER_ANDROID_STORE_PASSWORD", "not-printed")
    observed: list[str] = []

    def fake_keytool(arguments: list[str]) -> subprocess.CompletedProcess[str]:
        observed.extend(arguments)
        return subprocess.CompletedProcess(
            arguments,
            0,
            stdout=pinned.read_text(encoding="ascii"),
            stderr="",
        )

    validate_keystore_identity(
        repository_root=repository,
        keystore_path=keystore,
        key_alias="pretty-listener",
        expected_certificate_sha256=expected,
        pinned_certificate_path=pinned,
        keytool_path=Path("/test/keytool"),
        command_runner=fake_keytool,
    )

    assert "-storepass:env" in observed
    assert "PRETTY_LISTENER_ANDROID_STORE_PASSWORD" in observed
    assert os.environ["PRETTY_LISTENER_ANDROID_STORE_PASSWORD"] not in observed


def test_manifest_and_badging_parser_require_release_provenance() -> None:
    xml_tree = """
      E: meta-data (line=1)
        A: android:name(0x01010003)="com.prettylistener.release.API_BASE_URL"
        A: android:value(0x01010024)="https://prettylistener.ru/api"
      E: meta-data (line=2)
        A: android:name(0x01010003)="com.prettylistener.release.OIDC_ISSUER"
        A: android:value(0x01010024)="https://prettylistener.ru/auth/realms/pretty-listener"
      E: meta-data (line=3)
        A: android:name(0x01010003)="com.prettylistener.release.OIDC_MOBILE_CLIENT_ID"
        A: android:value(0x01010024)="pretty-listener-mobile"
      E: meta-data (line=4)
        A: android:name(0x01010003)="com.prettylistener.release.BUILD_SOURCE_REVISION"
        A: android:value(0x01010024)="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
      E: activity (line=5)
    """
    badging = """package: name='com.prettylistener.pretty_listener' versionCode='1' versionName='0.1.0'
sdkVersion:'24'
native-code: 'arm64-v8a' 'armeabi-v7a' 'x86_64'"""

    parsed_manifest = parse_manifest_metadata(xml_tree)
    result = parse_apk_metadata(badging, xml_tree)

    assert len(parsed_manifest) == 4
    assert result.application_id == APPLICATION_ID
    assert result.version_name == "0.1.0"
    assert result.version_code == 1
    assert result.min_sdk == 24
    assert result.native_abis == {"arm64-v8a", "armeabi-v7a", "x86_64"}
    assert result.api_base_url == API_BASE_URL
    assert result.source_revision == REVISION


def test_manifest_parser_rejects_duplicate_release_metadata() -> None:
    xml_tree = """
      E: meta-data (line=1)
        A: android:name="com.prettylistener.release.API_BASE_URL"
        A: android:value="https://prettylistener.ru/api"
      E: meta-data (line=2)
        A: android:name="com.prettylistener.release.API_BASE_URL"
        A: android:value="https://attacker.invalid/api"
    """

    with pytest.raises(AndroidReleasePolicyError, match="duplicate"):
        parse_manifest_metadata(xml_tree)


def test_apksigner_gate_requires_exact_single_signer_and_v2() -> None:
    output = "\n".join(
        (
            "Verifies",
            "Verified using v1 scheme (JAR signing): true",
            "Verified using v2 scheme (APK Signature Scheme v2): true",
            "Signer #1 certificate DN: CN=Pretty Listener Android Release",
            f"Signer #1 certificate SHA-256 digest: {FINGERPRINT}",
        )
    )

    validate_apksigner_output(output, FINGERPRINT)

    with pytest.raises(AndroidReleasePolicyError, match="v2"):
        validate_apksigner_output(
            output.replace("v2): true", "v2): false"), FINGERPRINT
        )
    with pytest.raises(AndroidReleasePolicyError, match="debug-signed"):
        validate_apksigner_output(
            output.replace("Pretty Listener Android Release", "Android Debug"),
            FINGERPRINT,
        )
    with pytest.raises(AndroidReleasePolicyError, match="unexpected"):
        validate_apksigner_output(output, "c" * 64)


def test_output_metadata_must_describe_one_universal_release(
    tmp_path: Path,
) -> None:
    badging = """package: name='com.prettylistener.pretty_listener' versionCode='7' versionName='1.2.3'
sdkVersion:'24'
native-code: 'arm64-v8a' 'armeabi-v7a' 'x86_64'"""
    xml_tree = "\n".join(
        f'  E: meta-data\n    A: android:name="{key}"\n    A: android:value="{value}"'
        for key, value in (
            ("com.prettylistener.release.API_BASE_URL", API_BASE_URL),
            ("com.prettylistener.release.OIDC_ISSUER", OIDC_ISSUER),
            (
                "com.prettylistener.release.OIDC_MOBILE_CLIENT_ID",
                "pretty-listener-mobile",
            ),
            ("com.prettylistener.release.BUILD_SOURCE_REVISION", REVISION),
        )
    )
    apk = parse_apk_metadata(badging, xml_tree)
    metadata = tmp_path / "output-metadata.json"
    payload = {
        "artifactType": {"type": "APK"},
        "applicationId": APPLICATION_ID,
        "variantName": "release",
        "elements": [
            {
                "versionCode": 7,
                "versionName": "1.2.3",
                "outputFile": "app-release.apk",
                "filters": [],
            }
        ],
    }
    metadata.write_text(json.dumps(payload), encoding="utf-8")

    validate_output_metadata(metadata, apk)
    payload["variantName"] = "debug"
    metadata.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(AndroidReleasePolicyError, match="universal APK"):
        validate_output_metadata(metadata, apk)

    metadata.write_text("[]", encoding="utf-8")
    with pytest.raises(AndroidReleasePolicyError, match="invalid"):
        validate_output_metadata(metadata, apk)


def test_normalize_fingerprint_rejects_non_sha256() -> None:
    with pytest.raises(AndroidReleasePolicyError):
        normalize_fingerprint("sha256:" + FINGERPRINT)
