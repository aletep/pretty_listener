from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
import stat
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

_REVISION = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_URL = re.compile(r"(?:https?|wss?)://[^\s\"'<>\\]+", flags=re.IGNORECASE)
_TEXT_SUFFIXES = frozenset(
    {
        ".css",
        ".frag",
        ".html",
        ".js",
        ".json",
        ".map",
        ".mjs",
        ".svg",
        ".symbols",
        ".txt",
        ".webmanifest",
        ".xml",
    }
)
_FORBIDDEN_MARKERS = (
    "release-preflight.test",
    "release-smoke.invalid",
)
_RESERVED_EXAMPLE_DOMAINS = ("example.com", "example.net", "example.org")
# openid_client 0.4.10+1 retains this constructor default in tree-shaken web
# output even though Pretty Listener sets every redirect URI explicitly. The
# production builder rewrites this exact inert value to SITE_URL/app/ before
# applying the strict output scan; any additional occurrence fails closed.
_INERT_UPSTREAM_URL = "http://localhost:8081"
_LANDING_LOCALES = ("en", "ru", "de", "fr", "it", "es", "pt")


class _DownloadLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, bool]] = []
        self.anchors: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attributes = dict(attrs)
        self.anchors.append(attributes)
        href = attributes.get("href")
        if href is not None:
            self.links.append((href, "download" in attributes))


@dataclass(frozen=True)
class FrontendReleaseInputs:
    site_url: str
    api_base_url: str
    oidc_issuer: str
    source_revision: str


@dataclass(frozen=True)
class FrontendReleaseValidation:
    file_count: int
    text_file_count: int


@dataclass(frozen=True)
class _PublishedArtifact:
    id: str
    name: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class _PublishedDownloadRelease:
    version: str
    source_revision: str
    android_signer_sha256: str
    android_api_base_url: str
    android_oidc_issuer: str
    android_oidc_mobile_client_id: str
    android_build_source_revision: str
    desktop_manifest_sha256: str
    desktop_manifest_signature_sha256: str
    desktop_public_key_sha256: str
    artifacts: tuple[_PublishedArtifact, ...]

    @property
    def names(self) -> list[str]:
        return [artifact.name for artifact in self.artifacts]


class FrontendReleasePolicyError(ValueError):
    def __init__(self, issues: Sequence[str]) -> None:
        self.issues = tuple(issues)
        super().__init__("Production frontend policy failed:\n- " + "\n- ".join(issues))


def _is_reserved_hostname(hostname: str) -> bool:
    normalized = hostname.rstrip(".").lower()
    return (
        normalized in {"localhost", "invalid", "test", "example"}
        or normalized.endswith((".localhost", ".invalid", ".test", ".example"))
        or any(
            normalized == domain or normalized.endswith(f".{domain}")
            for domain in _RESERVED_EXAMPLE_DOMAINS
        )
    )


def _is_local_hostname(hostname: str) -> bool:
    normalized = hostname.rstrip(".").lower()
    return normalized == "localhost" or normalized.endswith(".localhost")


def _validate_https_url(value: str, label: str, *, origin_only: bool) -> SplitResult:
    issues: list[str] = []
    if not value or value != value.strip():
        issues.append(f"{label} must be a non-empty URL without surrounding whitespace")
        raise FrontendReleasePolicyError(issues)
    if any(character.isspace() for character in value) or any(
        character in value for character in ("\\", '"', "'")
    ):
        issues.append(f"{label} contains an unsafe URL character")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        parsed = SplitResult("", "", "", "", "")
        port = None
        issues.append(f"{label} is not a valid URL")
    if parsed.scheme.lower() != "https":
        issues.append(f"{label} must use HTTPS")
    if not parsed.hostname:
        issues.append(f"{label} must include a hostname")
    elif _is_reserved_hostname(parsed.hostname):
        issues.append(f"{label} must not use a reserved or local hostname")
    if parsed.username is not None or parsed.password is not None:
        issues.append(f"{label} must not contain credentials")
    if parsed.query or parsed.fragment:
        issues.append(f"{label} must not contain a query or fragment")
    if origin_only and parsed.path not in ("", "/"):
        issues.append(f"{label} must be an origin without a path")
    if port is not None and not (1 <= port <= 65535):
        issues.append(f"{label} contains an invalid port")
    lowered = value.lower()
    if any(marker in lowered for marker in _FORBIDDEN_MARKERS):
        issues.append(f"{label} contains a release-test sentinel")
    if issues:
        raise FrontendReleasePolicyError(issues)
    return parsed


