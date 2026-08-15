from __future__ import annotations

import hashlib
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

from .community_diarization import (
    COMMUNITY_REPO_ID,
    COMMUNITY_REVISION,
    COMMUNITY_RUNTIME_VERSION,
    community_install_root,
    community_worker_script,
)

PYANNOTE_AUDIO_VERSION = "4.0.7"
TORCH_VERSION = "2.8.0" if sys.platform == "darwin" else "2.8.0+cpu"
TORCHAUDIO_VERSION = "2.8.0" if sys.platform == "darwin" else "2.8.0+cpu"
TORCHCODEC_VERSION = "0.7.0"
TORCH_CPU_INDEX = "https://download.pytorch.org/whl/cpu"

EXPECTED_MODEL_FILES = {
    "embedding/pytorch_model.bin": (
        26_646_242,
        "6f10ff60898a1d185fa22e1d11e0bfa8a92efec811f11bca48cb8cafebefd929",
    ),
    "segmentation/pytorch_model.bin": (
        5_906_507,
        "7ad24338d844fb95985486eb1a464e32d229f6d7a03c9abe60f978bacf3f816e",
    ),
    "plda/plda.npz": (
        133_852,
        "9b77bcd840692710dd3496f62ecfeed8d8e5f002fd991b785079b244eab7d255",
    ),
    "plda/xvec_transform.npz": (
        134_376,
        "325f1ce8e48f7e55e9c8aa47e05d2766b7c48c4b25b8de8dd751e7a4cc5fbe8f",
    ),
}


class CommunityInstallError(RuntimeError):
    pass


