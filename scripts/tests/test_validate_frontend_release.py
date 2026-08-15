from __future__ import annotations

from pathlib import Path

import pytest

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
        f"<urlset><url><loc>{SITE_URL}/en/</loc></url></urlset>",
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
    assert result.file_count == 4
    assert result.text_file_count == 4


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