def validate_release_inputs(
    *,
    site_url: str,
    api_base_url: str,
    oidc_issuer: str,
    source_revision: str,
) -> FrontendReleaseInputs:
    issues: list[str] = []
    for value, label, origin_only in (
        (site_url, "SITE_URL", True),
        (api_base_url, "PRETTY_LISTENER_RELEASE_API_BASE_URL", False),
        (oidc_issuer, "PRETTY_LISTENER_RELEASE_OIDC_ISSUER", False),
    ):
        try:
            _validate_https_url(value, label, origin_only=origin_only)
        except FrontendReleasePolicyError as error:
            issues.extend(error.issues)
    if _REVISION.fullmatch(source_revision) is None:
        issues.append(
            "source revision must be a full 40- or 64-character hexadecimal value"
        )
    if issues:
        raise FrontendReleasePolicyError(issues)
    return FrontendReleaseInputs(
        site_url=site_url.rstrip("/"),
        api_base_url=api_base_url.rstrip("/"),
        oidc_issuer=oidc_issuer.rstrip("/"),
        source_revision=source_revision.lower(),
    )


def _forbidden_urls(source: str, relative_path: Path) -> list[str]:
    issues: list[str] = []
    for match in _URL.finditer(source):
        candidate = match.group(0).rstrip(".,);]")
        try:
            hostname = urlsplit(candidate).hostname
        except ValueError:
            hostname = None
        if (
            hostname
            and _is_reserved_hostname(hostname)
            and not _is_local_hostname(hostname)
        ):
            issues.append(
                f"{relative_path.as_posix()} contains a local or reserved release URL"
            )
    return issues


def rewrite_inert_openid_default(main_js: Path, *, replacement_url: str) -> int:
    replacement = (
        _validate_https_url(
            replacement_url,
            "openid_client default replacement",
            origin_only=True,
        )
        .geturl()
        .rstrip("/")
        + "/app/"
    )
    if main_js.is_symlink() or not main_js.is_file():
        raise FrontendReleasePolicyError(
            ["Flutter main.dart.js is missing or unsafe before normalization"]
        )
    try:
        source = main_js.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise FrontendReleasePolicyError(
            ["Flutter main.dart.js is not valid UTF-8 before normalization"]
        ) from error
    occurrence_count = source.count(_INERT_UPSTREAM_URL)
    if occurrence_count > 1:
        raise FrontendReleasePolicyError(
            ["Flutter main.dart.js contains multiple upstream localhost defaults"]
        )
    if occurrence_count == 1:
        main_js.write_text(
            source.replace(_INERT_UPSTREAM_URL, replacement),
            encoding="utf-8",
        )
    return occurrence_count


