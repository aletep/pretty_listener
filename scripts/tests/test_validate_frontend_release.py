from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validate_frontend_release import (
    FrontendReleasePolicyError,
    rewrite_inert_openid_default,
    validate_release_directory,
    validate_release_inputs,
)

REVISION = "a" * 40
SITE_URL = "https://prettylistener.ru"
API_BASE_URL = "https://api.prettylistener.ru"
OIDC_ISSUER = "https://id.prettylistener.ru/realms/pretty-listener"


def _release_tree(root: Path) -> Path:
    (root / "app").mkdir(parents=True)
    (root / "index.html").write_text(
        f'<link rel="canonical" href="{SITE_URL}/en/">', encoding="utf-8"
    )
    (root / "sitemap.xml").write_text(
        "<urlset>"
        + "".join(
            f"<url><loc>{SITE_URL}/{locale}/{path}</loc></url>"
            for locale in ("en", "ru", "de", "fr", "it", "es", "pt")
            for path in ("downloads/", "downloads/versions/", "downloads/0.1.0/")
        )
        + "</urlset>",
        encoding="utf-8",
    )
    (root / "app" / "index.html").write_text('<base href="/app/">', encoding="utf-8")
    (root / "app" / "main.dart.js").write_text(
        # The final URL is a known inert openid_client constructor default.
        (
            f'"{API_BASE_URL}"\n"{OIDC_ISSUER}"\n"{REVISION}"\n'
            '"pretty-listener-web"\nhttp://localhost:8081'
        ),
        encoding="utf-8",
    )
    artifact_specs = (
        ("android-apk", "android", "apk", "PrettyListener-0.1.0-android-universal.apk"),
        ("linux-deb", "linux", "deb", "pretty-listener_0.1.0_amd64.deb"),
        (
            "linux-appimage",
            "linux",
            "appimage",
            "PrettyListener-0.1.0-x86_64.AppImage",
        ),
    )
    artifact_names = tuple(spec[3] for spec in artifact_specs)
    (root / "downloads" / "0.1.0").mkdir(parents=True)
    for name in artifact_names:
        (root / "downloads" / name).write_bytes(b"x")
        (root / "downloads" / "0.1.0" / name).write_bytes(b"x")
    artifact_digest = hashlib.sha256(b"x").hexdigest()
    artifacts = [
        {
            "id": artifact_id,
            "platform": platform,
            "format": artifact_format,
            "name": name,
            "size_bytes": 1,
            "sha256": artifact_digest,
            **({"signer_sha256": "b" * 64} if artifact_id == "android-apk" else {}),
        }
        for artifact_id, platform, artifact_format, name in artifact_specs
    ]
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    public_key_sha256 = hashlib.sha256(public_key).hexdigest()
    desktop_manifest = {
        "schema_version": 1,
        "application": "Pretty Listener",
        "version": "0.1.0",
        "source_revision": REVISION,
        "signed": True,
        "cloud_config": {
            "schema_version": 1,
            "api_base_url": API_BASE_URL,
            "oidc_issuer": OIDC_ISSUER,
            "oidc_client_id": "pretty-listener-desktop",
        },
        "signing": {
            "method": "ed25519",
            "public_key_sha256": public_key_sha256,
        },
        "artifacts": [
            {
                "name": artifact["name"],
                "size_bytes": artifact["size_bytes"],
                "sha256": artifact["sha256"],
            }
            for artifact in artifacts
            if artifact["id"] != "android-apk"
        ],
    }
    desktop_manifest_bytes = (
        json.dumps(desktop_manifest, sort_keys=True).encode("utf-8") + b"\n"
    )
    desktop_signature = (
        base64.b64encode(private_key.sign(desktop_manifest_bytes)) + b"\n"
    )
    metadata = {
        "SHA256SUMS": "".join(
            f"{artifact['sha256']}  {artifact['name']}\n" for artifact in artifacts
        ).encode("utf-8"),
        "desktop-release-manifest.json": desktop_manifest_bytes,
        "desktop-release-manifest.json.sig": desktop_signature,
        "desktop-release-public-key.pem": public_key,
    }
    release_manifest = json.dumps(
        {
            "schema_version": 1,
            "application": "Pretty Listener",
            "version": "0.1.0",
            "source_revision": REVISION,
            "created_at": "2026-08-16T00:00:00Z",
            "signed": True,
            "provenance": {
                "android_signer_sha256": "b" * 64,
                "android_api_base_url": API_BASE_URL,
                "android_oidc_issuer": OIDC_ISSUER,
                "android_oidc_mobile_client_id": "pretty-listener-mobile",
                "android_build_source_revision": REVISION,
                "desktop_manifest_sha256": hashlib.sha256(
                    desktop_manifest_bytes
                ).hexdigest(),
                "desktop_manifest_signature_sha256": hashlib.sha256(
                    desktop_signature
                ).hexdigest(),
                "desktop_public_key_sha256": public_key_sha256,
            },
            "artifacts": artifacts,
        }
    )
    (root / "downloads" / "release-manifest.json").write_text(
        release_manifest, encoding="utf-8"
    )
    (root / "downloads" / "0.1.0" / "release-manifest.json").write_text(
        release_manifest, encoding="utf-8"
    )
    for name, payload in metadata.items():
        (root / "downloads" / name).write_bytes(payload)
        (root / "downloads" / "0.1.0" / name).write_bytes(payload)
    links = "".join(
        f'<a href="/downloads/0.1.0/{name}" download>{name}</a>'
        for name in artifact_names
    )
    for locale in ("en", "ru", "de", "fr", "it", "es", "pt"):
        landing_controls = "".join(
            (
                f'<a data-release-cta="hero" href="/{locale}/downloads/">hero</a>',
                f'<a data-release-cta="free-band" href="/{locale}/downloads/">free</a>',
                f'<a data-release-cta="final" href="/{locale}/downloads/">final</a>',
                f'<a data-platform="web" href="/app/login?locale={locale}&source=platform-web">web</a>',
                f'<a data-platform="android" href="/downloads/0.1.0/{artifact_names[0]}" download>android</a>',
                f'<a data-platform="ios" href="/{locale}/downloads/#coming-soon">ios</a>',
                f'<a data-platform="linux" href="/{locale}/downloads/#linux">linux</a>',
            )
        )
        for relative in (
            Path(locale) / "index.html",
            Path(locale) / "downloads" / "index.html",
            Path(locale) / "downloads" / "0.1.0" / "index.html",
            Path(locale) / "downloads" / "versions" / "index.html",
        ):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            archive_link = (
                f'<a href="/{locale}/downloads/0.1.0/">0.1.0</a>'
                if relative == Path(locale) / "downloads" / "versions" / "index.html"
                else ""
            )
            controls = (
                landing_controls if relative == Path(locale) / "index.html" else ""
            )
            target.write_text(links + archive_link + controls, encoding="utf-8")
    return root


