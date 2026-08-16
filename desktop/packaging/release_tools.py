from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import importlib.util
import ipaddress
import json
from pathlib import Path, PurePosixPath
import platform
import shutil
import subprocess
import re
import struct
from urllib.parse import urlsplit, urlunsplit

try:
    from nvidia_runtime import verify_no_external_nvidia_runtime
except ModuleNotFoundError as exc:
    if exc.name != "nvidia_runtime":
        raise
    module_path = Path(__file__).with_name("nvidia_runtime.py")
    spec = importlib.util.spec_from_file_location(
        "pretty_listener_packaging_nvidia_runtime",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {module_path}") from exc
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    verify_no_external_nvidia_runtime = module.verify_no_external_nvidia_runtime

try:
    from frozen_payload import verify_no_forbidden_pyav
except ModuleNotFoundError as exc:
    if exc.name != "frozen_payload":
        raise
    module_path = Path(__file__).with_name("frozen_payload.py")
    spec = importlib.util.spec_from_file_location(
        "pretty_listener_packaging_frozen_payload",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {module_path}") from exc
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    verify_no_forbidden_pyav = module.verify_no_forbidden_pyav


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_INSTALLED_PACKAGE_DATA = (
    PurePosixPath("benchmark_fixtures/summary/summary_eval_v1.json"),
)
PARAKEET_RUNTIME_METADATA = {
    "schema_version": 1,
    "runtime_version": "1.0.0",
    "runtime_source_url": "https://github.com/NVIDIA/NeMo-Speech.cpp.git",
    "runtime_source_revision": "5be7bfb104802131e61fe679b3f1401b27270216",
    "ggml_source_revision": "c03b4e2bcece5134827881af90242086daf75be5",
    "sentencepiece_source_revision": "17d7580d6407802f85855d2cc9190634e2c95624",
    "runtime_backend": "nemo-speech",
    "runtime_device": "cpu",
}
LLAMA_CUDA_WHEEL_METADATA = {
    "schema_version": 1,
    "package": "llama-cpp-python",
    "package_version": "0.3.25",
    "cuda_toolkit_version": "12.4",
    "upstream_release_tag": "v0.3.25-cu124",
}
LINUXDEPLOY_METADATA = {
    "schema_version": 1,
    "tool": "linuxdeploy",
    "version": "1-alpha-20251107-1",
    "source_revision": "cc7b86472c3caa3fd729b9dc502fd2aa78394257",
}
PARAKEET_LINUX_BUILDER_IMAGE = (
    "quay.io/pypa/manylinux_2_28_x86_64@sha256:"
    "f854c50adf7b7a325bc4794316f3758d387a41d61f9e2ebca0f26c7dc8f761d4"
)
PARAKEET_LINUX_SOURCE_DATE_EPOCH = 1_786_037_794
PARAKEET_LINUX_BUILD_CONFIGURATION = (
    "cmake_preset=cpu-asr;generator=Unix Makefiles;build_type=Release;"
    "ggml_patched=OFF;ggml_native=OFF;sentencepiece=static;"
    "install_libdir=lib;linker_flags=-pthread,-Wl,--build-id=sha1"
)
CLOUD_CONFIG_SCHEMA_VERSION = 1
CLOUD_CONFIG_KEYS = frozenset(
    {
        "schema_version",
        "api_base_url",
        "oidc_issuer",
        "oidc_client_id",
    }
)
FFMPEG_RELEASE_TARGETS = (
    "windows-x64",
    "linux-x64",
    "macos-arm64",
    "macos-x86_64",
)
PARAKEET_RELEASE_TARGETS = (
    "windows-x64-cpu",
    "linux-x64-cpu",
    "macos-arm64-cpu",
    "macos-x64-cpu",
)
PARAKEET_REQUIRED_NOTICE_PATHS = frozenset(
    {
        "share/licenses/nemo-speech/LICENSE",
        "share/licenses/nemo-speech/NOTICE",
        "share/licenses/nemo-speech/THIRD_PARTY_NOTICES.md",
    }
)
SIGNING_METHODS = {
    "windows": "authenticode-sha256-rfc3161",
    "macos": "apple-developer-id-notarized",
}


def _production_https_url(value: object, label: str) -> str:
    raw = str(value or "").strip()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise RuntimeError(f"Release {label} is invalid") from exc
    if parts.scheme.casefold() != "https" or not parts.hostname:
        raise RuntimeError(f"Release {label} must use HTTPS")
    if parts.username is not None or parts.password is not None:
        raise RuntimeError(f"Release {label} must not contain credentials")
    if parts.query or parts.fragment:
        raise RuntimeError(f"Release {label} must not contain query or fragment")
    host = parts.hostname.casefold().rstrip(".")
    reserved_suffixes = (
        ".localhost",
        ".invalid",
        ".example",
        ".test",
    )
    reserved_domains = {
        "example.com",
        "example.net",
        "example.org",
    }
    if (
        host in {"localhost", "invalid", "example", "test"}
        or host.endswith(reserved_suffixes)
        or any(host == domain or host.endswith(f".{domain}") for domain in reserved_domains)
    ):
        raise RuntimeError(f"Release {label} must not use a placeholder or loopback host")
    try:
        if ipaddress.ip_address(host).is_loopback:
            raise RuntimeError(f"Release {label} must not use a loopback host")
    except ValueError:
        pass
    host_for_url = f"[{host}]" if ":" in host else host
    netloc = host_for_url if port is None else f"{host_for_url}:{port}"
    return urlunsplit(("https", netloc, parts.path.rstrip("/"), "", ""))


def validate_release_cloud_config(raw: Mapping[str, object]) -> dict[str, object]:
    unexpected = set(raw) - CLOUD_CONFIG_KEYS
    if unexpected:
        raise RuntimeError(
            "Release cloud config contains unexpected fields: "
            + ", ".join(sorted(unexpected))
        )
    if raw.get("schema_version") != CLOUD_CONFIG_SCHEMA_VERSION:
        raise RuntimeError("Release cloud config schema_version must be 1")
    client_id = str(raw.get("oidc_client_id") or "").strip()
    if (
        not client_id
        or len(client_id) > 255
        or any(character.isspace() or ord(character) < 32 for character in client_id)
    ):
        raise RuntimeError("Release OIDC client ID is invalid")
    return {
        "schema_version": CLOUD_CONFIG_SCHEMA_VERSION,
        "api_base_url": _production_https_url(
            raw.get("api_base_url"),
            "cloud API URL",
        ),
        "oidc_issuer": _production_https_url(
            raw.get("oidc_issuer"),
            "OIDC issuer URL",
        ),
        "oidc_client_id": client_id,
    }


def load_release_cloud_config(path: Path) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Release cloud config is missing or invalid: {path}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError("Release cloud config must be a JSON object")
    return validate_release_cloud_config(raw)


def write_release_cloud_config(
    output: Path,
    api_base_url: str,
    oidc_issuer: str,
    oidc_client_id: str,
) -> dict[str, object]:
    config = validate_release_cloud_config(
        {
            "schema_version": CLOUD_CONFIG_SCHEMA_VERSION,
            "api_base_url": api_base_url,
            "oidc_issuer": oidc_issuer,
            "oidc_client_id": oidc_client_id,
        }
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return config


def _immutable_https_provenance_url(value: object, label: str) -> str:
    raw = str(value or "").strip()
    try:
        parts = urlsplit(raw)
        parts.port
    except ValueError as exc:
        raise RuntimeError(f"{label} is invalid") from exc
    if (
        parts.scheme.casefold() != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise RuntimeError(f"{label} must be a public HTTPS URL without credentials")
    mutable_markers = {"latest", "latest-release", "nightly", "snapshot"}
    path_parts = {part.casefold() for part in PurePosixPath(parts.path).parts}
    filename = PurePosixPath(parts.path).name.casefold()
    if path_parts & mutable_markers or "latest" in filename:
        raise RuntimeError(f"{label} must identify immutable bytes, not a latest URL")
    return raw


def canonical_json_sha256(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_parakeet_build_receipt(
    target: str,
    receipt: Mapping[str, object],
) -> None:
    expected_keys = {
        "schema_version",
        "target",
        "runtime_source_revision",
        "ggml_source_revision",
        "sentencepiece_source_revision",
        "source_date_epoch",
        "builder_image",
        "build_configuration",
        "toolchain",
        "runtime_files",
        "runtime_archive",
        "source_archive",
    }
    if set(receipt) != expected_keys:
        raise RuntimeError(f"Parakeet build receipt fields are invalid for {target}")
    if receipt.get("schema_version") != 1 or receipt.get("target") != target:
        raise RuntimeError(f"Parakeet build receipt identity is invalid for {target}")
    for field in (
        "runtime_source_revision",
        "ggml_source_revision",
        "sentencepiece_source_revision",
    ):
        if receipt.get(field) != PARAKEET_RUNTIME_METADATA[field]:
            raise RuntimeError(
                f"Parakeet build receipt {field} is not pinned for {target}"
            )
    source_date_epoch = receipt.get("source_date_epoch")
    if not isinstance(source_date_epoch, int) or source_date_epoch <= 0:
        raise RuntimeError(f"Parakeet build receipt timestamp is invalid for {target}")
    builder_image = str(receipt.get("builder_image") or "")
    if re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", builder_image) is None:
        raise RuntimeError(
            f"Parakeet builder image is not digest-pinned for {target}"
        )
    if target == "linux-x64-cpu" and builder_image != PARAKEET_LINUX_BUILDER_IMAGE:
        raise RuntimeError("Linux Parakeet builder image is not the reviewed digest")
    if target == "linux-x64-cpu":
        if receipt.get("source_date_epoch") != PARAKEET_LINUX_SOURCE_DATE_EPOCH:
            raise RuntimeError("Linux Parakeet source timestamp is not pinned")
        if (
            receipt.get("build_configuration")
            != PARAKEET_LINUX_BUILD_CONFIGURATION
        ):
            raise RuntimeError("Linux Parakeet build configuration is not reviewed")
    toolchain = receipt.get("toolchain")
    if not isinstance(toolchain, dict) or any(
        not isinstance(key, str)
        or not key
        or not isinstance(value, str)
        or not value.strip()
        for key, value in toolchain.items()
    ):
        raise RuntimeError(f"Parakeet build toolchain is invalid for {target}")
    required_toolchain = {"compiler", "cmake", "build_tool"}
    if not required_toolchain.issubset(toolchain):
        raise RuntimeError(f"Parakeet build toolchain is incomplete for {target}")
    if target == "linux-x64-cpu":
        compiler_match = re.search(r"\bgcc\s+(\d+)(?:\.|\b)", toolchain["compiler"], re.I)
        if compiler_match is None or int(compiler_match.group(1)) < 13:
            raise RuntimeError("Linux Parakeet release runtime requires GCC 13+")
        if not str(toolchain.get("libc") or "").strip():
            raise RuntimeError("Linux Parakeet build receipt must identify libc")
        if toolchain.get("ggml_build_commit") != PARAKEET_RUNTIME_METADATA[
            "ggml_source_revision"
        ][:7]:
            raise RuntimeError(
                "Linux Parakeet runtime was not built from the clean pinned GGML commit"
            )
        expected_archive_toolchain = {
            "archive_python": "Python 3.12.13",
            "archive_xz": "xz (XZ Utils) 5.2.4",
        }
        if any(
            toolchain.get(field) != value
            for field, value in expected_archive_toolchain.items()
        ):
            raise RuntimeError(
                "Linux Parakeet archives were not created in the reviewed builder"
            )
        linux_abi_limits = {
            "required_glibc": ("GLIBC", (2, 28)),
            "required_glibcxx": ("GLIBCXX", (3, 4, 30)),
        }
        for field, (prefix, maximum) in linux_abi_limits.items():
            match = re.fullmatch(
                rf"{prefix}_(\d+(?:\.\d+)+)",
                str(toolchain.get(field) or ""),
            )
            if match is None:
                raise RuntimeError(
                    f"Linux Parakeet build receipt must identify {prefix} ABI"
                )
            required = tuple(int(part) for part in match.group(1).split("."))
            if required > maximum:
                raise RuntimeError(
                    f"Linux Parakeet runtime requires unsupported {prefix} ABI"
                )
    runtime_files = receipt.get("runtime_files")
    if not isinstance(runtime_files, dict) or not runtime_files:
        raise RuntimeError(f"Parakeet build receipt has no runtime files for {target}")
    for filename, raw_info in runtime_files.items():
        raw_filename = str(filename)
        relative = PurePosixPath(raw_filename)
        if "\\" in raw_filename or relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError(
                f"Parakeet build receipt runtime path is invalid for {target}"
            )
        if (
            not isinstance(raw_info, dict)
            or set(raw_info) != {"size", "sha256"}
            or not isinstance(raw_info.get("size"), int)
            or raw_info["size"] <= 0
            or re.fullmatch(r"[0-9a-f]{64}", str(raw_info.get("sha256") or ""))
            is None
        ):
            raise RuntimeError(
                f"Parakeet build receipt runtime file is invalid for {target}: "
                f"{filename}"
            )
    for label in ("runtime_archive", "source_archive"):
        archive = receipt.get(label)
        if not isinstance(archive, dict) or set(archive) != {"name", "size", "sha256"}:
            raise RuntimeError(
                f"Parakeet build receipt {label} is invalid for {target}"
            )
        name = str(archive.get("name") or "")
        if (
            "\\" in name
            or PurePosixPath(name).name != name
            or name in {"", ".", ".."}
        ):
            raise RuntimeError(
                f"Parakeet build receipt {label} name is invalid for {target}"
            )
        if not isinstance(archive.get("size"), int) or archive["size"] <= 0:
            raise RuntimeError(
                f"Parakeet build receipt {label} size is invalid for {target}"
            )
        if re.fullmatch(r"[0-9a-f]{64}", str(archive.get("sha256") or "")) is None:
            raise RuntimeError(
                f"Parakeet build receipt {label} hash is invalid for {target}"
            )


def validate_ffmpeg_release_target(target: str, target_data: Mapping[str, object]) -> None:
    required_metadata = (
        "version",
        "binary_archive_url",
        "binary_archive_size",
        "binary_archive_sha256",
        "source_archive_url",
        "source_archive_size",
        "source_revision",
        "source_archive_sha256",
        "build_recipe_archive_url",
        "build_recipe_archive_size",
        "build_recipe_revision",
        "build_recipe_archive_sha256",
        "license",
        "build_configuration",
    )
    missing = [
        name
        for name in required_metadata
        if not target_data.get(name)
        or "REPLACE_ME" in str(target_data.get(name)).upper()
    ]
    if missing:
        raise RuntimeError(
            f"FFmpeg metadata is incomplete for {target}: {', '.join(missing)}"
        )
    if target_data.get("license") not in {
        "LGPL-2.1-or-later",
        "LGPL-3.0-or-later",
    }:
        raise RuntimeError(f"FFmpeg license is not approved for {target}")
    configuration = str(target_data["build_configuration"])
    if "--enable-gpl" in configuration or "--enable-nonfree" in configuration:
        raise RuntimeError(f"FFmpeg GPL/nonfree build is forbidden for {target}")
    for field in (
        "binary_archive_size",
        "source_archive_size",
        "build_recipe_archive_size",
    ):
        if type(target_data.get(field)) is not int or target_data[field] <= 0:
            raise RuntimeError(f"FFmpeg {field} is invalid for {target}")
    for field in (
        "binary_archive_sha256",
        "source_archive_sha256",
        "build_recipe_archive_sha256",
    ):
        if re.fullmatch(r"[0-9a-fA-F]{64}", str(target_data[field])) is None:
            raise RuntimeError(f"FFmpeg {field} is invalid for {target}")
    for field in ("source_revision", "build_recipe_revision"):
        if re.fullmatch(r"[0-9a-f]{40}", str(target_data[field])) is None:
            raise RuntimeError(f"FFmpeg {field} is invalid for {target}")
    _immutable_https_provenance_url(
        target_data["binary_archive_url"],
        f"FFmpeg binary archive URL for {target}",
    )
    _immutable_https_provenance_url(
        target_data["source_archive_url"],
        f"FFmpeg source archive URL for {target}",
    )
    _immutable_https_provenance_url(
        target_data["build_recipe_archive_url"],
        f"FFmpeg build recipe archive URL for {target}",
    )
    if str(target_data["source_revision"]) not in str(
        target_data["source_archive_url"]
    ):
        raise RuntimeError(
            f"FFmpeg source archive URL is not bound to source_revision for {target}"
        )
    if str(target_data["build_recipe_revision"]) not in str(
        target_data["build_recipe_archive_url"]
    ):
        raise RuntimeError(
            "FFmpeg build recipe archive URL is not bound to "
            f"build_recipe_revision for {target}"
        )
    files = target_data.get("files")
    if not isinstance(files, dict) or not files:
        raise RuntimeError(f"FFmpeg file hashes are missing for {target}")
    required_files = (
        {"ffmpeg.exe", "ffprobe.exe"}
        if target == "windows-x64"
        else {"ffmpeg", "ffprobe"}
    )
    if not required_files.issubset(files):
        raise RuntimeError(f"FFmpeg executables are missing from manifest for {target}")
    for filename, digest in files.items():
        raw_filename = str(filename)
        relative = PurePosixPath(raw_filename)
        if "\\" in raw_filename or relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError(f"FFmpeg manifest path is invalid for {target}: {filename}")
        if re.fullmatch(r"[0-9a-fA-F]{64}", str(digest)) is None:
            raise RuntimeError(f"FFmpeg file hash is invalid for {target}: {filename}")


def validate_parakeet_release_target(
    target: str,
    target_data: Mapping[str, object],
) -> None:
    if target_data.get("release_ready") is not True:
        reason = str(target_data.get("reason") or "runtime is not registered")
        raise RuntimeError(f"Parakeet runtime target {target} is blocked: {reason}")
    required_metadata = (
        "binary_archive_url",
        "binary_archive_sha256",
        "source_archive_url",
        "source_archive_sha256",
        "build_configuration",
        "license",
        "build_receipt",
        "build_receipt_sha256",
    )
    missing = [
        name
        for name in required_metadata
        if not target_data.get(name)
        or "REPLACE_ME" in str(target_data.get(name)).upper()
    ]
    if missing:
        raise RuntimeError(
            f"Parakeet runtime metadata is incomplete for {target}: "
            + ", ".join(missing)
        )
    if target_data.get("license") != "Apache-2.0":
        raise RuntimeError(f"Unexpected NeMo-Speech.cpp license for {target}")
    receipt = target_data.get("build_receipt")
    if not isinstance(receipt, dict):
        raise RuntimeError(f"Parakeet build receipt is missing for {target}")
    validate_parakeet_build_receipt(target, receipt)
    if target_data.get("build_configuration") != receipt["build_configuration"]:
        raise RuntimeError(
            f"Parakeet build configuration does not match its receipt for {target}"
        )
    if target_data.get("build_receipt_sha256") != canonical_json_sha256(receipt):
        raise RuntimeError(f"Parakeet build receipt hash is invalid for {target}")
    for field in ("binary_archive_sha256", "source_archive_sha256"):
        if re.fullmatch(r"[0-9a-f]{64}", str(target_data[field])) is None:
            raise RuntimeError(f"Invalid {field} for Parakeet runtime {target}")
    _immutable_https_provenance_url(
        target_data["binary_archive_url"],
        f"Parakeet binary archive URL for {target}",
    )
    receipt_archives = {
        "binary_archive": receipt["runtime_archive"],
        "source_archive": receipt["source_archive"],
    }
    for prefix, archive in receipt_archives.items():
        if target_data[f"{prefix}_sha256"] != archive["sha256"]:
            raise RuntimeError(
                f"Parakeet {prefix} does not match its build receipt for {target}"
            )
        url_name = PurePosixPath(
            urlsplit(str(target_data[f"{prefix}_url"])).path
        ).name
        if url_name != archive["name"]:
            raise RuntimeError(
                f"Parakeet {prefix} URL does not match its build receipt for {target}"
            )
    _immutable_https_provenance_url(
        target_data["source_archive_url"],
        f"Parakeet source archive URL for {target}",
    )
    files = target_data.get("files")
    if not isinstance(files, dict) or not files:
        raise RuntimeError(f"Parakeet runtime file hashes are missing for {target}")
    if files != receipt["runtime_files"]:
        raise RuntimeError(
            f"Parakeet runtime files do not match the build receipt for {target}"
        )
    executable_name = "nemo-speech.exe" if target.startswith("windows-") else "nemo-speech"
    if f"bin/{executable_name}" not in files:
        raise RuntimeError(f"Parakeet runtime executable is not registered for {target}")
    missing_notices = PARAKEET_REQUIRED_NOTICE_PATHS - set(files)
    if missing_notices:
        raise RuntimeError(
            f"Parakeet runtime notices are missing for {target}: "
            + ", ".join(sorted(missing_notices))
        )
    for filename, raw_info in files.items():
        raw_filename = str(filename)
        relative = PurePosixPath(raw_filename)
        if "\\" in raw_filename or relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError(f"Invalid Parakeet runtime path: {filename}")
        if not isinstance(raw_info, dict):
            raise RuntimeError(f"Invalid Parakeet runtime file entry: {filename}")
        expected_size = raw_info.get("size")
        expected_hash = str(raw_info.get("sha256") or "")
        if (
            not isinstance(expected_size, int)
            or expected_size <= 0
            or re.fullmatch(r"[0-9a-f]{64}", expected_hash) is None
        ):
            raise RuntimeError(f"Invalid Parakeet runtime file metadata: {filename}")


def check_release_input_readiness(
    ffmpeg_manifest_path: Path,
    parakeet_manifest_path: Path,
    linuxdeploy_manifest_path: Path | None = None,
) -> None:
    blockers: list[str] = []
    try:
        ffmpeg = json.loads(ffmpeg_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        blockers.append(f"FFmpeg manifest is missing or invalid: {exc}")
        ffmpeg = {}
    if isinstance(ffmpeg, dict) and ffmpeg.get("schema_version") != 1:
        blockers.append("FFmpeg manifest schema_version must be 1")
    for target in FFMPEG_RELEASE_TARGETS:
        value = ffmpeg.get("targets", {}).get(target) if isinstance(ffmpeg, dict) else None
        try:
            if not isinstance(value, dict):
                raise RuntimeError(f"FFmpeg manifest has no target {target}")
            validate_ffmpeg_release_target(target, value)
        except RuntimeError as exc:
            blockers.append(str(exc))
    try:
        parakeet = json.loads(parakeet_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        blockers.append(f"Parakeet manifest is missing or invalid: {exc}")
        parakeet = {}
    if isinstance(parakeet, dict) and any(
        parakeet.get(key) != value for key, value in PARAKEET_RUNTIME_METADATA.items()
    ):
        blockers.append("Parakeet runtime manifest metadata is not pinned")
    for target in PARAKEET_RELEASE_TARGETS:
        value = (
            parakeet.get("targets", {}).get(target)
            if isinstance(parakeet, dict)
            else None
        )
        try:
            if not isinstance(value, dict):
                raise RuntimeError(f"Parakeet runtime manifest has no target {target}")
            validate_parakeet_release_target(target, value)
        except RuntimeError as exc:
            blockers.append(str(exc))
    try:
        load_linuxdeploy_manifest(
            linuxdeploy_manifest_path
            or ROOT / "packaging" / "linuxdeploy-manifest.json"
        )
    except RuntimeError as exc:
        blockers.append(str(exc))
    if blockers:
        raise RuntimeError(
            "Release inputs are not ready:\n- " + "\n- ".join(blockers)
        )


def check_linux_release_input_readiness(
    ffmpeg_manifest_path: Path,
    linuxdeploy_manifest_path: Path,
    *,
    include_parakeet: bool = False,
    parakeet_manifest_path: Path | None = None,
) -> None:
    """Validate only inputs consumed by the Linux release being built.

    The all-platform release gate remains strict. A Linux-only release must not
    be blocked by unavailable macOS metadata, while an explicitly requested
    Parakeet bundle remains fail-closed until its reviewed target is registered.
    """

    try:
        ffmpeg = json.loads(ffmpeg_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"FFmpeg manifest is missing or invalid: {ffmpeg_manifest_path}"
        ) from exc
    if not isinstance(ffmpeg, dict) or ffmpeg.get("schema_version") != 1:
        raise RuntimeError("FFmpeg manifest schema_version must be 1")
    targets = ffmpeg.get("targets")
    linux_ffmpeg = targets.get("linux-x64") if isinstance(targets, dict) else None
    if not isinstance(linux_ffmpeg, dict):
        raise RuntimeError("FFmpeg manifest has no target linux-x64")
    validate_ffmpeg_release_target("linux-x64", linux_ffmpeg)
    load_linuxdeploy_manifest(linuxdeploy_manifest_path)

    if not include_parakeet:
        return
    manifest_path = parakeet_manifest_path or ROOT / "packaging" / "parakeet-runtime-manifest.json"
    try:
        parakeet = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Parakeet manifest is missing or invalid: {manifest_path}"
        ) from exc
    if not isinstance(parakeet, dict) or any(
        parakeet.get(key) != value
        for key, value in PARAKEET_RUNTIME_METADATA.items()
    ):
        raise RuntimeError("Parakeet runtime manifest metadata is not pinned")
    targets = parakeet.get("targets")
    linux_parakeet = (
        targets.get("linux-x64-cpu") if isinstance(targets, dict) else None
    )
    if not isinstance(linux_parakeet, dict):
        raise RuntimeError("Parakeet runtime manifest has no target linux-x64-cpu")
    validate_parakeet_release_target("linux-x64-cpu", linux_parakeet)


def project_version(root: Path = ROOT) -> str:
    content = (root / "pyproject.toml").read_text(encoding="utf-8")
    project_match = re.search(r"(?ms)^\[project\]\s*(.*?)(?=^\[|\Z)", content)
    if project_match is None:
        raise RuntimeError("pyproject.toml has no [project] section")
    version_match = re.search(
        r'^version\s*=\s*["\']([^"\']+)["\']\s*$',
        project_match.group(1),
        re.MULTILINE,
    )
    if version_match is None:
        raise RuntimeError("pyproject.toml has no project.version")
    return version_match.group(1)


def verify_installed_package_data(
    package_root: Path | None = None,
    source_root: Path = ROOT,
) -> None:
    """Require release-critical package data to match the source byte-for-byte."""

    if package_root is None:
        package_spec = importlib.util.find_spec("pretty_listener")
        if package_spec is None or package_spec.origin is None:
            raise RuntimeError("Installed pretty_listener package cannot be located")
        package_root = Path(package_spec.origin).resolve().parent
    else:
        package_root = package_root.resolve()
    source_root = source_root.resolve()

    for relative_path in REQUIRED_INSTALLED_PACKAGE_DATA:
        source_path = source_root.joinpath(*relative_path.parts)
        installed_path = package_root.joinpath(*relative_path.parts)
        if not source_path.is_file():
            raise RuntimeError(
                f"Required source package data is missing: {source_path}"
            )
        if not installed_path.is_file():
            raise RuntimeError(
                f"Required installed package data is missing: {installed_path}"
            )
        if (
            installed_path.stat().st_size != source_path.stat().st_size
            or sha256(installed_path) != sha256(source_path)
        ):
            raise RuntimeError(
                "Installed package data does not match the release source: "
                f"{installed_path}"
            )


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_signing_report(
    output: Path,
    platform_name: str,
    method: str,
    identity: str,
    artifacts: list[Path],
    notary_results: list[Path] | None = None,
) -> dict[str, object]:
    """Write a hash-bound attestation after native signature verification.

    The platform builders call this only after ``signtool verify`` (Windows) or
    ``codesign``/``spctl``/``stapler`` (macOS) have all succeeded.  The release
    finalizer independently binds every report entry to the artifact bytes.
    """

    expected_method = SIGNING_METHODS.get(platform_name)
    if expected_method is None or method != expected_method:
        raise RuntimeError(
            f"Unsupported signing method for {platform_name}: {method}"
        )
    normalized_identity = identity.strip()
    if not normalized_identity:
        raise RuntimeError("Signing identity is required")
    if platform_name == "windows" and re.fullmatch(
        r"[0-9a-fA-F]{40}", normalized_identity
    ) is None:
        raise RuntimeError("Windows signing identity must be a SHA-1 thumbprint")
    if platform_name == "macos" and not normalized_identity.startswith(
        "Developer ID Application:"
    ):
        raise RuntimeError("macOS signing identity must be a Developer ID Application")
    if not artifacts:
        raise RuntimeError("At least one signed artifact is required")

    artifact_entries: list[dict[str, object]] = []
    seen_names: set[str] = set()
    for artifact in artifacts:
        if (
            artifact.is_symlink()
            or not artifact.is_file()
            or artifact.stat().st_size <= 0
        ):
            raise RuntimeError(f"Signed artifact is missing: {artifact}")
        if artifact.name in seen_names:
            raise RuntimeError(f"Duplicate signed artifact: {artifact.name}")
        seen_names.add(artifact.name)
        artifact_entries.append(
            {
                "name": artifact.name,
                "size_bytes": artifact.stat().st_size,
                "sha256": sha256(artifact),
            }
        )

    notarizations: list[dict[str, str]] = []
    for result_path in notary_results or []:
        if result_path.is_symlink():
            raise RuntimeError(
                f"Notarization result must not be a symlink: {result_path}"
            )
        try:
            raw = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Notarization result is missing or invalid: {result_path}"
            ) from exc
        status = str(raw.get("status") or "").strip()
        submission_id = str(raw.get("id") or raw.get("submissionId") or "").strip()
        if status.casefold() != "accepted" or not submission_id:
            raise RuntimeError(
                f"Apple notarization was not accepted: {result_path} ({status})"
            )
        notarizations.append(
            {
                "id": submission_id,
                "status": "Accepted",
                "result_sha256": sha256(result_path),
            }
        )
    if platform_name == "macos" and len(notarizations) != 2:
        raise RuntimeError(
            "macOS signing report requires accepted app and DMG notarizations"
        )
    if platform_name == "windows" and notarizations:
        raise RuntimeError("Windows signing reports must not contain notarizations")

    report: dict[str, object] = {
        "schema_version": 1,
        "platform": platform_name,
        "method": method,
        "identity": normalized_identity,
        "status": "verified",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "artifacts": artifact_entries,
    }
    if notarizations:
        report["notarizations"] = notarizations
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def check_clean(root: Path = ROOT) -> None:
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        dirty = completed.stdout.strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        from dulwich.porcelain import status
        from dulwich.repo import Repo

        result = status(Repo.discover(str(root)))
        staged_changes = any(result.staged.values())
        dirty = (
            ""
            if not (staged_changes or result.unstaged or result.untracked)
            else str(result)
        )
    if dirty:
        raise RuntimeError("Release builds require a clean working tree.\n" + dirty)


def source_revision(root: Path = ROOT) -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("Release builds require a Git source revision") from exc
    revision = completed.stdout.strip().casefold()
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision) is None:
        raise RuntimeError("Release source revision is invalid")
    return revision


def verify_architecture(expected: str) -> None:
    current = platform.machine().lower()
    aliases = {
        "x86_64": {"x86_64", "amd64"},
        "arm64": {"arm64", "aarch64"},
    }
    if current not in aliases.get(expected, {expected}):
        raise RuntimeError(f"Expected architecture {expected}, current host is {current}")
    if expected in {"x86_64", "arm64"} and struct.calcsize("P") != 8:
        raise RuntimeError(
            f"Expected a 64-bit Python interpreter, got {struct.calcsize('P') * 8}-bit"
        )


def verify_ffmpeg_bundle(target: str, manifest_path: Path, binary_dir: Path) -> dict:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise RuntimeError("FFmpeg manifest schema_version must be 1")
    target_data = raw.get("targets", {}).get(target)
    if not isinstance(target_data, dict):
        raise RuntimeError(f"FFmpeg manifest has no target {target}")
    validate_ffmpeg_release_target(target, target_data)
    files = target_data["files"]
    binary_root = binary_dir.resolve()
    actual_files: set[str] = set()
    for path in binary_dir.rglob("*"):
        if not path.is_file():
            continue
        resolved = path.resolve()
        try:
            resolved.relative_to(binary_root)
        except ValueError as exc:
            raise RuntimeError(f"Bundled FFmpeg path escapes its root: {path}") from exc
        actual_files.add(path.relative_to(binary_dir).as_posix())
    expected_files = set(files)
    if actual_files != expected_files:
        missing = sorted(expected_files - actual_files)
        unexpected = sorted(actual_files - expected_files)
        details = []
        if missing:
            details.append("missing: " + ", ".join(missing))
        if unexpected:
            details.append("unregistered: " + ", ".join(unexpected))
        raise RuntimeError("Bundled FFmpeg file set mismatch (" + "; ".join(details) + ")")
    for filename, expected_hash in files.items():
        path = binary_dir / filename
        if not path.is_file():
            raise RuntimeError(f"Bundled FFmpeg file is missing: {path}")
        actual_hash = sha256(path)
        if actual_hash.lower() != str(expected_hash).lower():
            raise RuntimeError(
                f"FFmpeg checksum mismatch for {filename}: {actual_hash} != {expected_hash}"
            )
    return target_data


def verify_parakeet_runtime_bundle(
    target: str,
    manifest_path: Path,
    runtime_dir: Path,
) -> dict:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if any(raw.get(key) != value for key, value in PARAKEET_RUNTIME_METADATA.items()):
        raise RuntimeError("Parakeet runtime manifest metadata is not pinned")
    target_data = raw.get("targets", {}).get(target)
    if not isinstance(target_data, dict):
        raise RuntimeError(f"Parakeet runtime manifest has no target {target}")
    validate_parakeet_release_target(target, target_data)
    files = target_data["files"]
    for filename, raw_info in files.items():
        path = (runtime_dir / str(filename)).resolve()
        try:
            path.relative_to(runtime_dir.resolve())
        except ValueError as exc:
            raise RuntimeError(
                f"Parakeet runtime path escapes its root: {filename}"
            ) from exc
        if not path.is_file():
            raise RuntimeError(f"Bundled Parakeet runtime file is missing: {path}")
        expected_size = raw_info["size"]
        expected_hash = str(raw_info["sha256"])
        if path.stat().st_size != expected_size or sha256(path) != expected_hash:
            raise RuntimeError(
                f"Parakeet runtime checksum mismatch for {filename}"
            )
    return target_data


def validate_llama_cuda_wheel_target(
    target: str,
    target_data: Mapping[str, object],
) -> None:
    if target_data.get("release_ready") is not True:
        reason = str(target_data.get("reason") or "wheel is not registered")
        raise RuntimeError(f"llama.cpp CUDA wheel target {target} is blocked: {reason}")
    required_metadata = (
        "filename",
        "url",
        "sha256",
        "size",
        "license",
        "host_runtime",
    )
    missing = [name for name in required_metadata if not target_data.get(name)]
    if missing:
        raise RuntimeError(
            f"llama.cpp CUDA wheel metadata is incomplete for {target}: "
            + ", ".join(missing)
        )
    if target_data.get("license") != "MIT":
        raise RuntimeError(f"Unexpected llama-cpp-python license for {target}")
    _immutable_https_provenance_url(
        target_data["url"],
        f"llama.cpp CUDA wheel URL for {target}",
    )
    if (
        PurePosixPath(urlsplit(str(target_data["url"])).path).name
        != target_data["filename"]
    ):
        raise RuntimeError(
            f"llama.cpp CUDA wheel URL filename mismatch for {target}"
        )
    expected_hash = str(target_data["sha256"])
    expected_size = target_data["size"]
    if re.fullmatch(r"[0-9a-f]{64}", expected_hash) is None:
        raise RuntimeError(f"Invalid llama.cpp CUDA wheel hash for {target}")
    if not isinstance(expected_size, int) or expected_size <= 0:
        raise RuntimeError(f"Invalid llama.cpp CUDA wheel size for {target}")


def validate_linuxdeploy_release_input(raw: Mapping[str, object]) -> None:
    if any(raw.get(key) != value for key, value in LINUXDEPLOY_METADATA.items()):
        raise RuntimeError("linuxdeploy release metadata is not pinned")
    required = (
        "filename",
        "url",
        "size",
        "sha256",
        "source_archive_url",
        "source_archive_size",
        "source_archive_sha256",
        "license",
    )
    missing = [field for field in required if not raw.get(field)]
    if missing:
        raise RuntimeError(
            "linuxdeploy release metadata is incomplete: " + ", ".join(missing)
        )
    if raw.get("filename") != "linuxdeploy-x86_64.AppImage":
        raise RuntimeError("linuxdeploy filename is not reviewed")
    if raw.get("license") != "MIT":
        raise RuntimeError("linuxdeploy license is not reviewed")
    for field in ("size", "source_archive_size"):
        if type(raw.get(field)) is not int or raw[field] <= 0:
            raise RuntimeError(f"linuxdeploy {field} is invalid")
    for field in ("sha256", "source_archive_sha256"):
        if re.fullmatch(r"[0-9a-f]{64}", str(raw.get(field) or "")) is None:
            raise RuntimeError(f"linuxdeploy {field} is invalid")
    binary_url = _immutable_https_provenance_url(
        raw["url"], "linuxdeploy binary URL"
    )
    source_url = _immutable_https_provenance_url(
        raw["source_archive_url"], "linuxdeploy source archive URL"
    )
    if PurePosixPath(urlsplit(binary_url).path).name != raw["filename"]:
        raise RuntimeError("linuxdeploy binary URL filename does not match")
    if str(raw["version"]) not in binary_url:
        raise RuntimeError("linuxdeploy binary URL is not bound to its version")
    if str(raw["source_revision"]) not in source_url:
        raise RuntimeError("linuxdeploy source URL is not bound to its revision")


def load_linuxdeploy_manifest(path: Path) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"linuxdeploy manifest is missing or invalid: {path}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError("linuxdeploy manifest must be a JSON object")
    validate_linuxdeploy_release_input(raw)
    return raw


def verify_linuxdeploy(path: Path, manifest_path: Path) -> dict[str, object]:
    raw = load_linuxdeploy_manifest(manifest_path)
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"Verified linuxdeploy executable is missing: {path}")
    if path.name != raw["filename"]:
        raise RuntimeError(f"Unexpected linuxdeploy filename: {path.name}")
    if path.stat().st_size != raw["size"] or sha256(path) != raw["sha256"]:
        raise RuntimeError("linuxdeploy executable checksum mismatch")
    return raw


def verify_llama_cuda_wheel(
    target: str,
    manifest_path: Path,
    wheel_path: Path,
) -> dict:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if any(raw.get(key) != value for key, value in LLAMA_CUDA_WHEEL_METADATA.items()):
        raise RuntimeError("llama.cpp CUDA wheel manifest metadata is not pinned")
    target_data = raw.get("targets", {}).get(target)
    if not isinstance(target_data, dict):
        raise RuntimeError(f"llama.cpp CUDA wheel manifest has no target {target}")
    validate_llama_cuda_wheel_target(target, target_data)
    expected_hash = str(target_data["sha256"])
    expected_size = target_data["size"]
    if wheel_path.name != target_data["filename"]:
        raise RuntimeError(
            f"Unexpected llama.cpp CUDA wheel filename for {target}: {wheel_path.name}"
        )
    if not wheel_path.is_file():
        raise RuntimeError(f"llama.cpp CUDA wheel is missing: {wheel_path}")
    if wheel_path.stat().st_size != expected_size or sha256(wheel_path) != expected_hash:
        raise RuntimeError(f"llama.cpp CUDA wheel checksum mismatch for {target}")
    return target_data


def stage_parakeet_runtime_bundle(
    target: str,
    manifest_path: Path,
    runtime_dir: Path,
    output: Path,
) -> dict:
    target_data = verify_parakeet_runtime_bundle(target, manifest_path, runtime_dir)
    if output.exists() and any(output.iterdir()):
        raise RuntimeError(f"Parakeet runtime staging directory is not empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    files = target_data["files"]
    for filename in files:
        source = runtime_dir / filename
        destination = output / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination, follow_symlinks=True)
    bundle_manifest = {
        "schema_version": 1,
        "target": target,
        "runtime_version": PARAKEET_RUNTIME_METADATA["runtime_version"],
        "runtime_source_revision": PARAKEET_RUNTIME_METADATA[
            "runtime_source_revision"
        ],
        "ggml_source_revision": PARAKEET_RUNTIME_METADATA[
            "ggml_source_revision"
        ],
        "sentencepiece_source_revision": PARAKEET_RUNTIME_METADATA[
            "sentencepiece_source_revision"
        ],
        "runtime_backend": PARAKEET_RUNTIME_METADATA["runtime_backend"],
        "runtime_device": PARAKEET_RUNTIME_METADATA["runtime_device"],
        "build_receipt_sha256": target_data["build_receipt_sha256"],
        "files": files,
    }
    (output / "bundle-manifest.json").write_text(
        json.dumps(bundle_manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return bundle_manifest


def write_capabilities(
    output: Path,
    platform_name: str,
    architecture: str,
    audio_backend: str,
    summary_accelerator: str,
    binary_dir: Path,
    parakeet_runtime_dir: Path | None = None,
) -> None:
    suffix = ".exe" if platform_name == "windows" else ""
    data = {
        "source_revision": source_revision(),
        "platform": platform_name,
        "architecture": architecture,
        "audio_backend": audio_backend,
        "builtin_summary_accelerator": summary_accelerator,
        "bundled_ffmpeg": (binary_dir / f"ffmpeg{suffix}").is_file(),
        "bundled_ffprobe": (binary_dir / f"ffprobe{suffix}").is_file(),
        "bundled_parakeet_runtime": bool(
            parakeet_runtime_dir is not None
            and (parakeet_runtime_dir / "bundle-manifest.json").is_file()
        ),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("version")
    subparsers.add_parser("check-clean")
    package_data_parser = subparsers.add_parser("verify-installed-package-data")
    package_data_parser.add_argument("--package-root", type=Path)
    package_data_parser.add_argument("--source-root", type=Path, default=ROOT)
    arch_parser = subparsers.add_parser("check-arch")
    arch_parser.add_argument("expected")
    verify_parser = subparsers.add_parser("verify-ffmpeg")
    verify_parser.add_argument("--target", required=True)
    verify_parser.add_argument("--manifest", type=Path, required=True)
    verify_parser.add_argument("--binary-dir", type=Path, required=True)
    parakeet_parser = subparsers.add_parser("stage-parakeet-runtime")
    parakeet_parser.add_argument("--target", required=True)
    parakeet_parser.add_argument("--manifest", type=Path, required=True)
    parakeet_parser.add_argument("--runtime-dir", type=Path, required=True)
    parakeet_parser.add_argument("--output", type=Path, required=True)
    llama_cuda_parser = subparsers.add_parser("verify-llama-cuda-wheel")
    llama_cuda_parser.add_argument("--target", required=True)
    llama_cuda_parser.add_argument("--manifest", type=Path, required=True)
    llama_cuda_parser.add_argument("--wheel", type=Path, required=True)
    nvidia_payload_parser = subparsers.add_parser(
        "verify-no-bundled-nvidia-runtime"
    )
    nvidia_payload_parser.add_argument("--root", type=Path, required=True)
    pyav_payload_parser = subparsers.add_parser("verify-no-bundled-pyav")
    pyav_payload_parser.add_argument("--root", type=Path, required=True)
    capabilities_parser = subparsers.add_parser("write-capabilities")
    capabilities_parser.add_argument("--output", type=Path, required=True)
    capabilities_parser.add_argument("--platform", required=True)
    capabilities_parser.add_argument("--architecture", required=True)
    capabilities_parser.add_argument("--audio-backend", required=True)
    capabilities_parser.add_argument("--summary-accelerator", required=True)
    capabilities_parser.add_argument("--binary-dir", type=Path, required=True)
    capabilities_parser.add_argument("--parakeet-runtime-dir", type=Path)
    cloud_config_parser = subparsers.add_parser("write-cloud-config")
    cloud_config_parser.add_argument("--output", type=Path, required=True)
    cloud_config_parser.add_argument("--api-base-url", required=True)
    cloud_config_parser.add_argument("--oidc-issuer", required=True)
    cloud_config_parser.add_argument(
        "--oidc-client-id",
        default="pretty-listener-desktop",
    )
    validate_cloud_config_parser = subparsers.add_parser("validate-cloud-config")
    validate_cloud_config_parser.add_argument("--api-base-url", required=True)
    validate_cloud_config_parser.add_argument("--oidc-issuer", required=True)
    validate_cloud_config_parser.add_argument(
        "--oidc-client-id",
        default="pretty-listener-desktop",
    )
    readiness_parser = subparsers.add_parser("check-release-inputs")
    readiness_parser.add_argument(
        "--ffmpeg-manifest",
        type=Path,
        default=Path("packaging/ffmpeg-manifest.json"),
    )
    readiness_parser.add_argument(
        "--parakeet-runtime-manifest",
        type=Path,
        default=Path("packaging/parakeet-runtime-manifest.json"),
    )
    readiness_parser.add_argument(
        "--linuxdeploy-manifest",
        type=Path,
        default=Path("packaging/linuxdeploy-manifest.json"),
    )
    linux_readiness_parser = subparsers.add_parser("check-linux-release-inputs")
    linux_readiness_parser.add_argument(
        "--ffmpeg-manifest",
        type=Path,
        default=Path("packaging/ffmpeg-manifest.json"),
    )
    linux_readiness_parser.add_argument(
        "--linuxdeploy-manifest",
        type=Path,
        default=Path("packaging/linuxdeploy-manifest.json"),
    )
    linux_readiness_parser.add_argument(
        "--parakeet-runtime-manifest",
        type=Path,
        default=Path("packaging/parakeet-runtime-manifest.json"),
    )
    linux_readiness_parser.add_argument("--include-parakeet", action="store_true")
    signing_parser = subparsers.add_parser("write-signing-report")
    signing_parser.add_argument("--output", type=Path, required=True)
    signing_parser.add_argument(
        "--platform", choices=tuple(SIGNING_METHODS), required=True
    )
    signing_parser.add_argument("--method", required=True)
    signing_parser.add_argument("--identity", required=True)
    signing_parser.add_argument(
        "--artifact", action="append", type=Path, required=True
    )
    signing_parser.add_argument(
        "--notary-result", action="append", type=Path, default=[]
    )
    args = parser.parse_args()
    if args.command == "version":
        print(project_version())
    elif args.command == "check-clean":
        check_clean()
    elif args.command == "verify-installed-package-data":
        verify_installed_package_data(args.package_root, args.source_root)
    elif args.command == "check-arch":
        verify_architecture(args.expected)
    elif args.command == "verify-ffmpeg":
        verify_ffmpeg_bundle(args.target, args.manifest, args.binary_dir)
    elif args.command == "stage-parakeet-runtime":
        stage_parakeet_runtime_bundle(
            args.target,
            args.manifest,
            args.runtime_dir,
            args.output,
        )
    elif args.command == "verify-llama-cuda-wheel":
        verify_llama_cuda_wheel(args.target, args.manifest, args.wheel)
    elif args.command == "verify-no-bundled-nvidia-runtime":
        verify_no_external_nvidia_runtime(args.root)
    elif args.command == "verify-no-bundled-pyav":
        verify_no_forbidden_pyav(args.root)
    elif args.command == "write-capabilities":
        write_capabilities(
            args.output,
            args.platform,
            args.architecture,
            args.audio_backend,
            args.summary_accelerator,
            args.binary_dir,
            args.parakeet_runtime_dir,
        )
    elif args.command == "write-cloud-config":
        write_release_cloud_config(
            args.output,
            args.api_base_url,
            args.oidc_issuer,
            args.oidc_client_id,
        )
    elif args.command == "validate-cloud-config":
        validate_release_cloud_config(
            {
                "schema_version": CLOUD_CONFIG_SCHEMA_VERSION,
                "api_base_url": args.api_base_url,
                "oidc_issuer": args.oidc_issuer,
                "oidc_client_id": args.oidc_client_id,
            }
        )
    elif args.command == "check-release-inputs":
        check_release_input_readiness(
            args.ffmpeg_manifest,
            args.parakeet_runtime_manifest,
            args.linuxdeploy_manifest,
        )
    elif args.command == "check-linux-release-inputs":
        check_linux_release_input_readiness(
            args.ffmpeg_manifest,
            args.linuxdeploy_manifest,
            include_parakeet=args.include_parakeet,
            parakeet_manifest_path=args.parakeet_runtime_manifest,
        )
    elif args.command == "write-signing-report":
        write_signing_report(
            args.output,
            args.platform,
            args.method,
            args.identity,
            args.artifact,
            args.notary_result,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