def validate_release_directory(
    directory: Path,
    *,
    site_url: str,
    api_base_url: str,
    oidc_issuer: str,
    source_revision: str,
) -> FrontendReleaseValidation:
    inputs = validate_release_inputs(
        site_url=site_url,
        api_base_url=api_base_url,
        oidc_issuer=oidc_issuer,
        source_revision=source_revision,
    )
    required = {
        "index.html": directory / "index.html",
        "sitemap.xml": directory / "sitemap.xml",
        "app/index.html": directory / "app" / "index.html",
        "app/main.dart.js": directory / "app" / "main.dart.js",
    }
    issues: list[str] = []
    if not directory.is_dir():
        raise FrontendReleasePolicyError(["frontend release directory does not exist"])
    for label, path in required.items():
        if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
            issues.append(f"required release file is missing or unsafe: {label}")
    if issues:
        raise FrontendReleasePolicyError(issues)

    root_index = required["index.html"].read_text(encoding="utf-8")
    sitemap = required["sitemap.xml"].read_text(encoding="utf-8")
    app_index = required["app/index.html"].read_text(encoding="utf-8")
    app_main = required["app/main.dart.js"].read_text(encoding="utf-8")
    if inputs.site_url not in root_index:
        issues.append("index.html does not contain the configured production SITE_URL")
    if inputs.site_url not in sitemap:
        issues.append("sitemap.xml does not contain the configured production SITE_URL")
    if '<base href="/app/">' not in app_index:
        issues.append("Flutter web base href is not /app/")
    for value, label in (
        (inputs.api_base_url, "API base URL"),
        (inputs.oidc_issuer, "OIDC issuer"),
        (inputs.source_revision, "source revision"),
    ):
        if f'"{value}"' not in app_main and f"'{value}'" not in app_main:
            issues.append(f"Flutter web output does not contain the configured {label}")
    if (
        '"pretty-listener-web"' not in app_main
        and "'pretty-listener-web'" not in app_main
    ):
        issues.append(
            "Flutter web output does not contain the production web OIDC client ID"
        )
    _validate_download_surface(
        directory,
        sitemap,
        issues,
        source_revision=inputs.source_revision,
        api_base_url=inputs.api_base_url,
        oidc_issuer=inputs.oidc_issuer,
    )

    file_count = 0
    text_file_count = 0
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            issues.append(
                f"release output contains a symbolic link: {path.relative_to(directory)}"
            )
            continue
        if not path.is_file():
            continue
        file_count += 1
        if path.suffix.lower() not in _TEXT_SUFFIXES:
            continue
        text_file_count += 1
        relative = path.relative_to(directory)
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            issues.append(f"text release file is not valid UTF-8: {relative}")
            continue
        lowered = source.lower()
        if "localhost" in lowered:
            issues.append(
                f"{relative.as_posix()} contains a localhost release sentinel"
            )
        for marker in _FORBIDDEN_MARKERS:
            if marker in lowered:
                issues.append(f"{relative.as_posix()} contains a release-test sentinel")
        issues.extend(_forbidden_urls(source, relative))
    if issues:
        raise FrontendReleasePolicyError(issues)
    return FrontendReleaseValidation(
        file_count=file_count,
        text_file_count=text_file_count,
    )


