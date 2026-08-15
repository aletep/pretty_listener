from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
from email.message import Message
from pathlib import Path
from urllib.request import Request

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from scripts import fetch_release_bundle

_TEST_PRIVATE_KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
_TEST_PUBLIC_KEY = _TEST_PRIVATE_KEY.public_key().public_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
)


class _Response(io.BytesIO):
    def __init__(self, body: bytes, declared_size: int | None = None) -> None:
        super().__init__(body)
        self.headers = Message()
        if declared_size is not None:
            self.headers["Content-Length"] = str(declared_size)

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        self.close()


class _Opener:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.request = None
        self.timeout = None

    def open(self, request, timeout):
        self.request = request
        self.timeout = timeout
        return self.response


def _desktop_manifest(
    files: dict[str, bytes],
    *,
    public_key_sha256: str | None = None,
) -> bytes:
    artifacts = [
        {
            "name": name,
            "size_bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        for name, body in files.items()
    ]
    return json.dumps(
        {
            "schema_version": 1,
            "application": "Pretty Listener",
            "version": "1.2.3",
            "source_revision": "a" * 40,
            "signed": True,
            "signing": {
                "method": "ed25519",
                "public_key_file": fetch_release_bundle.DESKTOP_PUBLIC_KEY_NAME,
                "public_key_sha256": public_key_sha256
                or hashlib.sha256(_TEST_PUBLIC_KEY).hexdigest(),
                "signature_file": fetch_release_bundle.DESKTOP_SIGNATURE_NAME,
                "signature_encoding": "base64",
            },
            "artifacts": artifacts,
        }
    ).encode("utf-8")


def _valid_files(*, public_key_sha256: str | None = None) -> dict[str, bytes]:
    desktop_files = {
        "pretty-listener_1.2.3_amd64.deb": b"signed deb",
        "PrettyListener-1.2.3-x86_64.AppImage": b"signed appimage",
    }
    manifest = _desktop_manifest(
        desktop_files,
        public_key_sha256=public_key_sha256,
    )
    signature = base64.b64encode(_TEST_PRIVATE_KEY.sign(manifest)) + b"\n"
    return {
        "android/app-release.apk": b"signed apk",
        "android/output-metadata.json": json.dumps(
            {"variantName": "release", "elements": [{}]}
        ).encode(),
        "desktop/release-manifest.json": manifest,
        f"desktop/{fetch_release_bundle.DESKTOP_SIGNATURE_NAME}": signature,
        f"desktop/{fetch_release_bundle.DESKTOP_PUBLIC_KEY_NAME}": _TEST_PUBLIC_KEY,
        **{f"desktop/{name}": body for name, body in desktop_files.items()},
    }


def _trusted_public_key(tmp_path: Path) -> Path:
    path = tmp_path / "trusted-linux-ed25519-public.pem"
    path.write_bytes(_TEST_PUBLIC_KEY)
    return path


def _tar_bytes(
    files: dict[str, bytes] | None = None,
    *,
    special: tarfile.TarInfo | None = None,
) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, body in (files or _valid_files()).items():
            member = tarfile.TarInfo(name)
            member.size = len(body)
            archive.addfile(member, io.BytesIO(body))
        if special is not None:
            archive.addfile(special)
    return output.getvalue()


def test_repository_pins_expected_ed25519_public_key() -> None:
    public_key = fetch_release_bundle.PINNED_DESKTOP_PUBLIC_KEY_PATH.read_bytes()

    assert (
        hashlib.sha256(public_key).hexdigest()
        == "033129a8d7b949f6bf321b0c8874d789853ea4875550b7bce9354f08dc5d467f"
    )
    assert isinstance(serialization.load_pem_public_key(public_key), Ed25519PublicKey)


@pytest.mark.parametrize(
    "url",
    (
        "http://releases.example.test/bundle.tar",
        "https://user:secret@releases.example.test/bundle.tar",
        "https://releases.example.test/bundle.tar#secret",
        "https://releases.example.test/bundle.tar\nInjected: value",
        "not-a-url",
    ),
)
def test_validate_https_url_rejects_unsafe_urls(url: str) -> None:
    with pytest.raises(fetch_release_bundle.ReleaseBundleError):
        fetch_release_bundle.validate_https_url(url)


def test_download_streams_exact_digest_and_authorization(tmp_path: Path) -> None:
    body = b"authenticated bundle"
    opener = _Opener(_Response(body, declared_size=len(body)))
    target = tmp_path / "bundle.tar"

    size = fetch_release_bundle.download_bundle(
        url="https://releases.example.test/immutable/bundle.tar",
        expected_sha256=hashlib.sha256(body).hexdigest().upper(),
        destination=target,
        authorization="Bearer protected-token",
        opener=opener,
    )

    assert size == len(body)
    assert target.read_bytes() == body
    assert opener.request.get_header("Authorization") == "Bearer protected-token"
    assert opener.timeout == 120.0


def test_download_rejects_digest_mismatch(tmp_path: Path) -> None:
    opener = _Opener(_Response(b"tampered"))

    with pytest.raises(
        fetch_release_bundle.ReleaseBundleError, match="SHA-256 mismatch"
    ):
        fetch_release_bundle.download_bundle(
            url="https://releases.example.test/immutable/bundle.tar",
            expected_sha256="0" * 64,
            destination=tmp_path / "bundle.tar",
            opener=opener,
        )


def test_redirect_strips_authorization_across_origins() -> None:
    handler = fetch_release_bundle.SecureRedirectHandler()
    request = Request("https://releases.example.test/bundle")
    request.add_header("Authorization", "Bearer protected-token")

    redirected = handler.redirect_request(
        request,
        None,
        302,
        "Found",
        Message(),
        "https://objects.example.test/immutable/bundle",
    )

    assert redirected.get_header("Authorization") is None


def test_redirect_rejects_https_downgrade() -> None:
    handler = fetch_release_bundle.SecureRedirectHandler()
    request = Request("https://releases.example.test/bundle")

    with pytest.raises(fetch_release_bundle.ReleaseBundleError, match="HTTPS"):
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            Message(),
            "http://objects.example.test/bundle",
        )