def test_accepts_https_release_inputs_and_complete_output(tmp_path: Path) -> None:
    inputs = validate_release_inputs(
        site_url=f"{SITE_URL}/",
        api_base_url=f"{API_BASE_URL}/",
        oidc_issuer=f"{OIDC_ISSUER}/",
        source_revision=REVISION.upper(),
    )

    root = _release_tree(tmp_path)
    rewrite_count = rewrite_inert_openid_default(
        root / "app" / "main.dart.js",
        replacement_url=SITE_URL,
    )
    result = validate_release_directory(
        root,
        site_url=SITE_URL,
        api_base_url=API_BASE_URL,
        oidc_issuer=OIDC_ISSUER,
        source_revision=REVISION,
    )

    assert inputs.site_url == SITE_URL
    assert inputs.api_base_url == API_BASE_URL
    assert inputs.oidc_issuer == OIDC_ISSUER
    assert inputs.source_revision == REVISION
    assert rewrite_count == 1
    app_main = (root / "app" / "main.dart.js").read_text(encoding="utf-8")
    assert "localhost" not in app_main
    assert f"{SITE_URL}/app/" in app_main
    assert result.file_count >= 39
    assert result.text_file_count >= 33


@pytest.mark.parametrize(
    "replacement",
    (
        'data-url="/downloads/0.1.0/PrettyListener-0.1.0-android-universal.apk"',
        'href="/downloads/0.1.0/PrettyListener-0.1.0-android-universal.apk"',
    ),
)
def test_rejects_non_downloadable_artifact_reference(
    tmp_path: Path, replacement: str
) -> None:
    root = _release_tree(tmp_path)
    rewrite_inert_openid_default(
        root / "app" / "main.dart.js", replacement_url=SITE_URL
    )
    page = root / "en" / "index.html"
    source = page.read_text(encoding="utf-8")
    source = source.replace(
        'href="/downloads/0.1.0/PrettyListener-0.1.0-android-universal.apk" download',
        replacement,
    )
    page.write_text(source, encoding="utf-8")

    with pytest.raises(FrontendReleasePolicyError, match="downloadable link"):
        validate_release_directory(
            root,
            site_url=SITE_URL,
            api_base_url=API_BASE_URL,
            oidc_issuer=OIDC_ISSUER,
            source_revision=REVISION,
        )


def test_rejects_tampered_immutable_download(tmp_path: Path) -> None:
    root = _release_tree(tmp_path)
    rewrite_inert_openid_default(
        root / "app" / "main.dart.js", replacement_url=SITE_URL
    )
    (
        root / "downloads" / "0.1.0" / "PrettyListener-0.1.0-android-universal.apk"
    ).write_bytes(b"tampered")

    with pytest.raises(FrontendReleasePolicyError, match="SHA-256 differs"):
        validate_release_directory(
            root,
            site_url=SITE_URL,
            api_base_url=API_BASE_URL,
            oidc_issuer=OIDC_ISSUER,
            source_revision=REVISION,
        )