def _validate_download_surface(
    directory: Path,
    sitemap: str,
    issues: list[str],
    *,
    source_revision: str,
    api_base_url: str,
    oidc_issuer: str,
) -> None:
    downloads_root = directory / "downloads"
    _validate_public_directory(downloads_root, "downloads", issues)
    manifest_path = directory / "downloads" / "release-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        issues.append(
            "signed download release manifest is missing from production output"
        )
        return
    current = _read_download_manifest(manifest_path, "current", issues)
    if current is None:
        return
    current_version = current.version
    current_names = current.names
    if current.source_revision != source_revision:
        issues.append(
            "current signed downloads do not match the frontend source revision"
        )
    if current.android_build_source_revision != source_revision:
        issues.append(
            "current Android build does not match the frontend source revision"
        )
    if current.android_api_base_url != api_base_url:
        issues.append("current Android build does not use the production API URL")
    if current.android_oidc_issuer != oidc_issuer:
        issues.append("current Android build does not use the production OIDC issuer")
    if current.android_oidc_mobile_client_id != "pretty-listener-mobile":
        issues.append("current Android build does not use the mobile OIDC client")
    _validate_download_payload(
        downloads_root,
        current,
        "current",
        issues,
        expected_api_base_url=api_base_url,
        expected_oidc_issuer=oidc_issuer,
    )

    published: dict[str, _PublishedDownloadRelease] = {}
    for entry in sorted(downloads_root.iterdir(), key=lambda item: item.name):
        if re.fullmatch(r"\d+\.\d+\.\d+", entry.name) is None:
            continue
        if entry.is_symlink() or not entry.is_dir():
            issues.append(f"published download version is unsafe: {entry.name}")
            continue
        _validate_public_directory(entry, f"downloads/{entry.name}", issues)
        versioned = _read_download_manifest(
            entry / "release-manifest.json", f"version {entry.name}", issues
        )
        if versioned is None:
            continue
        if versioned.version != entry.name:
            issues.append(
                f"published download directory {entry.name} contains release {versioned.version}"
            )
            continue
        published[versioned.version] = versioned
        _validate_download_payload(
            entry,
            versioned,
            f"version {versioned.version}",
            issues,
            expected_api_base_url=api_base_url
            if versioned.version == current_version
            else None,
            expected_oidc_issuer=oidc_issuer
            if versioned.version == current_version
            else None,
        )
    if published.get(current_version) != current:
        issues.append(
            f"current download release {current_version} is missing or differs at its immutable path"
        )
    else:
        versioned_manifest = downloads_root / current_version / "release-manifest.json"
        if manifest_path.read_bytes() != versioned_manifest.read_bytes():
            issues.append(
                "current compatibility and immutable release manifests differ"
            )
    for release in published.values():
        if release.android_signer_sha256 != current.android_signer_sha256:
            issues.append(
                f"release {release.version} uses an unexpected Android signer"
            )
        if release.desktop_public_key_sha256 != current.desktop_public_key_sha256:
            issues.append(
                f"release {release.version} uses an unexpected desktop signing key"
            )

    for locale in _LANDING_LOCALES:
        landing_path = directory / locale / "index.html"
        latest_path = directory / locale / "downloads" / "index.html"
        archive_path = directory / locale / "downloads" / "versions" / "index.html"
        for label, page_path in (
            ("latest", latest_path),
            ("archive", archive_path),
        ):
            if page_path.is_symlink() or not page_path.is_file():
                issues.append(f"localized {label} download page is missing: {locale}")
        for page_path in (landing_path, latest_path):
            if not page_path.is_file():
                continue
            source, document = _download_document(page_path)
            for name in current_names:
                href = f"/downloads/{current_version}/{name}"
                if (href, True) not in document.links:
                    issues.append(
                        f"{page_path.relative_to(directory)} does not expose a downloadable link for signed artifact {name}"
                    )
            if "download-unavailable" in source:
                issues.append(
                    f"{page_path.relative_to(directory)} hides an available signed release"
                )
        if landing_path.is_file():
            _, landing = _download_document(landing_path)
            expected_download_center = f"/{locale}/downloads/"
            for cta in ("hero", "free-band", "final"):
                matches = [
                    anchor
                    for anchor in landing.anchors
                    if anchor.get("data-release-cta") == cta
                ]
                if (
                    len(matches) != 1
                    or matches[0].get("href") != expected_download_center
                ):
                    issues.append(
                        f"{landing_path.relative_to(directory)} has an invalid {cta} release CTA"
                    )
            android_name = next(
                (name for name in current_names if name.endswith(".apk")), None
            )
            expected_platforms = {
                "web": (f"/app/login?locale={locale}&source=platform-web", False),
                "android": (
                    f"/downloads/{current_version}/{android_name}",
                    True,
                ),
                "ios": (f"/{locale}/downloads/#coming-soon", False),
                "linux": (f"/{locale}/downloads/#linux", False),
            }
            for platform, (href, downloadable) in expected_platforms.items():
                matches = [
                    anchor
                    for anchor in landing.anchors
                    if anchor.get("data-platform") == platform
                ]
                if (
                    len(matches) != 1
                    or matches[0].get("href") != href
                    or ("download" in matches[0]) is not downloadable
                ):
                    issues.append(
                        f"{landing_path.relative_to(directory)} has an invalid {platform} platform link"
                    )
        archive_links: list[tuple[str, bool]] = []
        if archive_path.is_file():
            _, archive_document = _download_document(archive_path)
            archive_links = archive_document.links
        for version, release in published.items():
            detail_path = directory / locale / "downloads" / version / "index.html"
            if detail_path.is_symlink() or not detail_path.is_file():
                issues.append(
                    f"localized version download page is missing: {locale}/{version}"
                )
                continue
            source, document = _download_document(detail_path)
            for name in release.names:
                href = f"/downloads/{version}/{name}"
                if (href, True) not in document.links:
                    issues.append(
                        f"{detail_path.relative_to(directory)} does not expose a downloadable link for signed artifact {name}"
                    )
            if "download-unavailable" in source:
                issues.append(
                    f"{detail_path.relative_to(directory)} hides an available signed release"
                )
            detail_href = f"/{locale}/downloads/{version}/"
            if (detail_href, False) not in archive_links:
                issues.append(
                    f"{archive_path.relative_to(directory)} does not link release {version}"
                )
        expected_urls = [
            f"/{locale}/downloads/",
            f"/{locale}/downloads/versions/",
            *(f"/{locale}/downloads/{version}/" for version in published),
        ]
        for expected_url in expected_urls:
            if expected_url not in sitemap:
                issues.append(
                    f"sitemap is missing localized download URL: {expected_url}"
                )


