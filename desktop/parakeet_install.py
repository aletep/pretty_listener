from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable
import uuid

from .config import data_dir
from .model_download import (
    DownloadCancelled,
    ModelDownloadProgress,
    ModelDownloadRequest,
    ModelDownloadResult,
    ModelDownloadService,
)
from .runtime import is_frozen, resource_path


PARAKEET_MODEL_ID = "parakeet"
PARAKEET_BACKEND = "nemo-speech"
PARAKEET_REPO_ID = "nvidia/parakeet-tdt-0.6b-v3"
PARAKEET_REVISION = "541d1f99c6b0c3cd0b11a95167540bb8edefd82b"
PARAKEET_MODEL_FILENAME = "parakeet-tdt-0.6b-v3.q8_0.gguf"
PARAKEET_MODEL_SIZE = 713_975_456
PARAKEET_MODEL_SHA256 = (
    "e3880d0aaaaf2c308ea2c35016b2b895c423eb3fda924c1b463d1c19b7f4d32e"
)
PARAKEET_MODEL_LICENSE = "CC-BY-4.0"

NEMO_SPEECH_SOURCE_URL = "https://github.com/NVIDIA/NeMo-Speech.cpp.git"
NEMO_SPEECH_SOURCE_REVISION = "5be7bfb104802131e61fe679b3f1401b27270216"
NEMO_SPEECH_RUNTIME_VERSION = "1.0.0"
NEMO_SPEECH_DEVICE = "cpu"
NEMO_SPEECH_GGML_REVISION = "c03b4e2bcece5134827881af90242086daf75be5"

# This is the exact Linux x86_64 CPU executable used for the acceptance
# benchmark.  A developer may adopt this already-built prefix without trusting
# an arbitrary executable.  Other release targets must be registered with
# their own complete bundle manifest before they can be shipped.
PINNED_ADOPTABLE_RUNTIME_FILES = {
    "linux-x64-cpu": {
        "bin/nemo-speech": (
            438_600,
            "6582301e3b0419b4237bda01e8ab816f39758794d65382e92c6d28695fb8bd27",
        ),
        "lib/libggml-base.so.0.12.0": (
            854_184,
            "5597fc69a78569a5adb317284440e1e876ab42e77c25264a6802c79d1f67a1ea",
        ),
        "lib/libggml-cpu.so.0.12.0": (
            1_004_200,
            "dfea9c8815581fed4988aaa3679262a8e16c5f52c94d308d4d89e7bcfbeae447",
        ),
        "lib/libggml.so.0.12.0": (
            55_384,
            "ec2868b376a5690bca0a8d34f6207caa5fda8c6c66f39ff69d0f68d01a1c2d0e",
        ),
        "lib/libnemo_speech_asr.so": (
            2_808_200,
            "429a3cc123a4c8d320ef05039378fabf54845d2f79084154b1a304ec89847c49",
        ),
        "share/licenses/nemo-speech/LICENSE": (
            12_238,
            "eaaca34b26b27c7be5a5099a0b9ddf9913f2db0aa96f6d5854435f2916d6fdc3",
        ),
        "share/licenses/nemo-speech/NOTICE": (
            233,
            "d5ea773d67035e676503579ecf7d5836a124649d7fe99d59ec3c50cd101e1a80",
        ),
        "share/licenses/nemo-speech/THIRD_PARTY_NOTICES.md": (
            7_679,
            "839016ca9e42f2d9a58f69c52b0c257f3c4f44054a65221a6476b1cac2dcb2a6",
        ),
    },
}

INSTALL_MANIFEST_SCHEMA = 1
ProgressCallback = Callable[[ModelDownloadProgress], None]
_INTEGRITY_CACHE: dict[tuple[object, ...], str] = {}
_INTEGRITY_CACHE_LOCK = threading.Lock()
_INTEGRITY_CACHE_LIMIT = 128


class ParakeetInstallError(RuntimeError):
    pass


class ParakeetRuntimeUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ParakeetRuntime:
    executable: Path
    model_path: Path
    model_revision: str = PARAKEET_REVISION
    model_sha256: str = PARAKEET_MODEL_SHA256
    runtime_version: str = NEMO_SPEECH_RUNTIME_VERSION
    runtime_source_revision: str = NEMO_SPEECH_SOURCE_REVISION
    runtime_backend: str = PARAKEET_BACKEND
    runtime_device: str = NEMO_SPEECH_DEVICE

    def to_dict(self) -> dict[str, str]:
        value = asdict(self)
        value["executable"] = str(self.executable)
        value["model_path"] = str(self.model_path)
        return value