def test_safe_extracts_and_validates_fixed_layout(tmp_path: Path) -> None:
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes())
    output = tmp_path / "output"

    fetch_release_bundle.safe_extract_bundle(archive, output)
    fetch_release_bundle.validate_bundle_layout(
        output,
        trusted_public_key_path=_trusted_public_key(tmp_path),
    )

    assert (output / "android/app-release.apk").read_bytes() == b"signed apk"
    assert (output / "desktop/pretty-listener_1.2.3_amd64.deb").is_file()


@pytest.mark.parametrize(
    "unsafe_name",
    (
        "../escape",
        "android/../../escape",
        "/absolute",
        "android\\..\\escape",
        "android/file\nwith-control",
        "outside/file",
    ),
)
def test_safe_extraction_rejects_unsafe_paths(
    tmp_path: Path,
    unsafe_name: str,
) -> None:
    special = tarfile.TarInfo(unsafe_name)
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes(special=special))

    with pytest.raises(fetch_release_bundle.ReleaseBundleError, match="unsafe|invalid"):
        fetch_release_bundle.safe_extract_bundle(archive, tmp_path / "output")

    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize(
    "member_type",
    (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE),
)
def test_safe_extraction_rejects_links_and_special_files(
    tmp_path: Path,
    member_type: bytes,
) -> None:
    special = tarfile.TarInfo("desktop/special")
    special.type = member_type
    special.linkname = "android/app-release.apk"
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes(special=special))

    with pytest.raises(fetch_release_bundle.ReleaseBundleError, match="special file"):
        fetch_release_bundle.safe_extract_bundle(archive, tmp_path / "output")


def test_safe_extraction_enforces_member_limit_before_writing(tmp_path: Path) -> None:
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes())
    output = tmp_path / "output"

    with pytest.raises(fetch_release_bundle.ReleaseBundleError, match="member count"):
        fetch_release_bundle.safe_extract_bundle(archive, output, max_members=2)

    assert not any(output.iterdir())