def _read_download_manifest(
    path: Path, label: str, issues: list[str]
) -> _PublishedDownloadRelease | None:
    if path.is_symlink() or not path.is_file():
        issues.append(f"signed download manifest is missing for {label}")
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        issues.append(f"signed download manifest is not valid JSON for {label}")
        return None
    version = manifest.get("version") if isinstance(manifest, dict) else None
    artifacts = manifest.get("artifacts") if isinstance(manifest, dict) else None
    source_revision = (
        manifest.get("source_revision") if isinstance(manifest, dict) else None
    )
    provenance = manifest.get("provenance") if isinstance(manifest, dict) else None
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != 1
        or manifest.get("application") != "Pretty Listener"
        or manifest.get("signed") is not True
        or not isinstance(version, str)
        or re.fullmatch(r"\d+\.\d+\.\d+", version) is None
        or not isinstance(source_revision, str)
        or _REVISION.fullmatch(source_revision) is None
        or not isinstance(provenance, dict)
    ):
        issues.append(f"signed download release identity is invalid for {label}")
        return None
    if not isinstance(artifacts, list) or len(artifacts) != 3:
        issues.append(
            f"signed download release must expose exactly three artifacts for {label}"
        )
        return None
    expected_names = {
        "android-apk": f"PrettyListener-{version}-android-universal.apk",
        "linux-deb": f"pretty-listener_{version}_amd64.deb",
        "linux-appimage": f"PrettyListener-{version}-x86_64.AppImage",
    }
    records: list[_PublishedArtifact] = []
    for artifact, expected_id in zip(artifacts, expected_names, strict=True):
        if not isinstance(artifact, dict) or artifact.get("id") != expected_id:
            issues.append(f"signed download artifact metadata is invalid for {label}")
            continue
        name = artifact.get("name")
        size_bytes = artifact.get("size_bytes")
        digest = artifact.get("sha256")
        if (
            not isinstance(name, str)
            or name != expected_names[expected_id]
            or Path(name).name != name
            or not isinstance(size_bytes, int)
            or isinstance(size_bytes, bool)
            or size_bytes <= 0
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        ):
            issues.append(f"signed download artifact name is unsafe for {label}")
            continue
        records.append(
            _PublishedArtifact(
                id=expected_id,
                name=name,
                size_bytes=size_bytes,
                sha256=digest,
            )
        )
    digest_fields = {
        "android_signer_sha256": provenance.get("android_signer_sha256"),
        "desktop_manifest_sha256": provenance.get("desktop_manifest_sha256"),
        "desktop_manifest_signature_sha256": provenance.get(
            "desktop_manifest_signature_sha256"
        ),
        "desktop_public_key_sha256": provenance.get("desktop_public_key_sha256"),
    }
    android_fields = {
        "android_api_base_url": provenance.get("android_api_base_url"),
        "android_oidc_issuer": provenance.get("android_oidc_issuer"),
        "android_oidc_mobile_client_id": provenance.get(
            "android_oidc_mobile_client_id"
        ),
        "android_build_source_revision": provenance.get(
            "android_build_source_revision"
        ),
    }
    if (
        len(records) != 3
        or any(
            not isinstance(value, str) or not value for value in android_fields.values()
        )
        or any(
            not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for value in digest_fields.values()
        )
    ):
        issues.append(f"signed download provenance is invalid for {label}")
        return None
    return _PublishedDownloadRelease(
        version=version,
        source_revision=source_revision,
        android_signer_sha256=str(digest_fields["android_signer_sha256"]),
        android_api_base_url=str(android_fields["android_api_base_url"]),
        android_oidc_issuer=str(android_fields["android_oidc_issuer"]),
        android_oidc_mobile_client_id=str(
            android_fields["android_oidc_mobile_client_id"]
        ),
        android_build_source_revision=str(
            android_fields["android_build_source_revision"]
        ),
        desktop_manifest_sha256=str(digest_fields["desktop_manifest_sha256"]),
        desktop_manifest_signature_sha256=str(
            digest_fields["desktop_manifest_signature_sha256"]
        ),
        desktop_public_key_sha256=str(digest_fields["desktop_public_key_sha256"]),
        artifacts=tuple(records),
    )