@pytest.mark.parametrize(
    ("old", "new", "message"),
    (
        (
            'data-release-cta="hero" href="/en/downloads/"',
            'data-release-cta="hero" href="/app/login"',
            "invalid hero release CTA",
        ),
        (
            'data-platform="web" href="/app/login?locale=en&source=platform-web"',
            'data-platform="web" href="/app/"',
            "invalid web platform link",
        ),
    ),
)
def test_rejects_broken_primary_landing_routes(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    root = _release_tree(tmp_path)
    rewrite_inert_openid_default(
        root / "app" / "main.dart.js", replacement_url=SITE_URL
    )
    page = root / "en" / "index.html"
    page.write_text(
        page.read_text(encoding="utf-8").replace(old, new), encoding="utf-8"
    )

    with pytest.raises(FrontendReleasePolicyError, match=message):
        validate_release_directory(
            root,
            site_url=SITE_URL,
            api_base_url=API_BASE_URL,
            oidc_issuer=OIDC_ISSUER,
            source_revision=REVISION,
        )


def test_strict_scan_rejects_unmodified_upstream_localhost_default(
    tmp_path: Path,
) -> None:
    with pytest.raises(FrontendReleasePolicyError, match="localhost"):
        validate_release_directory(
            _release_tree(tmp_path),
            site_url=SITE_URL,
            api_base_url=API_BASE_URL,
            oidc_issuer=OIDC_ISSUER,
            source_revision=REVISION,
        )


def test_rewriter_fails_closed_for_multiple_upstream_defaults(tmp_path: Path) -> None:
    main_js = _release_tree(tmp_path) / "app" / "main.dart.js"
    with main_js.open("a", encoding="utf-8") as output:
        output.write("\nhttp://localhost:8081")

    with pytest.raises(FrontendReleasePolicyError, match="multiple"):
        rewrite_inert_openid_default(main_js, replacement_url=SITE_URL)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("site_url", "http://prettylistener.example.org"),
        ("site_url", "https://prettylistener.example.org/site"),
        ("site_url", "https://localhost"),
        ("site_url", "https://prettylistener.invalid"),
        ("site_url", "https://prettylistener.example.com"),
        ("api_base_url", "https://api.release-preflight.test"),
        ("api_base_url", "https://api.prettylistener.ru/unsafe path"),
        ("api_base_url", "https://user:password@api.example.org"),
        ("oidc_issuer", "https://id.example.org/realm?client_secret=no"),
        ("oidc_issuer", "https://identity.release-smoke.invalid/realm"),
    ),
)
def test_rejects_nonproduction_or_unsafe_urls(field: str, value: str) -> None:
    values = {
        "site_url": SITE_URL,
        "api_base_url": API_BASE_URL,
        "oidc_issuer": OIDC_ISSUER,
        "source_revision": REVISION,
    }
    values[field] = value

    with pytest.raises(FrontendReleasePolicyError):
        validate_release_inputs(**values)


def test_rejects_short_or_nonhex_source_revision() -> None:
    with pytest.raises(FrontendReleasePolicyError, match="full 40- or 64"):
        validate_release_inputs(
            site_url=SITE_URL,
            api_base_url=API_BASE_URL,
            oidc_issuer=OIDC_ISSUER,
            source_revision="main",
        )


@pytest.mark.parametrize(
    "sentinel",
    (
        "http://localhost:8000",
        "https://api.example.invalid/v1",
        "https://api.release-preflight.test",
        "https://identity.release-smoke.invalid/realms/app",
    ),
)
def test_rejects_sentinels_anywhere_in_generated_text(
    tmp_path: Path, sentinel: str
) -> None:
    root = _release_tree(tmp_path)
    (root / "version.json").write_text(sentinel, encoding="utf-8")

    with pytest.raises(FrontendReleasePolicyError):
        validate_release_directory(
            root,
            site_url=SITE_URL,
            api_base_url=API_BASE_URL,
            oidc_issuer=OIDC_ISSUER,
            source_revision=REVISION,
        )


def test_rejects_wrong_flutter_base_or_missing_embedded_config(tmp_path: Path) -> None:
    root = _release_tree(tmp_path)
    (root / "app" / "index.html").write_text('<base href="/">', encoding="utf-8")
    (root / "app" / "main.dart.js").write_text(REVISION, encoding="utf-8")

    with pytest.raises(FrontendReleasePolicyError) as caught:
        validate_release_directory(
            root,
            site_url=SITE_URL,
            api_base_url=API_BASE_URL,
            oidc_issuer=OIDC_ISSUER,
            source_revision=REVISION,
        )

    assert "base href" in str(caught.value)
    assert "API base URL" in str(caught.value)
    assert "OIDC issuer" in str(caught.value)