def test_layout_rejects_missing_or_tampered_desktop_artifact(tmp_path: Path) -> None:
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes())
    output = tmp_path / "output"
    fetch_release_bundle.safe_extract_bundle(archive, output)
    (output / "desktop/pretty-listener_1.2.3_amd64.deb").write_bytes(b"tampered")

    with pytest.raises(
        fetch_release_bundle.ReleaseBundleError, match="does not authenticate"
    ):
        fetch_release_bundle.validate_bundle_layout(
            output,
            trusted_public_key_path=_trusted_public_key(tmp_path),
        )


@pytest.mark.parametrize(
    "required_name",
    (
        fetch_release_bundle.DESKTOP_SIGNATURE_NAME,
        fetch_release_bundle.DESKTOP_PUBLIC_KEY_NAME,
    ),
)
def test_layout_requires_desktop_signature_and_public_key(
    tmp_path: Path,
    required_name: str,
) -> None:
    files = _valid_files()
    del files[f"desktop/{required_name}"]
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes(files))
    output = tmp_path / "output"
    fetch_release_bundle.safe_extract_bundle(archive, output)

    with pytest.raises(fetch_release_bundle.ReleaseBundleError, match="required file"):
        fetch_release_bundle.validate_bundle_layout(
            output,
            trusted_public_key_path=_trusted_public_key(tmp_path),
        )


def test_layout_rejects_manifest_with_invalid_signature(tmp_path: Path) -> None:
    files = _valid_files()
    files["desktop/release-manifest.json"] += b" "
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes(files))
    output = tmp_path / "output"
    fetch_release_bundle.safe_extract_bundle(archive, output)

    with pytest.raises(
        fetch_release_bundle.ReleaseBundleError,
        match="manifest signature is invalid",
    ):
        fetch_release_bundle.validate_bundle_layout(
            output,
            trusted_public_key_path=_trusted_public_key(tmp_path),
        )


def test_layout_rejects_unpinned_bundled_public_key(tmp_path: Path) -> None:
    files = _valid_files()
    other_key = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    files[f"desktop/{fetch_release_bundle.DESKTOP_PUBLIC_KEY_NAME}"] = other_key
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes(files))
    output = tmp_path / "output"
    fetch_release_bundle.safe_extract_bundle(archive, output)

    with pytest.raises(fetch_release_bundle.ReleaseBundleError, match="pinned"):
        fetch_release_bundle.validate_bundle_layout(
            output,
            trusted_public_key_path=_trusted_public_key(tmp_path),
        )


def test_layout_rejects_signed_public_key_sha_mismatch(tmp_path: Path) -> None:
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_tar_bytes(_valid_files(public_key_sha256="0" * 64)))
    output = tmp_path / "output"
    fetch_release_bundle.safe_extract_bundle(archive, output)

    with pytest.raises(
        fetch_release_bundle.ReleaseBundleError, match="signing metadata"
    ):
        fetch_release_bundle.validate_bundle_layout(
            output,
            trusted_public_key_path=_trusted_public_key(tmp_path),
        )


def test_fetch_is_atomic_and_refuses_existing_output(tmp_path: Path) -> None:
    body = _tar_bytes()
    output = tmp_path / "bundle"
    opener = _Opener(_Response(body))

    fetch_release_bundle.fetch_release_bundle(
        url="https://releases.example.test/immutable/bundle.tar.gz",
        expected_sha256=hashlib.sha256(body).hexdigest(),
        output=output,
        opener=opener,
        trusted_public_key_path=_trusted_public_key(tmp_path),
    )

    assert (output / "android/app-release.apk").is_file()
    with pytest.raises(
        fetch_release_bundle.ReleaseBundleError, match="must not already exist"
    ):
        fetch_release_bundle.fetch_release_bundle(
            url="https://releases.example.test/immutable/bundle.tar.gz",
            expected_sha256=hashlib.sha256(body).hexdigest(),
            output=output,
            opener=_Opener(_Response(body)),
            trusted_public_key_path=_trusted_public_key(tmp_path),
        )