def _validate_download_payload(
    root: Path,
    release: _PublishedDownloadRelease,
    label: str,
    issues: list[str],
    *,
    expected_api_base_url: str | None = None,
    expected_oidc_issuer: str | None = None,
) -> None:
    for artifact in release.artifacts:
        _validate_published_file(
            root / artifact.name,
            artifact.size_bytes,
            artifact.sha256,
            f"{label} artifact {artifact.name}",
            issues,
        )
    expected_checksums = "".join(
        f"{artifact.sha256}  {artifact.name}\n" for artifact in release.artifacts
    )
    checksums_path = root / "SHA256SUMS"
    if (
        checksums_path.is_symlink()
        or not checksums_path.is_file()
        or checksums_path.read_text(encoding="utf-8") != expected_checksums
    ):
        issues.append(f"published SHA256SUMS is missing or non-canonical for {label}")

    metadata = {
        "desktop-release-manifest.json": release.desktop_manifest_sha256,
        "desktop-release-manifest.json.sig": release.desktop_manifest_signature_sha256,
        "desktop-release-public-key.pem": release.desktop_public_key_sha256,
    }
    for name, digest in metadata.items():
        path = root / name
        size = path.stat().st_size if path.is_file() and not path.is_symlink() else -1
        _validate_published_file(path, size, digest, f"{label} metadata {name}", issues)
    _validate_desktop_signature(
        root,
        release,
        label,
        issues,
        expected_api_base_url=expected_api_base_url,
        expected_oidc_issuer=expected_oidc_issuer,
    )


def _validate_published_file(
    path: Path,
    expected_size: int,
    expected_sha256: str,
    label: str,
    issues: list[str],
) -> None:
    if path.is_symlink() or not path.is_file():
        issues.append(f"published file is missing or unsafe: {label}")
        return
    if stat.S_IMODE(path.stat().st_mode) & 0o444 != 0o444:
        issues.append(f"published file is not publicly readable: {label}")
    if path.stat().st_size != expected_size or _sha256_file(path) != expected_sha256:
        issues.append(f"published file size or SHA-256 differs: {label}")