def parakeet_install_root() -> Path:
    """Return the versioned managed location without creating it."""
    return (
        data_dir()
        / "models"
        / "asr"
        / f"parakeet-tdt-0.6b-v3-q8-{PARAKEET_REVISION[:8]}"
    )


def parakeet_model_download_request(
    destination: Path,
    *,
    job_id: str | None = None,
) -> ModelDownloadRequest:
    # Settings depend on summary/transcription modules. Load them at request
    # time so importing the pinned runtime installer stays cycle-free.
    from .settings import load_model_download_settings

    settings = load_model_download_settings()
    route = (
        "direct"
        if os.environ.get("PRETTY_LISTENER_HF_DOWNLOAD_MODE", "").strip().lower()
        == "direct"
        else settings.route_mode
    )
    endpoint = (
        os.environ.get("HF_ENDPOINT")
        or os.environ.get("PRETTY_LISTENER_HF_ENDPOINT")
        or "https://huggingface.co"
    ).strip().rstrip("/") or "https://huggingface.co"
    return ModelDownloadRequest(
        job_id=job_id or uuid.uuid4().hex,
        model_kind=PARAKEET_MODEL_ID,
        repo_id=PARAKEET_REPO_ID,
        destination=str(destination),
        filenames=(PARAKEET_MODEL_FILENAME,),
        required_files=(PARAKEET_MODEL_FILENAME,),
        revision=PARAKEET_REVISION,
        route_policy=route,
        profile=settings.profile,
        endpoint=endpoint,
        expected_sha256=PARAKEET_MODEL_SHA256,
        expected_size_bytes=PARAKEET_MODEL_SIZE,
        probe_filename=PARAKEET_MODEL_FILENAME,
    )