def install_community_runtime() -> dict[str, object]:
    _validate_supported_platform()
    target = community_install_root()
    verified = verify_community_install(target)
    if verified.get("ready"):
        return verified
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.parent / f".{target.name}.staging-{uuid.uuid4().hex}"
    staging.mkdir(parents=True)
    backup: Path | None = None
    try:
        runtime_dir = staging / "runtime"
        model_dir = staging / "model"
        try:
            from huggingface_hub import HfApi, snapshot_download

            HfApi().whoami(token=True)
        except Exception as exc:
            raise CommunityInstallError(
                "Could not access gated Community-1 weights. Accept the model "
                "conditions and run `hf auth login`, then retry. "
                f"Error type: {type(exc).__name__}."
            ) from exc
        installer_python = _installer_python()
        try:
            snapshot_download(
                repo_id=COMMUNITY_REPO_ID,
                revision=COMMUNITY_REVISION,
                local_dir=model_dir,
                token=True,
            )
        except Exception as exc:
            raise CommunityInstallError(
                "Could not download gated Community-1 weights. Accept the model "
                "conditions and run `hf auth login`, then retry. "
                f"Error type: {type(exc).__name__}."
            ) from exc
        _verify_expected_model_files(model_dir)
        _run([str(installer_python), "-m", "venv", str(runtime_dir)])
        runtime_python = _runtime_python(runtime_dir)
        torch_index_args = (
            []
            if sys.platform == "darwin"
            else ["--index-url", TORCH_CPU_INDEX]
        )
        _run(
            [
                str(runtime_python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                *torch_index_args,
                f"torch=={TORCH_VERSION}",
                f"torchaudio=={TORCHAUDIO_VERSION}",
            ]
        )
        _run(
            [
                str(runtime_python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                f"pyannote.audio=={PYANNOTE_AUDIO_VERSION}",
                f"torchcodec=={TORCHCODEC_VERSION}",
            ]
        )
        package_versions = _runtime_package_versions(runtime_python)
        _verify_offline_pipeline_load(runtime_python, model_dir)
        manifest = {
            "schema_version": 1,
            "runtime_version": COMMUNITY_RUNTIME_VERSION,
            "repo_id": COMMUNITY_REPO_ID,
            "model_revision": COMMUNITY_REVISION,
            "model_license": "CC-BY-4.0",
            "installed_at": time.time(),
            "python": package_versions.pop("python"),
            "packages": package_versions,
            "files": _hash_tree(model_dir),
        }
        (staging / "install-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if target.exists():
            backup = target.parent / f"{target.name}.invalid-{int(time.time())}"
            os.replace(target, backup)
        try:
            os.replace(staging, target)
        except Exception:
            if backup is not None and backup.exists() and not target.exists():
                os.replace(backup, target)
            raise
        return verify_community_install(target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def verify_community_install(root: Path | None = None) -> dict[str, object]:
    target = root or community_install_root()
    manifest_path = target / "install-manifest.json"
    model_dir = target / "model"
    runtime_python = _runtime_python(target / "runtime")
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
    if not runtime_python.is_file():
        reasons.append("isolated Python runtime is missing")
    if not (model_dir / "config.yaml").is_file():
        reasons.append("Community-1 model config is missing")
    if manifest:
        if manifest.get("schema_version") != 1:
            reasons.append("install manifest schema is unsupported")
        if manifest.get("runtime_version") != COMMUNITY_RUNTIME_VERSION:
            reasons.append("runtime version does not match")
        if manifest.get("repo_id") != COMMUNITY_REPO_ID:
            reasons.append("model repository does not match")
        if manifest.get("model_revision") != COMMUNITY_REVISION:
            reasons.append("model revision does not match the pinned revision")
    if not reasons:
        try:
            _verify_expected_model_files(model_dir)
        except CommunityInstallError as exc:
            reasons.append(str(exc))
    expected_packages = {
        "pyannote.audio": PYANNOTE_AUDIO_VERSION,
        "torch": TORCH_VERSION,
        "torchaudio": TORCHAUDIO_VERSION,
        "torchcodec": TORCHCODEC_VERSION,
    }
    if not reasons:
        manifest_packages = manifest.get("packages")
        if not isinstance(manifest_packages, dict) or any(
            str(manifest_packages.get(name)) != version
            for name, version in expected_packages.items()
        ):
            reasons.append("runtime package versions do not match the lock")
        else:
            try:
                installed_packages = _runtime_package_versions(runtime_python)
            except (CommunityInstallError, json.JSONDecodeError):
                reasons.append("installed runtime packages could not be verified")
            else:
                installed_packages.pop("python", None)
                if any(
                    installed_packages.get(name) != version
                    for name, version in expected_packages.items()
                ):
                    reasons.append("installed runtime package versions were modified")
    return {
        "ready": not reasons,
        "root": str(target),
        "model_revision": COMMUNITY_REVISION,
        "runtime_python": str(runtime_python),
        "reasons": reasons,
        "manifest": manifest,
    }


def _runtime_python(runtime_dir: Path) -> Path:
    candidates = (
        runtime_dir / "bin" / "python",
        runtime_dir / "Scripts" / "python.exe",
    )
    return next((path for path in candidates if path.is_file()), candidates[0])


def _validate_supported_platform() -> None:
    machine = platform.machine().lower()
    if sys.platform == "darwin" and machine not in {"arm64", "aarch64"}:
        raise CommunityInstallError(
            "Community-1 requires Apple Silicon on macOS because the pinned "
            "PyTorch and TorchCodec versions do not provide Intel macOS wheels."
        )


def _run(command: list[str]) -> None:
    completed = subprocess.run(command, check=False)
    if completed.returncode != 0:
        raise CommunityInstallError(
            f"Community-1 runtime command failed with exit code {completed.returncode}."
        )


def _installer_python() -> Path:
    configured = os.environ.get(
        "PRETTY_LISTENER_COMMUNITY_INSTALL_PYTHON", ""
    ).strip()
    candidates = [Path(configured).expanduser()] if configured else []
    base_executable = getattr(sys, "_base_executable", None)
    if base_executable:
        candidates.append(Path(str(base_executable)))
    candidates.append(Path(sys.executable))
    for name in ("python3.11", "python3.10", "python3", "python"):
        resolved = shutil.which(name)
        if resolved:
            candidates.append(Path(resolved))
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        completed = subprocess.run(
            [
                str(resolved),
                "-c",
                "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if completed.returncode == 0:
            return resolved
    raise CommunityInstallError(
        "Python 3.10+ with the venv module is required to install the isolated "
        "Community-1 runtime."
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_expected_model_files(model_dir: Path) -> None:
    for relative, (expected_size, expected_hash) in EXPECTED_MODEL_FILES.items():
        path = model_dir / relative
        if not path.is_file():
            raise CommunityInstallError(f"Community-1 model file is missing: {relative}")
        if path.stat().st_size != expected_size or _sha256(path) != expected_hash:
            raise CommunityInstallError(
                f"Community-1 model file failed integrity verification: {relative}"
            )


def _hash_tree(root: Path) -> dict[str, dict[str, object]]:
    return {
        path.relative_to(root).as_posix(): {
            "size": path.stat().st_size,
            "sha256": _sha256(path),
        }
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".cache" not in path.parts
    }


def _runtime_package_versions(runtime_python: Path) -> dict[str, str]:
    script = (
        "import importlib.metadata as m,json,platform;"
        "names=['pyannote.audio','torch','torchaudio','torchcodec'];"
        "print(json.dumps({'python':platform.python_version(),"
        "**{n:m.version(n) for n in names}}))"
    )
    completed = subprocess.run(
        [str(runtime_python), "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise CommunityInstallError(
            "Could not verify installed Community-1 package versions."
        )
    raw = json.loads(completed.stdout)
    return {str(key): str(value) for key, value in raw.items()}


def _verify_offline_pipeline_load(runtime_python: Path, model_dir: Path) -> None:
    worker = community_worker_script()
    if not worker.is_file():
        raise CommunityInstallError(
            f"Community-1 worker script was not found: {worker}"
        )
    environment = os.environ.copy()
    environment["PYANNOTE_METRICS_ENABLED"] = "0"
    environment["HF_HUB_OFFLINE"] = "1"
    environment["TRANSFORMERS_OFFLINE"] = "1"
    completed = subprocess.run(
        [
            str(runtime_python),
            str(worker),
            "--model",
            str(model_dir),
            "--revision",
            COMMUNITY_REVISION,
            "--device",
            "cpu",
            "--check",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
        check=False,
        timeout=300,
    )
    if completed.returncode != 0:
        raise CommunityInstallError(
            "Community-1 offline pipeline load check failed: "
            + (completed.stderr or completed.stdout).strip()[-1000:]
        )