def _validate_desktop_signature(
    root: Path,
    release: _PublishedDownloadRelease,
    label: str,
    issues: list[str],
    *,
    expected_api_base_url: str | None,
    expected_oidc_issuer: str | None,
) -> None:
    manifest_path = root / "desktop-release-manifest.json"
    signature_path = root / "desktop-release-manifest.json.sig"
    public_key_path = root / "desktop-release-public-key.pem"
    try:
        desktop = json.loads(manifest_path.read_text(encoding="utf-8"))
        signature = base64.b64decode(
            signature_path.read_text(encoding="ascii").strip(), validate=True
        )
        public_key = serialization.load_pem_public_key(public_key_path.read_bytes())
        if not isinstance(public_key, Ed25519PublicKey):
            raise TypeError("desktop public key is not Ed25519")
        public_key.verify(signature, manifest_path.read_bytes())
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        binascii.Error,
        ImportError,
        InvalidSignature,
        TypeError,
        ValueError,
    ) as error:
        issues.append(f"published desktop signature is invalid for {label}: {error}")
        return
    expected_desktop = [
        {
            "name": artifact.name,
            "size_bytes": artifact.size_bytes,
            "sha256": artifact.sha256,
        }
        for artifact in release.artifacts
        if artifact.id in {"linux-deb", "linux-appimage"}
    ]
    if (
        desktop.get("schema_version") != 1
        or desktop.get("application") != "Pretty Listener"
        or desktop.get("version") != release.version
        or desktop.get("source_revision") != release.source_revision
        or desktop.get("signed") is not True
        or desktop.get("artifacts") != expected_desktop
        or desktop.get("signing", {}).get("method") != "ed25519"
        or desktop.get("signing", {}).get("public_key_sha256")
        != release.desktop_public_key_sha256
    ):
        issues.append(f"published desktop manifest identity differs for {label}")
    cloud_config = desktop.get("cloud_config")
    if expected_api_base_url is not None and (
        not isinstance(cloud_config, dict)
        or cloud_config.get("api_base_url") != expected_api_base_url
        or cloud_config.get("oidc_issuer") != expected_oidc_issuer
        or cloud_config.get("oidc_client_id") != "pretty-listener-desktop"
    ):
        issues.append(f"published desktop cloud configuration differs for {label}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_public_directory(path: Path, label: str, issues: list[str]) -> None:
    if path.is_symlink() or not path.is_dir():
        issues.append(f"published directory is missing or unsafe: {label}")
        return
    if stat.S_IMODE(path.stat().st_mode) & 0o555 != 0o555:
        issues.append(f"published directory is not publicly traversable: {label}")


def _download_document(path: Path) -> tuple[str, _DownloadLinkParser]:
    source = path.read_text(encoding="utf-8")
    parser = _DownloadLinkParser()
    parser.feed(source)
    return source, parser


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate production frontend inputs and generated static output."
    )
    parser.add_argument("--site-url", required=True)
    parser.add_argument("--api-base-url", required=True)
    parser.add_argument("--oidc-issuer", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--directory", type=Path)
    parser.add_argument(
        "--rewrite-known-openid-default",
        action="store_true",
        help="replace openid_client's single inert localhost default with SITE_URL/app/",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.rewrite_known_openid_default and args.directory is None:
            raise FrontendReleasePolicyError(
                ["--rewrite-known-openid-default requires --directory"]
            )
        if args.directory is None:
            validate_release_inputs(
                site_url=args.site_url,
                api_base_url=args.api_base_url,
                oidc_issuer=args.oidc_issuer,
                source_revision=args.source_revision,
            )
            print("production frontend policy: release inputs checked")
        else:
            if args.rewrite_known_openid_default:
                rewrite_inert_openid_default(
                    args.directory / "app" / "main.dart.js",
                    replacement_url=args.site_url,
                )
            result = validate_release_directory(
                args.directory,
                site_url=args.site_url,
                api_base_url=args.api_base_url,
                oidc_issuer=args.oidc_issuer,
                source_revision=args.source_revision,
            )
            print(
                "production frontend policy: "
                f"{result.file_count} files ({result.text_file_count} text) checked"
            )
    except FrontendReleasePolicyError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