def install_parakeet_runtime(
    *,
    runtime_prefix: Path | None = None,
    source_checkout: Path | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: Any | None = None,
) -> ParakeetRuntime:
    """Install the pinned model and runtime as one atomic managed unit.

    Source applications build the pinned Linux/x86_64 CPU runtime when no
    prefix is supplied.  Frozen applications may only use a release-time
    registered runtime bundle; they never execute a compiler or a binary found
    through PATH.  ``runtime_prefix`` is intended for release engineering and
    local development and is accepted only when its executable hash is pinned.
    """
    if runtime_prefix is not None and source_checkout is not None:
        raise ParakeetInstallError(
            "runtime_prefix and source_checkout are mutually exclusive"
        )
    target = parakeet_install_root()
    existing = verify_parakeet_install(target)
    if existing.get("ready"):
        return _runtime_from_report(existing)

    target.parent.mkdir(parents=True, exist_ok=True)
    lock = _acquire_install_lock(
        target,
        progress=progress,
        cancel_event=cancel_event,
    )
    existing = verify_parakeet_install(target)
    if existing.get("ready"):
        _release_install_lock(lock)
        return _runtime_from_report(existing)
    staging = target.parent / f".{target.name}.staging-{uuid.uuid4().hex}"
    try:
        staging.mkdir(parents=True)
    except Exception:
        _release_install_lock(lock)
        raise
    backup: Path | None = None
    try:
        runtime_mode, runtime_root, runtime_files = _stage_runtime(
            staging,
            runtime_prefix=runtime_prefix,
            source_checkout=source_checkout,
            cancel_event=cancel_event,
        )
        model_path = staging / PARAKEET_MODEL_FILENAME
        existing_model = target / PARAKEET_MODEL_FILENAME
        if _model_file_is_valid(existing_model):
            _copy_or_link(existing_model, model_path)
        else:
            # Staging is intentionally disposable; download blocks and Hub/Xet
            # metadata must survive cancellation or a failed runtime install.
            # The existing install lock also serializes access to this cache.
            download_cache = target.parent / ".downloads" / target.name
            download_cache.mkdir(parents=True, exist_ok=True)
            _download_parakeet_model(
                parakeet_model_download_request(download_cache),
                progress=progress,
                cancel_event=cancel_event,
            )
            cached_model = download_cache / PARAKEET_MODEL_FILENAME
            _verify_model_file(cached_model)
            _check_cancel(cancel_event)
            _copy_or_link(cached_model, model_path)
        _verify_model_file(model_path)
        runtime_executable = _runtime_executable(runtime_root)
        _verify_runtime_version(runtime_executable)
        manifest = {
            "schema_version": INSTALL_MANIFEST_SCHEMA,
            "installed_at": time.time(),
            "target": _platform_target(),
            "model": {
                "id": PARAKEET_MODEL_ID,
                "backend": PARAKEET_BACKEND,
                "repo_id": PARAKEET_REPO_ID,
                "revision": PARAKEET_REVISION,
                "filename": PARAKEET_MODEL_FILENAME,
                "size": PARAKEET_MODEL_SIZE,
                "sha256": PARAKEET_MODEL_SHA256,
                "license": PARAKEET_MODEL_LICENSE,
            },
            "runtime": {
                "mode": runtime_mode,
                "version": NEMO_SPEECH_RUNTIME_VERSION,
                "source_url": NEMO_SPEECH_SOURCE_URL,
                "source_revision": NEMO_SPEECH_SOURCE_REVISION,
                "backend": PARAKEET_BACKEND,
                "device": NEMO_SPEECH_DEVICE,
                "files": runtime_files,
            },
        }
        (staging / "install-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        staged_report = verify_parakeet_install(staging)
        if not staged_report.get("ready"):
            raise ParakeetInstallError(
                "Parakeet staging installation did not pass verification: "
                + "; ".join(
                    str(reason) for reason in staged_report.get("reasons", ())
                )
            )
        _check_cancel(cancel_event)
        if target.exists():
            backup = target.parent / f"{target.name}.invalid-{int(time.time())}"
            if backup.exists():
                backup = target.parent / (
                    f"{target.name}.invalid-{int(time.time())}-{uuid.uuid4().hex[:8]}"
                )
            os.replace(target, backup)
        try:
            os.replace(staging, target)
        except Exception:
            if backup is not None and backup.exists() and not target.exists():
                os.replace(backup, target)
            raise
        _clear_integrity_cache()
        report = verify_parakeet_install(target)
        if not report.get("ready"):
            failed = target.parent / (
                f"{target.name}.failed-{int(time.time())}-{uuid.uuid4().hex[:8]}"
            )
            os.replace(target, failed)
            if backup is not None and backup.exists():
                os.replace(backup, target)
            raise ParakeetInstallError(
                "Parakeet installation did not pass final verification: "
                + "; ".join(str(reason) for reason in report.get("reasons", ()))
            )
        return _runtime_from_report(report)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        _release_install_lock(lock)


def _download_parakeet_model(
    request: ModelDownloadRequest,
    *,
    progress: ProgressCallback | None,
    cancel_event: Any | None,
) -> ModelDownloadResult:
    # The installer runs in a GUI background thread. Hub/Xet calls can block
    # without checking cancellation, so use the shared process service and its
    # stall fallback/forced cancellation instead of calling the Hub in-thread.
    service = ModelDownloadService()
    try:
        _check_cancel(cancel_event)
        service.start(request)
        while True:
            _check_cancel(cancel_event)
            for event in service.poll_events():
                _check_cancel(cancel_event)
                if isinstance(event, ModelDownloadProgress):
                    if progress is not None:
                        progress(event)
                elif isinstance(event, ModelDownloadResult):
                    return event
                elif isinstance(event, Exception):
                    raise event
            _check_cancel(cancel_event)
            if not service.busy:
                raise ParakeetInstallError("Parakeet download ended without a result")
            wait = getattr(cancel_event, "wait", None)
            if callable(wait):
                wait(0.05)
            else:
                time.sleep(0.05)
    finally:
        service.close()


def verify_parakeet_install(root: Path | None = None) -> dict[str, object]:
    target = (root or parakeet_install_root()).expanduser().resolve()
    manifest_path = target / "install-manifest.json"
    reasons: list[str] = []
    manifest: dict[str, object] = {}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            manifest = raw
        else:
            reasons.append("install manifest is not an object")
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        reasons.append("install manifest is missing or invalid")

    model_path = target / PARAKEET_MODEL_FILENAME
    if manifest:
        if manifest.get("schema_version") != INSTALL_MANIFEST_SCHEMA:
            reasons.append("install manifest schema is unsupported")
        if manifest.get("target") != _platform_target():
            reasons.append("runtime target does not match this platform")
        model = manifest.get("model")
        if not isinstance(model, dict):
            reasons.append("model manifest is missing")
        else:
            expected_model = {
                "id": PARAKEET_MODEL_ID,
                "backend": PARAKEET_BACKEND,
                "repo_id": PARAKEET_REPO_ID,
                "revision": PARAKEET_REVISION,
                "filename": PARAKEET_MODEL_FILENAME,
                "size": PARAKEET_MODEL_SIZE,
                "sha256": PARAKEET_MODEL_SHA256,
                "license": PARAKEET_MODEL_LICENSE,
            }
            if any(model.get(key) != value for key, value in expected_model.items()):
                reasons.append("model manifest does not match the pinned model")
        runtime = manifest.get("runtime")
        if not isinstance(runtime, dict):
            reasons.append("runtime manifest is missing")
        else:
            if runtime.get("mode") not in {"managed", "bundled"}:
                reasons.append("runtime mode is unsupported")
            if runtime.get("version") != NEMO_SPEECH_RUNTIME_VERSION:
                reasons.append("runtime version does not match")
            if runtime.get("source_url") != NEMO_SPEECH_SOURCE_URL:
                reasons.append("runtime source repository does not match")
            if runtime.get("source_revision") != NEMO_SPEECH_SOURCE_REVISION:
                reasons.append("runtime source revision does not match")
            if runtime.get("backend") != PARAKEET_BACKEND:
                reasons.append("runtime backend does not match")
            if runtime.get("device") != NEMO_SPEECH_DEVICE:
                reasons.append("runtime device does not match")

    if not reasons:
        try:
            _verify_model_file(model_path)
        except ParakeetInstallError as exc:
            reasons.append(str(exc))

    runtime_root: Path | None = None
    if manifest and isinstance(manifest.get("runtime"), dict):
        runtime_manifest = manifest["runtime"]
        runtime_root = (
            target / "runtime"
            if runtime_manifest.get("mode") == "managed"
            else _bundled_runtime_root()
        )
        if not reasons:
            try:
                files = runtime_manifest.get("files")
                if not isinstance(files, dict) or not files:
                    raise ParakeetInstallError("runtime file manifest is missing")
                _verify_file_manifest(runtime_root, files)
                _verify_runtime_version(_runtime_executable(runtime_root))
            except ParakeetInstallError as exc:
                reasons.append(str(exc))

    executable = _runtime_executable(runtime_root) if runtime_root is not None else None
    return {
        "ready": not reasons,
        "root": str(target),
        "model_path": str(model_path),
        "model_revision": PARAKEET_REVISION,
        "model_sha256": PARAKEET_MODEL_SHA256,
        "runtime_executable": str(executable) if executable is not None else None,
        "runtime_version": NEMO_SPEECH_RUNTIME_VERSION,
        "runtime_source_revision": NEMO_SPEECH_SOURCE_REVISION,
        "runtime_backend": PARAKEET_BACKEND,
        "runtime_device": NEMO_SPEECH_DEVICE,
        "reasons": reasons,
        "manifest": manifest,
    }


def resolve_parakeet_runtime() -> ParakeetRuntime:
    configured_binary = os.environ.get(
        "PRETTY_LISTENER_PARAKEET_BINARY", ""
    ).strip()
    configured_model = os.environ.get(
        "PRETTY_LISTENER_PARAKEET_MODEL_PATH", ""
    ).strip()
    if bool(configured_binary) != bool(configured_model):
        raise ParakeetRuntimeUnavailable(
            "Set PRETTY_LISTENER_PARAKEET_BINARY and "
            "PRETTY_LISTENER_PARAKEET_MODEL_PATH together."
        )
    if configured_binary and configured_model:
        if is_frozen():
            raise ParakeetRuntimeUnavailable(
                "Parakeet environment overrides are disabled in packaged builds."
            )
        executable = Path(configured_binary).expanduser().resolve()
        model_path = Path(configured_model).expanduser().resolve()
        try:
            runtime_root = executable.parent.parent
            expected_executable = _runtime_executable(runtime_root).resolve()
            if executable != expected_executable:
                raise ParakeetInstallError(
                    "External Parakeet executable is not in a runtime bin directory"
                )
            _verify_adoptable_runtime(runtime_root)
            _verify_model_file(model_path)
        except ParakeetInstallError as exc:
            raise ParakeetRuntimeUnavailable(
                f"External Parakeet runtime is invalid: {exc}"
            ) from exc
        return ParakeetRuntime(
            executable=executable,
            model_path=model_path,
        )

    report = verify_parakeet_install()
    if not report.get("ready"):
        reasons = report.get("reasons") or ["integrity verification failed"]
        raise ParakeetRuntimeUnavailable(
            "Parakeet is not installed or is invalid. Run "
            "`pretty-listener --install-parakeet` and retry: "
            + "; ".join(str(reason) for reason in reasons)
        )
    return _runtime_from_report(report)


def _runtime_from_report(report: dict[str, object]) -> ParakeetRuntime:
    executable = report.get("runtime_executable")
    model_path = report.get("model_path")
    if not report.get("ready") or not executable or not model_path:
        raise ParakeetRuntimeUnavailable("Parakeet verification report is not ready")
    return ParakeetRuntime(
        executable=Path(str(executable)),
        model_path=Path(str(model_path)),
        model_revision=str(report.get("model_revision") or PARAKEET_REVISION),
        model_sha256=str(report.get("model_sha256") or PARAKEET_MODEL_SHA256),
        runtime_version=str(
            report.get("runtime_version") or NEMO_SPEECH_RUNTIME_VERSION
        ),
        runtime_source_revision=str(
            report.get("runtime_source_revision") or NEMO_SPEECH_SOURCE_REVISION
        ),
        runtime_backend=str(report.get("runtime_backend") or PARAKEET_BACKEND),
        runtime_device=str(report.get("runtime_device") or NEMO_SPEECH_DEVICE),
    )


def _stage_runtime(
    staging: Path,
    *,
    runtime_prefix: Path | None,
    source_checkout: Path | None,
    cancel_event: Any | None = None,
) -> tuple[str, Path, dict[str, dict[str, object]]]:
    _check_cancel(cancel_event)
    if runtime_prefix is not None:
        source = runtime_prefix.expanduser().resolve()
        destination = staging / "runtime"
        _copy_adoptable_runtime(source, destination)
        files = _hash_tree(destination)
        return "managed", destination, files

    if is_frozen():
        bundled = _bundled_runtime_root()
        files = _verify_bundled_runtime(bundled)
        return "bundled", bundled, files

    _validate_source_build_platform()
    destination = staging / "runtime"
    _build_source_runtime(destination, source_checkout, cancel_event=cancel_event)
    _verify_runtime_version(_runtime_executable(destination))
    files = _hash_tree(destination)
    return "managed", destination, files


def _build_source_runtime(
    destination: Path,
    source_checkout: Path | None,
    *,
    cancel_event: Any | None = None,
) -> None:
    for command in ("git", "cmake", "ninja", "bash", "cc", "c++", "install"):
        if shutil.which(command) is None:
            raise ParakeetInstallError(
                f"Cannot build the pinned NeMo-Speech.cpp runtime: {command} is missing"
            )
    _verify_cmake_version()
    _verify_linux_compiler_version()
    source = destination.parent / ".nemo-speech-source"
    origin = (
        str(source_checkout.expanduser().resolve())
        if source_checkout is not None
        else NEMO_SPEECH_SOURCE_URL
    )
    _check_cancel(cancel_event)
    _run(["git", "init", str(source)], cancel_event=cancel_event)
    _run(
        ["git", "-C", str(source), "remote", "add", "origin", origin],
        cancel_event=cancel_event,
    )
    _run(
        [
            "git",
            "-C",
            str(source),
            "fetch",
            "--depth",
            "1",
            "origin",
            NEMO_SPEECH_SOURCE_REVISION,
        ],
        cancel_event=cancel_event,
    )
    _run(
        ["git", "-C", str(source), "checkout", "--detach", "FETCH_HEAD"],
        cancel_event=cancel_event,
    )
    head = _run_capture(["git", "-C", str(source), "rev-parse", "HEAD"]).strip()
    if head != NEMO_SPEECH_SOURCE_REVISION:
        raise ParakeetInstallError("NeMo-Speech.cpp checkout revision does not match")
    _run(
        [
            "git",
            "-C",
            str(source),
            "submodule",
            "update",
            "--init",
            "--depth",
            "1",
            "ggml",
        ],
        cancel_event=cancel_event,
    )
    ggml_head = _run_capture(
        ["git", "-C", str(source / "ggml"), "rev-parse", "HEAD"]
    ).strip()
    if ggml_head != NEMO_SPEECH_GGML_REVISION:
        raise ParakeetInstallError("Pinned ggml submodule revision does not match")

    dependency_prefix = destination.parent / ".nemo-speech-dependencies"
    sentencepiece_work = destination.parent / ".sentencepiece-build"
    dependency_environment = os.environ.copy()
    dependency_environment["PREFIX"] = str(dependency_prefix / "sentencepiece")
    _run(
        [
            "bash",
            "scripts/build_sentencepiece_static.sh",
            str(sentencepiece_work),
        ],
        cwd=source,
        env=dependency_environment,
        cancel_event=cancel_event,
    )
    _run(
        [
            "bash",
            "scripts/configure.sh",
            "cpu-asr",
            f"-DNEMO_SPEECH_DEPENDENCY_PREFIX={dependency_prefix}",
        ],
        cwd=source,
        cancel_event=cancel_event,
    )
    _run(
        ["cmake", "--build", "--preset", "cpu-asr"],
        cwd=source,
        cancel_event=cancel_event,
    )
    _run(
        [
            "cmake",
            "--install",
            "build/cpu-asr",
            "--prefix",
            str(destination),
        ],
        cwd=source,
        cancel_event=cancel_event,
    )
    shutil.rmtree(dependency_prefix, ignore_errors=True)
    shutil.rmtree(sentencepiece_work, ignore_errors=True)
    shutil.rmtree(source, ignore_errors=True)


def _copy_adoptable_runtime(source: Path, destination: Path) -> None:
    expected_files = _verify_adoptable_runtime(source)
    # Only the reviewed runtime closure is adopted. Extra files in the supplied
    # prefix are deliberately ignored.
    for relative in expected_files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)
    if _platform_target() == "linux-x64-cpu":
        for link_name, link_target in {
            "lib/libggml-base.so.0": "libggml-base.so.0.12.0",
            "lib/libggml-cpu.so.0": "libggml-cpu.so.0.12.0",
            "lib/libggml.so.0": "libggml.so.0.12.0",
        }.items():
            os.symlink(link_target, destination / link_name)
    _verify_runtime_version(_runtime_executable(destination))


