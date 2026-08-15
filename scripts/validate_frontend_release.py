from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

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