def _verify_adoptable_runtime(
    source: Path,
) -> dict[str, tuple[int, str]]:
    expected_files = PINNED_ADOPTABLE_RUNTIME_FILES.get(_platform_target())
    if expected_files is None:
        raise ParakeetInstallError(
            "No pinned prebuilt NeMo-Speech.cpp runtime is registered for "
            f"{_platform_target()}; build it from the pinned source revision instead"
        )
    for relative, (expected_size, expected_sha) in expected_files.items():
        path = source / relative
        if (
            not path.is_file()
            or path.stat().st_size != expected_size
            or _verified_sha256(path, expected_sha) != expected_sha
        ):
            raise ParakeetInstallError(
                f"Supplied NeMo-Speech.cpp runtime file is not pinned: {relative}"
            )
    _verify_runtime_version(_runtime_executable(source))
    return expected_files


def _verify_bundled_runtime(root: Path) -> dict[str, dict[str, object]]:
    manifest_path = root / "bundle-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError) as exc:
        raise ParakeetInstallError(
            "This packaged application has no verified Parakeet runtime for "
            f"{_platform_target()}. Install a release built for this OS/architecture."
        ) from exc
    expected = {
        "schema_version": 1,
        "target": _platform_target(),
        "runtime_version": NEMO_SPEECH_RUNTIME_VERSION,
        "runtime_source_revision": NEMO_SPEECH_SOURCE_REVISION,
        "runtime_backend": PARAKEET_BACKEND,
        "runtime_device": NEMO_SPEECH_DEVICE,
    }
    if not isinstance(manifest, dict) or any(
        manifest.get(key) != value for key, value in expected.items()
    ):
        raise ParakeetInstallError("Bundled Parakeet runtime manifest does not match")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ParakeetInstallError("Bundled Parakeet runtime file hashes are missing")
    _verify_file_manifest(root, files)
    _verify_runtime_version(_runtime_executable(root))
    return files


def _bundled_runtime_root() -> Path:
    return resource_path("parakeet-runtime", _platform_target())


def _runtime_executable(root: Path) -> Path:
    name = "nemo-speech.exe" if sys.platform.startswith("win") else "nemo-speech"
    return root / "bin" / name


def _verify_runtime_version(executable: Path) -> None:
    if not executable.is_file():
        raise ParakeetInstallError(f"NeMo-Speech.cpp executable is missing: {executable}")
    try:
        environment = os.environ.copy()
        environment.pop("LD_PRELOAD", None)
        environment.pop("DYLD_INSERT_LIBRARIES", None)
        runtime_lib = executable.parent.parent / "lib"
        if sys.platform.startswith("linux"):
            environment["LD_LIBRARY_PATH"] = str(runtime_lib)
        elif sys.platform == "darwin":
            environment["DYLD_LIBRARY_PATH"] = str(runtime_lib)
        elif sys.platform.startswith("win"):
            environment["PATH"] = os.pathsep.join(
                (
                    str(executable.parent),
                    str(runtime_lib),
                    environment.get("PATH", ""),
                )
            )
        completed = subprocess.run(
            [str(executable), "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=20,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ParakeetInstallError(
            f"Could not execute NeMo-Speech.cpp runtime: {type(exc).__name__}"
        ) from exc
    lines = [
        line.strip()
        for line in (completed.stdout + "\n" + completed.stderr).splitlines()
        if line.strip()
    ]
    expected = f"nemo-speech {NEMO_SPEECH_RUNTIME_VERSION}"
    if completed.returncode != 0 or lines != [expected]:
        raise ParakeetInstallError(
            "NeMo-Speech.cpp runtime version does not match the pinned version"
        )


def _verify_model_file(path: Path) -> None:
    if not path.is_file():
        raise ParakeetInstallError(f"Parakeet model file is missing: {path}")
    if path.stat().st_size != PARAKEET_MODEL_SIZE:
        raise ParakeetInstallError("Parakeet model size does not match")
    if _verified_sha256(path, PARAKEET_MODEL_SHA256) != PARAKEET_MODEL_SHA256:
        raise ParakeetInstallError("Parakeet model SHA-256 does not match")


def _model_file_is_valid(path: Path) -> bool:
    try:
        _verify_model_file(path)
    except ParakeetInstallError:
        return False
    return True


def _verify_file_manifest(
    root: Path,
    files: dict[object, object],
) -> None:
    root = root.resolve()
    for raw_relative, raw_info in files.items():
        relative = str(raw_relative)
        path = (root / relative).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ParakeetInstallError(
                f"Runtime manifest path escapes its root: {relative}"
            ) from exc
        if not isinstance(raw_info, dict):
            raise ParakeetInstallError(f"Runtime manifest entry is invalid: {relative}")
        if not path.is_file():
            raise ParakeetInstallError(f"Runtime file is missing: {relative}")
        expected_size = raw_info.get("size")
        expected_sha = raw_info.get("sha256")
        if (
            path.stat().st_size != expected_size
            or _verified_sha256(path, str(expected_sha)) != expected_sha
        ):
            raise ParakeetInstallError(
                f"Runtime file failed integrity verification: {relative}"
            )


def _hash_tree(root: Path) -> dict[str, dict[str, object]]:
    return {
        path.relative_to(root).as_posix(): {
            "size": path.stat().st_size,
            "sha256": _sha256(path),
        }
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _copy_or_link(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verified_sha256(path: Path, expected_sha256: str) -> str:
    stat = path.stat()
    cache_key = (
        str(path.resolve()),
        int(getattr(stat, "st_dev", 0)),
        int(getattr(stat, "st_ino", 0)),
        stat.st_size,
        stat.st_mtime_ns,
        int(getattr(stat, "st_ctime_ns", 0)),
        expected_sha256,
    )
    with _INTEGRITY_CACHE_LOCK:
        cached = _INTEGRITY_CACHE.get(cache_key)
    if cached is not None:
        return cached
    actual = _sha256(path)
    with _INTEGRITY_CACHE_LOCK:
        if len(_INTEGRITY_CACHE) >= _INTEGRITY_CACHE_LIMIT:
            _INTEGRITY_CACHE.clear()
        _INTEGRITY_CACHE[cache_key] = actual
    return actual


def _clear_integrity_cache() -> None:
    with _INTEGRITY_CACHE_LOCK:
        _INTEGRITY_CACHE.clear()


def _platform_target() -> str:
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        architecture = "x64"
    elif machine in {"arm64", "aarch64"}:
        architecture = "arm64"
    else:
        architecture = machine or "unknown"
    if sys.platform.startswith("linux"):
        os_name = "linux"
    elif sys.platform.startswith("win"):
        os_name = "windows"
    elif sys.platform == "darwin":
        os_name = "macos"
    else:
        os_name = sys.platform
    return f"{os_name}-{architecture}-{NEMO_SPEECH_DEVICE}"


def _validate_source_build_platform() -> None:
    target = _platform_target()
    if target != "linux-x64-cpu":
        raise ParakeetInstallError(
            "Automatic pinned NeMo-Speech.cpp source builds are currently validated "
            "only for Linux x86_64 CPU. This platform requires a release-time "
            f"verified runtime bundle; detected {target}."
        )


def _acquire_install_lock(
    target: Path,
    *,
    progress: ProgressCallback | None,
    cancel_event: Any | None,
    timeout_seconds: float = 4 * 60 * 60,
) -> tuple[Path, str]:
    lock_path = target.parent / f".{target.name}.install-lock"
    token = uuid.uuid4().hex
    started = time.monotonic()
    notified = False
    while True:
        _check_cancel(cancel_event)
        try:
            lock_path.mkdir()
        except FileExistsError:
            _recover_stale_install_lock(lock_path)
            if progress is not None and not notified:
                progress(
                    ModelDownloadProgress(
                        job_id=f"parakeet-install-{token}",
                        model_kind=PARAKEET_MODEL_ID,
                        stage="waiting",
                        downloaded_bytes=None,
                        total_bytes=None,
                        detail="Another Parakeet installation is already running",
                        updated_at=time.time(),
                    )
                )
                notified = True
            if time.monotonic() - started >= timeout_seconds:
                raise ParakeetInstallError(
                    "Timed out waiting for another Parakeet installation"
                )
            time.sleep(0.25)
            continue
        owner = {
            "schema_version": 1,
            "token": token,
            "pid": os.getpid(),
            "host": platform.node(),
            "created_at": time.time(),
        }
        try:
            (lock_path / "owner.json").write_text(
                json.dumps(owner, sort_keys=True), encoding="utf-8"
            )
        except Exception:
            try:
                lock_path.rmdir()
            except OSError:
                pass
            raise
        return lock_path, token


def _recover_stale_install_lock(lock_path: Path) -> None:
    try:
        age = time.time() - lock_path.stat().st_mtime
    except OSError:
        return
    owner: dict[str, object] = {}
    try:
        raw = json.loads((lock_path / "owner.json").read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            owner = raw
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        pass
    stale = age > 24 * 60 * 60
    if owner.get("host") == platform.node():
        try:
            pid = int(owner.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid > 0 and not _process_exists(pid):
            stale = True
    # Give a process that has just created the directory time to publish its
    # owner record before treating an empty lock as abandoned.
    if not owner and age <= 60:
        stale = False
    if not stale:
        return
    stale_path = lock_path.with_name(
        f"{lock_path.name}.stale-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    )
    try:
        os.replace(lock_path, stale_path)
    except OSError:
        pass


def _release_install_lock(lock: tuple[Path, str]) -> None:
    lock_path, token = lock
    owner_path = lock_path / "owner.json"
    try:
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return
    if not isinstance(owner, dict) or owner.get("token") != token:
        return
    try:
        owner_path.unlink()
        lock_path.rmdir()
    except OSError:
        pass


def _process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, PermissionError):
        return True
    return True


def _verify_cmake_version() -> None:
    output = _run_capture(["cmake", "--version"])
    match = re.search(r"cmake version (\d+)\.(\d+)", output)
    if match is None or (int(match.group(1)), int(match.group(2))) < (3, 26):
        raise ParakeetInstallError("CMake 3.26 or newer is required")


def _verify_linux_compiler_version() -> None:
    output = _run_capture(["c++", "-dumpfullversion", "-dumpversion"]).strip()
    match = re.match(r"(\d+)", output)
    if match is None or int(match.group(1)) < 13:
        raise ParakeetInstallError(
            f"GCC/G++ 13 or newer is required; found {output or 'unknown'}"
        )


def _run(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    cancel_event: Any | None = None,
    timeout_seconds: float = 2 * 60 * 60,
) -> None:
    _check_cancel(cancel_event)
    process_options: dict[str, object] = {}
    if sys.platform.startswith("win"):
        process_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        process_options["start_new_session"] = True
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        **process_options,
    )
    started = time.monotonic()
    while True:
        try:
            output, _ = process.communicate(timeout=0.25)
        except subprocess.TimeoutExpired:
            cancelled = cancel_event is not None and cancel_event.is_set()
            timed_out = time.monotonic() - started >= timeout_seconds
            if not cancelled and not timed_out:
                continue
            _terminate_process_tree(process)
            if cancelled:
                raise DownloadCancelled("Parakeet installation was cancelled")
            raise ParakeetInstallError(
                f"Pinned NeMo-Speech.cpp build command timed out: {command[0]}"
            )
        break
    if process.returncode != 0:
        output = _redact_process_output(output or "").strip()[-2000:]
        raise ParakeetInstallError(
            f"Pinned NeMo-Speech.cpp build command failed ({command[0]}): {output}"
        )


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if sys.platform.startswith("win"):
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            pass
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()


def _run_capture(command: list[str]) -> str:
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ParakeetInstallError(
            f"Could not run {command[0]}: {type(exc).__name__}"
        ) from exc
    if completed.returncode != 0:
        raise ParakeetInstallError(f"Command failed: {command[0]}")
    return completed.stdout


def _check_cancel(cancel_event: Any | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("Parakeet installation was cancelled")


def _redact_process_output(value: str) -> str:
    value = re.sub(
        r"((?:https?|socks(?:4|5|5h)?)://)([^/@\s]+)@",
        r"\1***@",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"\bhf_[A-Za-z0-9]{10,}\b", "hf_***", value)
    value = re.sub(
        r"(?i)(authorization\s*:\s*bearer\s+)[^\s]+", r"\1***", value
    )
    return value
