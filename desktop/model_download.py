from __future__ import annotations

import concurrent.futures
import fnmatch
import hashlib
import json
import multiprocessing
import os
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable, Literal
from urllib import parse

from .diagnostics import get_logger

DownloadRoute = Literal["auto", "proxy", "direct"]
DownloadProfile = Literal["maximum", "balanced", "stable"]
DownloadEngine = Literal["xet", "http"]

PROXY_ENV_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
PROFILE_CONCURRENCY = {"maximum": 8, "balanced": 4, "stable": 2}
DEFAULT_CHUNK_SIZE = 16 * 1024 * 1024
ROUTE_PROBE_BYTES = 2 * 1024 * 1024
ROUTE_CACHE_SECONDS = 30 * 60
XET_STALL_SECONDS = 120
MAX_DOWNLOAD_ATTEMPTS = 5
_SHARED_ROUTE_CACHE: dict[str, tuple[str, float]] = {}
_HF_ENVIRONMENT_LOCK = threading.RLock()
DIRECTORY_INTEGRITY_FILE = ".pretty-listener-integrity.json"


@dataclass(frozen=True)
class ModelDownloadRequest:
    job_id: str
    model_kind: str
    repo_id: str
    destination: str
    filenames: tuple[str, ...] = ()
    allow_patterns: tuple[str, ...] = ()
    required_files: tuple[str, ...] = ()
    revision: str = "main"
    route_policy: DownloadRoute = "auto"
    profile: DownloadProfile = "maximum"
    token: str | None = None
    endpoint: str = "https://huggingface.co"
    expected_sha256: str | None = None
    expected_size_bytes: int | None = None
    probe_filename: str | None = None
    repo_candidates: tuple[str, ...] = ()
    filename_regexes: tuple[str, ...] = ()
    route_hint: str | None = None

    def normalized(self) -> "ModelDownloadRequest":
        route = self.route_policy if self.route_policy in {"auto", "proxy", "direct"} else "auto"
        profile = self.profile if self.profile in PROFILE_CONCURRENCY else "maximum"
        route_hint = self.route_hint if self.route_hint in {"proxy", "direct"} else None
        try:
            expected_size = int(self.expected_size_bytes or 0) or None
        except (TypeError, ValueError):
            expected_size = None
        if expected_size is not None and expected_size < 0:
            expected_size = None
        return replace(
            self,
            job_id=self.job_id or uuid.uuid4().hex,
            destination=os.fspath(Path(self.destination)),
            route_policy=route,
            profile=profile,
            route_hint=route_hint,
            endpoint=(self.endpoint or "https://huggingface.co").rstrip("/"),
            expected_size_bytes=expected_size,
            repo_candidates=self.repo_candidates or (self.repo_id,),
        )


@dataclass(frozen=True)
class ModelDownloadProgress:
    job_id: str
    model_kind: str
    stage: str
    downloaded_bytes: int | None
    total_bytes: int | None
    speed_bps: float | None = None
    eta_seconds: float | None = None
    route: str | None = None
    engine: str | None = None
    retry_count: int = 0
    resumed_bytes: int = 0
    detail: str | None = None
    updated_at: float = 0.0

    @property
    def percent(self) -> int | None:
        if self.downloaded_bytes is None or not self.total_bytes:
            return None
        return max(0, min(100, round(self.downloaded_bytes / self.total_bytes * 100)))


@dataclass(frozen=True)
class ModelDownloadResult:
    job_id: str
    path: str
    route: str
    engine: str
    resumed: bool
    sha256: str | None = None


@dataclass(frozen=True)
class RouteProbeResult:
    route: str
    bytes_downloaded: int
    elapsed_seconds: float
    error: str | None = None

    @property
    def speed_bps(self) -> float:
        if self.error or self.elapsed_seconds <= 0:
            return 0.0
        return self.bytes_downloaded / self.elapsed_seconds


@dataclass(frozen=True)
class RemoteFileInfo:
    total_size: int
    etag: str | None
    sha256: str | None
    url: str


class DownloadCancelled(RuntimeError):
    pass


class DownloadStalled(RuntimeError):
    pass


ProgressCallback = Callable[[ModelDownloadProgress], None]


def configure_huggingface_environment(route: str, profile: str) -> None:
    os.environ["HF_HUB_DOWNLOAD_TIMEOUT"] = "60"
    os.environ["HF_HUB_ETAG_TIMEOUT"] = "20"
    if profile == "maximum":
        os.environ["HF_XET_HIGH_PERFORMANCE"] = "1"
    else:
        os.environ.pop("HF_XET_HIGH_PERFORMANCE", None)
    # Modern Xet controls range concurrency adaptively. HTTP/snapshot file
    # concurrency is still controlled by PROFILE_CONCURRENCY.
    normalize_proxy_environment()


@contextmanager
def _huggingface_environment(route: str, profile: str):
    # hf-xet reads proxy variables itself. Limit their removal to the Hub call:
    # fallback route probes must retain the original proxy configuration.
    with _HF_ENVIRONMENT_LOCK:
        configure_huggingface_environment(route, profile)
        proxies = {name: os.environ.get(name) for name in PROXY_ENV_NAMES}
        if route == "direct":
            for name in PROXY_ENV_NAMES:
                os.environ.pop(name, None)
        try:
            import huggingface_hub

            close_session = getattr(huggingface_hub, "close_session", None)
            if callable(close_session):
                close_session()
            try:
                yield huggingface_hub
            finally:
                if callable(close_session):
                    close_session()
        finally:
            for name, value in proxies.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


def normalize_proxy_environment(environ: dict[str, str] | None = None) -> None:
    env = environ if environ is not None else os.environ
    for name in PROXY_ENV_NAMES:
        value = (env.get(name) or "").strip()
        if value.lower().startswith("socks://"):
            env[name] = f"socks5://{value.split('://', 1)[1]}"


def select_network_route(
    url: str,
    policy: DownloadRoute = "auto",
    token: str | None = None,
    probe: Callable[[str, str, str | None], RouteProbeResult] | None = None,
) -> tuple[str, tuple[RouteProbeResult, ...]]:
    if policy in {"proxy", "direct"}:
        return policy, ()
    if not _system_proxy_configured():
        return "direct", ()
    probe_fn = probe or _probe_route
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(probe_fn, route, url, token)
            for route in ("proxy", "direct")
        ]
        results = tuple(future.result() for future in futures)
    successful = [result for result in results if not result.error and result.bytes_downloaded > 0]
    if not successful:
        errors = "; ".join(f"{result.route}: {result.error}" for result in results)
        raise RuntimeError(f"Hugging Face недоступен через proxy и direct: {errors}")
    if len(successful) == 1:
        return successful[0].route, results
    fastest = max(successful, key=lambda item: item.speed_bps)
    slower = min(successful, key=lambda item: item.speed_bps)
    if slower.speed_bps > 0 and fastest.speed_bps / slower.speed_bps < 1.10:
        return "proxy", results
    return fastest.route, results


def _probe_route(route: str, url: str, token: str | None) -> RouteProbeResult:
    try:
        import httpx
    except ImportError as exc:
        return RouteProbeResult(route, 0, 0.0, f"httpx is missing: {exc}")
    headers = {
        "Range": f"bytes=0-{ROUTE_PROBE_BYTES - 1}",
        "User-Agent": "pretty-listener",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    started = time.monotonic()
    try:
        with httpx.Client(
            follow_redirects=True,
            trust_env=route == "proxy",
            timeout=httpx.Timeout(15.0, connect=10.0),
        ) as client:
            with client.stream("GET", url, headers=headers) as response:
                response.raise_for_status()
                downloaded = 0
                for chunk in response.iter_bytes(256 * 1024):
                    downloaded += len(chunk)
                    if downloaded >= ROUTE_PROBE_BYTES:
                        break
        return RouteProbeResult(route, downloaded, max(0.001, time.monotonic() - started))
    except Exception as exc:
        return RouteProbeResult(
            route,
            0,
            max(0.001, time.monotonic() - started),
            _redact_url_credentials(str(exc)),
        )


def download_model_request(
    request_value: ModelDownloadRequest,
    progress: ProgressCallback | None = None,
    cancel_event: Any | None = None,
    force_http: bool = False,
) -> ModelDownloadResult:
    request_value = request_value.normalized()
    destination = Path(request_value.destination)
    destination.mkdir(parents=True, exist_ok=True)
    cached = _cached_request_path(request_value)
    if cached is not None:
        _emit_progress(
            progress,
            request_value,
            "cached",
            1,
            1,
            detail="Модель уже есть в локальном кэше",
        )
        return ModelDownloadResult(
            request_value.job_id,
            str(cached),
            "cache",
            "cache",
            False,
        )
    _prepare_invalid_final_for_download(request_value)
    _prepare_invalid_directory_files(request_value)

    probe_filename = request_value.probe_filename
    if probe_filename is None and request_value.filenames:
        probe_filename = request_value.filenames[0]
    if probe_filename is None and request_value.required_files:
        probe_filename = request_value.required_files[0]
    if probe_filename is None:
        probe_filename = _first_repo_file(request_value, "proxy")
    probe_url = huggingface_resolve_url(request_value, probe_filename)
    if request_value.route_policy == "auto" and request_value.route_hint:
        route, probes = request_value.route_hint, ()
    else:
        route, probes = select_network_route(
            probe_url,
            request_value.route_policy,
            request_value.token,
        )
    probe_detail = _route_probe_detail(route, probes)
    _emit_progress(
        progress,
        request_value,
        "checking",
        0,
        None,
        route=route,
        detail=probe_detail,
    )
    _check_cancel(cancel_event)
    request_value = _resolve_dynamic_request(request_value, route)
    _prepare_invalid_final_for_download(request_value)
    resumable_partial = _resumable_partial_path(request_value)
    if not force_http and (resumable_partial is None or not resumable_partial.is_file()):
        try:
            return _download_with_huggingface_xet(
                request_value,
                route,
                progress,
                cancel_event,
            )
        except DownloadCancelled:
            raise
        except Exception:
            get_logger().exception(
                "Xet model download failed job_id=%s repo_id=%s; using resumable HTTP",
                request_value.job_id,
                request_value.repo_id,
            )
            _emit_progress(
                progress,
                request_value,
                "fallback",
                0,
                None,
                route=route,
                engine="http",
                retry_count=1,
                detail="Xet не завершил загрузку; продолжаю через HTTP Range",
            )
    return _download_request_over_http(
        request_value,
        route,
        progress,
        cancel_event,
    )


def _download_with_huggingface_xet(
    request_value: ModelDownloadRequest,
    route: str,
    progress: ProgressCallback | None,
    cancel_event: Any | None,
) -> ModelDownloadResult:
    with _huggingface_environment(route, request_value.profile) as huggingface_hub:
        return _download_with_hub(huggingface_hub, request_value, route, progress, cancel_event)


def _download_with_hub(
    huggingface_hub: Any,
    request_value: ModelDownloadRequest,
    route: str,
    progress: ProgressCallback | None,
    cancel_event: Any | None,
) -> ModelDownloadResult:
    _check_cancel(cancel_event)
    total = _hub_dry_run_total(huggingface_hub, request_value)
    tqdm_class = _download_tqdm_class(request_value, progress, route, total)
    _emit_progress(
        progress,
        request_value,
        "downloading",
        0,
        total,
        route=route,
        engine="xet",
        detail="Xet high-performance",
    )
    if len(request_value.filenames) == 1 and not request_value.allow_patterns:
        path = huggingface_hub.hf_hub_download(
            repo_id=request_value.repo_id,
            filename=request_value.filenames[0],
            revision=request_value.revision,
            local_dir=request_value.destination,
            token=request_value.token,
            endpoint=request_value.endpoint,
            tqdm_class=tqdm_class,
        )
    else:
        patterns = list(request_value.allow_patterns or request_value.filenames)
        path = huggingface_hub.snapshot_download(
            repo_id=request_value.repo_id,
            revision=request_value.revision,
            allow_patterns=patterns or None,
            local_dir=request_value.destination,
            token=request_value.token,
            endpoint=request_value.endpoint,
            max_workers=PROFILE_CONCURRENCY[request_value.profile],
            tqdm_class=tqdm_class,
        )
    _check_cancel(cancel_event)
    result_path = (
        Path(request_value.destination) / request_value.filenames[0]
        if len(request_value.filenames) == 1 and not request_value.allow_patterns
        else Path(path)
    )
    if not result_path.exists():
        raise RuntimeError(f"Hugging Face завершил загрузку, но путь не найден: {result_path}")
    verified_sha: str | None = None
    if (
        request_value.expected_size_bytes is not None
        or request_value.expected_sha256 is not None
    ):
        if not result_path.is_file():
            raise RuntimeError(
                "Xet завершил загрузку, но вместо файла модели получен каталог."
            )
        valid, verified_sha, reason = _verify_file_integrity(
            result_path,
            request_value.expected_size_bytes,
            request_value.expected_sha256,
        )
        if not valid:
            _recover_invalid_final_file(result_path, request_value.expected_size_bytes)
            raise RuntimeError(
                "Xet завершил загрузку, но файл не прошёл проверку: "
                f"{reason or result_path.name}"
            )
    if result_path.is_dir() and request_value.required_files:
        _record_directory_integrity(result_path, request_value.required_files)
    _emit_progress(
        progress,
        request_value,
        "downloaded",
        total or 1,
        total or 1,
        route=route,
        engine="xet",
        detail="Модель скачана через Xet",
    )
    return ModelDownloadResult(
        request_value.job_id,
        str(result_path),
        route,
        "xet",
        False,
        verified_sha,
    )


def _download_request_over_http(
    request_value: ModelDownloadRequest,
    route: str,
    progress: ProgressCallback | None,
    cancel_event: Any | None,
) -> ModelDownloadResult:
    filenames = list(request_value.filenames)
    if not filenames:
        filenames = _matching_repo_files(request_value, route)
    if not filenames:
        raise RuntimeError(f"В {request_value.repo_id} не найдены файлы модели")
    resumed = False
    verified_sha: str | None = None
    for file_index, filename in enumerate(filenames, start=1):
        _check_cancel(cancel_event)
        destination = Path(request_value.destination) / filename
        if destination.is_file() and destination.stat().st_size > 0:
            if (
                _directory_file_is_valid(Path(request_value.destination), filename)
                if len(filenames) != 1
                else _request_file_is_valid(destination, request_value)
            ):
                if filename in request_value.required_files and len(filenames) > 1:
                    _record_directory_integrity(Path(request_value.destination), (filename,), merge=True)
                continue
        file_url = huggingface_resolve_url(request_value, filename)
        route_box = [route]

        def reselect_route() -> str:
            selected, probes = select_network_route(
                file_url,
                "auto",
                request_value.token,
            )
            route_box[0] = selected
            _emit_progress(
                progress,
                request_value,
                "checking",
                None,
                None,
                route=selected,
                engine="http",
                retry_count=3,
                detail="Повторная проверка сети · " + _route_probe_detail(selected, probes),
            )
            return selected

        file_result = resumable_http_download(
            url=file_url,
            destination=destination,
            token=request_value.token,
            route=route,
            profile=request_value.profile,
            expected_sha256=(
                request_value.expected_sha256 if len(filenames) == 1 else None
            ),
            expected_size_bytes=(
                request_value.expected_size_bytes if len(filenames) == 1 else None
            ),
            progress=lambda downloaded, total, speed, eta, retries, resumed_bytes: _emit_progress(
                progress,
                request_value,
                "downloading",
                downloaded,
                total,
                speed_bps=speed,
                eta_seconds=eta,
                route=route_box[0],
                engine="http",
                retry_count=retries,
                resumed_bytes=resumed_bytes,
                detail=f"HTTP Range {file_index}/{len(filenames)} · {filename}",
            ),
            cancel_event=cancel_event,
            route_reselector=(
                reselect_route if request_value.route_policy == "auto" else None
            ),
        )
        route = route_box[0]
        resumed = resumed or file_result[0]
        verified_sha = file_result[1] or verified_sha
        if filename in request_value.required_files and len(filenames) > 1:
            # A later file can fail: retain integrity evidence for each
            # completed file so the next attempt does not download it again.
            _record_directory_integrity(Path(request_value.destination), (filename,), merge=True)
    result_path = (
        Path(request_value.destination) / filenames[0]
        if len(filenames) == 1
        else Path(request_value.destination)
    )
    if result_path.is_dir() and request_value.required_files:
        _record_directory_integrity(result_path, request_value.required_files)
    _emit_progress(
        progress,
        request_value,
        "downloaded",
        1,
        1,
        route=route,
        engine="http",
        resumed_bytes=1 if resumed else 0,
        detail="Модель скачана и проверена",
    )
    return ModelDownloadResult(
        request_value.job_id,
        str(result_path),
        route,
        "http",
        resumed,
        verified_sha,
    )


def resumable_http_download(
    url: str,
    destination: Path,
    token: str | None = None,
    route: str = "direct",
    profile: str = "maximum",
    expected_sha256: str | None = None,
    expected_size_bytes: int | None = None,
    progress: Callable[[int, int, float | None, float | None, int, int], None] | None = None,
    cancel_event: Any | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    route_reselector: Callable[[], str] | None = None,
) -> tuple[bool, str | None]:
    try:
        import httpx
    except ImportError as exc:
        raise RuntimeError("Для быстрой загрузки моделей нужен httpx[socks].") from exc
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    metadata_path = destination.with_name(destination.name + ".part.json")
    info = _remote_file_info(url, token, route)
    if expected_size_bytes is not None and info.total_size != expected_size_bytes:
        raise RuntimeError(
            "Размер файла модели на сервере не совпадает с зафиксированным: "
            f"{info.total_size} != {expected_size_bytes}."
        )
    expected_hash = expected_sha256 or info.sha256
    if destination.is_file():
        # Older HTTP downloads have no local integrity manifest. Validate them
        # against origin metadata before deciding to transfer the bytes again.
        if expected_hash:
            valid, actual_sha, _ = _verify_file_integrity(destination, info.total_size, expected_hash)
            if valid:
                return False, actual_sha
        _recover_invalid_final_file(destination, info.total_size)
    state = _load_partial_state(metadata_path)
    if state and not _partial_state_matches(state, info, chunk_size):
        partial.unlink(missing_ok=True)
        metadata_path.unlink(missing_ok=True)
        state = None
    completed: set[int] = set()
    resumed_bytes = 0
    if state and partial.exists():
        completed = {int(value) for value in state.get("completed", [])}
        resumed_bytes = sum(
            _chunk_length(index, info.total_size, chunk_size) for index in completed
        )
    elif partial.exists() and 0 < partial.stat().st_size < info.total_size:
        contiguous = partial.stat().st_size
        completed = {
            index
            for index in range(contiguous // chunk_size)
            if (index + 1) * chunk_size <= contiguous
        }
        resumed_bytes = sum(
            _chunk_length(index, info.total_size, chunk_size) for index in completed
        )
    total_chunks = (info.total_size + chunk_size - 1) // chunk_size
    all_chunks = set(range(total_chunks))
    pending = sorted(all_chunks - completed)
    with partial.open("a+b") as handle:
        handle.truncate(info.total_size)
    _save_partial_state(metadata_path, info, chunk_size, completed)
    started = time.monotonic()
    initial_completed = set(completed)
    chunk_progress: dict[int, int] = {}
    tracker_lock = threading.Lock()
    file_lock = threading.Lock()
    last_emit = 0.0
    retry_count = 0

    headers = {"User-Agent": "pretty-listener"}
    timeout = httpx.Timeout(60.0, connect=15.0, write=60.0, pool=60.0)
    concurrency = PROFILE_CONCURRENCY.get(profile, 8)
    active_route = route
    download_url = info.url

    def emit_progress(force: bool = False) -> None:
        nonlocal last_emit
        if progress is None:
            return
        now = time.monotonic()
        if not force and now - last_emit < 0.25:
            return
        elapsed = max(0.001, now - started)
        completed_this_run = sum(
            _chunk_length(index, info.total_size, chunk_size)
            for index in completed - initial_completed
        )
        inflight = sum(
            value
            for index, value in chunk_progress.items()
            if index not in completed
        )
        downloaded_this_run = completed_this_run + inflight
        speed = downloaded_this_run / elapsed if downloaded_this_run else None
        downloaded = min(info.total_size, resumed_bytes + downloaded_this_run)
        eta = (
            max(0.0, (info.total_size - downloaded) / speed)
            if speed and speed > 0
            else None
        )
        progress(downloaded, info.total_size, speed, eta, retry_count, resumed_bytes)
        last_emit = now

    while pending:
        _check_cancel(cancel_event)
        failed: list[int] = []
        with httpx.Client(
            follow_redirects=True,
            trust_env=active_route == "proxy",
            timeout=timeout,
            headers=headers,
        ) as client:

            def download_chunk(index: int) -> int:
                _check_cancel(cancel_event)
                start = index * chunk_size
                end = min(info.total_size - 1, start + chunk_size - 1)
                chunk_headers = {"Range": f"bytes={start}-{end}"}
                # Resolve the CDN URL once per round, not once per block. Do
                # not forward the Hub bearer token to another origin.
                if token and _same_origin(url, download_url):
                    chunk_headers["Authorization"] = f"Bearer {token}"
                offset = start
                with tracker_lock:
                    chunk_progress[index] = 0
                with client.stream("GET", download_url, headers=chunk_headers) as response:
                    if response.status_code != 206:
                        response.raise_for_status()
                        raise RuntimeError(
                            f"Server ignored Range for {destination.name}: {response.status_code}"
                        )
                    if response.headers.get("Content-Range") != f"bytes {start}-{end}/{info.total_size}":
                        raise RuntimeError(f"Invalid Content-Range for {destination.name}")
                    with partial.open("r+b") as handle:
                        for data in response.iter_bytes(1024 * 1024):
                            _check_cancel(cancel_event)
                            if offset + len(data) > end + 1:
                                raise RuntimeError(f"Oversized block for {destination.name}")
                            with file_lock:
                                handle.seek(offset)
                                handle.write(data)
                            offset += len(data)
                            with tracker_lock:
                                chunk_progress[index] = offset - start
                                emit_progress()
                expected_length = end - start + 1
                if offset - start != expected_length:
                    raise RuntimeError(
                        f"Неполный блок {index}: {offset - start}/{expected_length}"
                    )
                return index

            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
                future_map = {executor.submit(download_chunk, index): index for index in pending}
                for future in concurrent.futures.as_completed(future_map):
                    index = future_map[future]
                    try:
                        completed_index = future.result()
                    except DownloadCancelled:
                        for other in future_map:
                            other.cancel()
                        raise
                    except Exception:
                        failed.append(index)
                        get_logger().warning(
                            "model range download failed file=%s chunk=%s concurrency=%s",
                            destination.name,
                            index,
                            concurrency,
                        )
                    else:
                        with tracker_lock:
                            completed.add(completed_index)
                            chunk_progress.pop(completed_index, None)
                            _save_partial_state(metadata_path, info, chunk_size, completed)
                            emit_progress(force=True)
        if not failed:
            pending = sorted(all_chunks - completed)
            continue
        retry_count += 1
        if retry_count >= MAX_DOWNLOAD_ATTEMPTS:
            raise RuntimeError(
                f"Не удалось скачать {len(failed)} блоков {destination.name}; прогресс сохранён."
            )
        concurrency = max(1, concurrency // 2)
        if retry_count == 3 and route_reselector is not None:
            try:
                selected_route = route_reselector()
            except Exception:
                get_logger().exception("failed to re-test model download route")
            else:
                if selected_route in {"proxy", "direct"}:
                    active_route = selected_route
        pending = sorted(set(failed) | (all_chunks - completed))
        emit_progress(force=True)
        time.sleep(min(8.0, 2.0 ** (retry_count - 1)))
        _check_cancel(cancel_event)
        # Signed CDN URLs expire. Re-resolve on retry and never combine bytes
        # from different versions of a mutable repository revision.
        refreshed = _remote_file_info(url, token, active_route)
        if refreshed.total_size != info.total_size or refreshed.etag != info.etag:
            raise RuntimeError("Файл модели изменился на сервере; повторите загрузку.")
        download_url = refreshed.url

    emit_progress(force=True)
    if partial.stat().st_size != info.total_size:
        raise RuntimeError("Размер скачанной модели не совпадает с размером на сервере.")
    actual_sha: str | None = None
    if expected_hash:
        actual_sha = _sha256_file(partial)
        if actual_sha.lower() != expected_hash.lower():
            partial.unlink(missing_ok=True)
            metadata_path.unlink(missing_ok=True)
            raise RuntimeError(
                "SHA-256 скачанной модели не совпадает; повреждённый partial удалён."
            )
    partial.replace(destination)
    metadata_path.unlink(missing_ok=True)
    return resumed_bytes > 0, actual_sha


def huggingface_resolve_url(request_value: ModelDownloadRequest, filename: str) -> str:
    repo = parse.quote(request_value.repo_id.strip("/"), safe="/")
    revision = parse.quote(request_value.revision, safe="")
    file_path = parse.quote(filename.strip("/"), safe="/")
    return f"{request_value.endpoint}/{repo}/resolve/{revision}/{file_path}"


def _remote_file_info(url: str, token: str | None, route: str) -> RemoteFileInfo:
    import httpx

    headers = {"Range": "bytes=0-0", "User-Agent": "pretty-listener"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with httpx.Client(
        follow_redirects=True,
        trust_env=route == "proxy",
        timeout=httpx.Timeout(30.0, connect=15.0),
    ) as client:
        # A mirror may ignore Range. Reading only headers avoids buffering an
        # entire multi-GB file just to discover its size.
        with client.stream("GET", url, headers=headers) as response:
            response.raise_for_status()
    content_range = response.headers.get("Content-Range") or ""
    match = re.search(r"/(\d+)$", content_range)
    if match:
        total = int(match.group(1))
    else:
        total = int(response.headers.get("Content-Length") or 0)
    if total <= 0:
        raise RuntimeError("Сервер не сообщил размер файла модели.")
    linked_etag = next(
        (
            item.headers["X-Linked-Etag"].strip('"')
            for item in (*response.history, response)
            if item.headers.get("X-Linked-Etag")
        ),
        None,
    )
    etag = linked_etag or (response.headers.get("ETag") or "").strip('"') or None
    # The Hub's linked ETag is the LFS SHA-256. A CDN ETag is an opaque
    # validator (including Xet's 64-hex identifiers), not a file checksum.
    sha256 = linked_etag if linked_etag and re.fullmatch(r"[0-9a-fA-F]{64}", linked_etag) else None
    return RemoteFileInfo(total, etag, sha256, str(response.url))


def _same_origin(first: str, second: str) -> bool:
    import httpx

    left, right = httpx.URL(first), httpx.URL(second)
    return (left.scheme, left.host, left.port) == (right.scheme, right.host, right.port)


def _load_partial_state(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _partial_state_matches(state: dict[str, Any], info: RemoteFileInfo, chunk_size: int) -> bool:
    return (
        int(state.get("version") or 0) == 1
        and int(state.get("total_size") or 0) == info.total_size
        and int(state.get("chunk_size") or 0) == chunk_size
        and (state.get("etag") or None) == info.etag
    )


def _save_partial_state(
    path: Path,
    info: RemoteFileInfo,
    chunk_size: int,
    completed: set[int],
) -> None:
    payload = {
        "version": 1,
        "total_size": info.total_size,
        "etag": info.etag,
        "sha256": info.sha256,
        "chunk_size": chunk_size,
        "completed": sorted(completed),
        "updated_at": time.time(),
    }
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    temporary.replace(path)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _chunk_length(index: int, total: int, chunk_size: int) -> int:
    start = index * chunk_size
    return max(0, min(chunk_size, total - start))


def _hub_dry_run_total(huggingface_hub: Any, request_value: ModelDownloadRequest) -> int | None:
    try:
        if len(request_value.filenames) == 1 and not request_value.allow_patterns:
            info = huggingface_hub.hf_hub_download(
                repo_id=request_value.repo_id,
                filename=request_value.filenames[0],
                revision=request_value.revision,
                endpoint=request_value.endpoint,
                local_dir=request_value.destination,
                token=request_value.token,
                dry_run=True,
            )
            return int(getattr(info, "file_size", 0) or 0) or None
        infos = huggingface_hub.snapshot_download(
            repo_id=request_value.repo_id,
            revision=request_value.revision,
            endpoint=request_value.endpoint,
            local_dir=request_value.destination,
            allow_patterns=list(request_value.allow_patterns or request_value.filenames) or None,
            token=request_value.token,
            dry_run=True,
        )
        total = sum(
            int(getattr(item, "file_size", 0) or 0)
            for item in infos
            if bool(getattr(item, "will_download", True))
        )
        return total or None
    except Exception:
        return None


def _download_tqdm_class(
    request_value: ModelDownloadRequest,
    progress: ProgressCallback | None,
    route: str,
    total_bytes: int | None,
):
    from tqdm import tqdm

    state = {"downloaded": 0, "started": time.monotonic(), "last": 0.0}

    class DownloadTqdm(tqdm):
        def update(self, amount=1):  # type: ignore[no-untyped-def]
            result = super().update(amount)
            state["downloaded"] += max(0, int(amount or 0))
            now = time.monotonic()
            if progress and now - state["last"] >= 0.25:
                elapsed = max(0.001, now - state["started"])
                downloaded = int(state["downloaded"])
                speed = downloaded / elapsed if downloaded else None
                eta = (
                    (total_bytes - downloaded) / speed
                    if speed and total_bytes and total_bytes > downloaded
                    else None
                )
                _emit_progress(
                    progress,
                    request_value,
                    "downloading",
                    downloaded,
                    total_bytes,
                    speed_bps=speed,
                    eta_seconds=eta,
                    route=route,
                    engine="xet",
                    detail="Xet high-performance",
                )
                state["last"] = now
            return result

    return DownloadTqdm


def _first_repo_file(request_value: ModelDownloadRequest, route: str) -> str:
    files = _matching_repo_files(request_value, route)
    if not files:
        raise RuntimeError(f"В {request_value.repo_id} не найдены файлы модели")
    return files[0]


def _matching_repo_files(request_value: ModelDownloadRequest, route: str) -> list[str]:
    with _huggingface_environment(route, request_value.profile) as huggingface_hub:
        api = huggingface_hub.HfApi(token=request_value.token, endpoint=request_value.endpoint)
        files = [str(item) for item in api.list_repo_files(request_value.repo_id, revision=request_value.revision)]
    patterns = request_value.allow_patterns
    if not patterns:
        return files
    return [
        filename
        for filename in files
        if any(fnmatch.fnmatch(filename, pattern) for pattern in patterns)
    ]


def _resolve_dynamic_request(
    request_value: ModelDownloadRequest,
    route: str,
) -> ModelDownloadRequest:
    if request_value.filenames or not request_value.filename_regexes:
        return request_value
    errors: list[str] = []
    for repo_id in request_value.repo_candidates or (request_value.repo_id,):
        candidate = replace(request_value, repo_id=repo_id)
        try:
            files = _matching_repo_files(candidate, route)
        except Exception as exc:
            errors.append(f"{repo_id}: {exc}")
            continue
        matches = [
            filename
            for filename in files
            if any(re.search(pattern, filename) for pattern in request_value.filename_regexes)
        ]
        preferred = _choose_preferred_model_file(matches)
        if preferred is not None:
            return replace(
                candidate,
                filenames=(preferred,),
                allow_patterns=(),
            )
    details = "; ".join(errors) if errors else "подходящие файлы не найдены"
    raise RuntimeError(
        f"Не удалось найти файл модели в {', '.join(request_value.repo_candidates)}: {details}"
    )


def _choose_preferred_model_file(filenames: list[str]) -> str | None:
    if not filenames:
        return None

    def score(filename: str) -> tuple[int, int, str]:
        name = Path(filename).name.lower()
        split_penalty = 1 if re.search(r"-\d{5}-of-\d{5}", name) else 0
        q4_penalty = 0 if "q4_k_m" in name or "q4-k-m" in name else 1
        return split_penalty, q4_penalty, name

    return min(filenames, key=score)


def _cached_request_path(request_value: ModelDownloadRequest) -> Path | None:
    destination = Path(request_value.destination)
    if len(request_value.filenames) == 1 and not request_value.allow_patterns:
        path = destination / request_value.filenames[0]
        return path if _request_file_is_valid(path, request_value) else None
    if request_value.required_files:
        if model_directory_is_valid(destination, request_value.required_files):
            return destination
    return None


def _model_file_has_content(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
        if path.suffix == ".json":
            with path.open(encoding="utf-8") as handle:
                return isinstance(json.load(handle), dict)
        return True
    except (OSError, ValueError):
        return False


def _directory_integrity(directory: Path) -> dict[str, Any] | None:
    path = directory / DIRECTORY_INTEGRITY_FILE
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        files = value.get("files") if isinstance(value, dict) else None
        return files if isinstance(files, dict) and value.get("version") == 1 else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def _directory_file_is_valid(directory: Path, filename: str) -> bool:
    path = directory / filename
    if not _model_file_has_content(path):
        return False
    manifest = _directory_integrity(directory)
    if manifest is not None:
        entry = manifest.get(filename)
        if not isinstance(entry, dict):
            return False
        size, digest = entry.get("size"), entry.get("sha256")
        if (
            not isinstance(size, int) or size <= 0
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        ):
            return False
        return model_file_matches_integrity(path, size, digest)

    # Migrate existing Hub local_dir/snapshot caches without another download.
    # LFS metadata records the content hash, unlike a CDN's response ETag.
    digest = None
    metadata = directory / ".cache" / "huggingface" / "download" / (filename + ".metadata")
    try:
        lines = metadata.read_text(encoding="utf-8").splitlines()
        if len(lines) >= 2:
            digest = lines[1]
    except (OSError, ValueError):
        pass
    if digest is None and path.is_symlink():
        target = Path(os.readlink(path))
        if target.parent.name == "blobs":
            digest = target.name
    if digest and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        return model_file_matches_integrity(path, expected_sha256=digest)
    # JSON is structurally checked above; unverified weights require repair.
    return path.suffix == ".json"


def model_directory_is_valid(directory: Path, required_files: tuple[str, ...]) -> bool:
    try:
        return bool(required_files) and all(
            _directory_file_is_valid(directory, filename) for filename in required_files
        )
    except OSError:
        return False


def _record_directory_integrity(
    directory: Path, filenames: tuple[str, ...], *, merge: bool = False,
) -> None:
    files = (_directory_integrity(directory) or {}) if merge else {}
    for filename in filenames:
        path = directory / filename
        if not _model_file_has_content(path):
            raise RuntimeError(f"Файл модели отсутствует или повреждён: {filename}")
        files[filename] = {"size": path.stat().st_size, "sha256": _sha256_file(path)}
    path = directory / DIRECTORY_INTEGRITY_FILE
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"version": 1, "files": files}), encoding="utf-8")
    temporary.replace(path)


def _prepare_invalid_directory_files(request_value: ModelDownloadRequest) -> None:
    if not request_value.allow_patterns or not request_value.required_files:
        return
    directory = Path(request_value.destination)
    manifest = _directory_integrity(directory)
    for filename in request_value.required_files:
        path = directory / filename
        if path.is_file() and not _directory_file_is_valid(directory, filename):
            metadata = directory / ".cache" / "huggingface" / "download" / (filename + ".metadata")
            if (
                manifest is None and not metadata.exists() and not path.is_symlink()
                and _model_file_has_content(path)
            ):
                # This may be an intact pre-manifest download. Hub (or the
                # HTTP fallback) can check its hash using remote metadata.
                continue
            entry = (manifest or {}).get(filename, {})
            size = entry.get("size") if isinstance(entry, dict) else None
            _recover_invalid_final_file(path, size if isinstance(size, int) else None)
            metadata.unlink(missing_ok=True)


def _request_file_is_valid(path: Path, request_value: ModelDownloadRequest) -> bool:
    if not path.is_file():
        return False
    if request_value.expected_size_bytes is None and request_value.expected_sha256 is None:
        try:
            return path.stat().st_size > 0
        except OSError:
            return False
    return model_file_matches_integrity(
        path,
        request_value.expected_size_bytes,
        request_value.expected_sha256,
    )


def model_file_matches_integrity(
    path: Path,
    expected_size_bytes: int | None = None,
    expected_sha256: str | None = None,
) -> bool:
    valid, _, _ = _verify_file_integrity(path, expected_size_bytes, expected_sha256)
    return valid


def _verify_file_integrity(
    path: Path,
    expected_size_bytes: int | None,
    expected_sha256: str | None,
) -> tuple[bool, str | None, str | None]:
    try:
        actual_size = path.stat().st_size
    except OSError as exc:
        return False, None, f"не удалось прочитать файл: {exc}"
    if actual_size <= 0:
        return False, None, "файл пуст"
    if expected_size_bytes is not None and actual_size != expected_size_bytes:
        return (
            False,
            None,
            f"размер {actual_size} байт вместо {expected_size_bytes}",
        )
    actual_sha: str | None = None
    if expected_sha256:
        try:
            actual_sha = _sha256_file(path)
        except OSError as exc:
            return False, None, f"не удалось проверить SHA-256: {exc}"
        if actual_sha.lower() != expected_sha256.lower():
            return False, actual_sha, "SHA-256 не совпадает"
    return True, actual_sha, None


def _prepare_invalid_final_for_download(request_value: ModelDownloadRequest) -> None:
    if (
        len(request_value.filenames) != 1
        or request_value.allow_patterns
        or (
            request_value.expected_size_bytes is None
            and request_value.expected_sha256 is None
        )
    ):
        return
    path = Path(request_value.destination) / request_value.filenames[0]
    if path.is_file() and not _request_file_is_valid(path, request_value):
        _recover_invalid_final_file(path, request_value.expected_size_bytes)


def _resumable_partial_path(request_value: ModelDownloadRequest) -> Path | None:
    if len(request_value.filenames) != 1 or request_value.allow_patterns:
        return next(
            (
                path
                for filename in request_value.required_files
                if (path := Path(request_value.destination) / (filename + ".part")).is_file()
            ),
            None,
        )
    path = Path(request_value.destination) / request_value.filenames[0]
    return path.with_name(path.name + ".part")


def _recover_invalid_final_file(path: Path, expected_size_bytes: int | None) -> None:
    """Recover a bad managed final, retaining a contiguous prefix for HTTP resume."""
    try:
        actual_size = path.stat().st_size
    except OSError:
        return
    partial = path.with_name(path.name + ".part")
    metadata_path = path.with_name(path.name + ".part.json")
    can_resume = (
        expected_size_bytes is not None
        and 0 < actual_size < expected_size_bytes
        and not partial.exists()
    )
    if can_resume:
        metadata_path.unlink(missing_ok=True)
        if path.is_symlink():
            shutil.copyfile(path, partial)
            path.unlink(missing_ok=True)
        else:
            path.replace(partial)
        get_logger().warning(
            "preserved truncated managed model for HTTP resume file=%s bytes=%s expected=%s",
            path.name,
            actual_size,
            expected_size_bytes,
        )
        return
    quarantine = path.with_name(f"{path.name}.corrupt-{uuid.uuid4().hex[:8]}")
    path.replace(quarantine)
    get_logger().warning(
        "quarantined invalid managed model file=%s quarantine=%s bytes=%s expected=%s",
        path.name,
        quarantine.name,
        actual_size,
        expected_size_bytes,
    )


def _route_probe_detail(route: str, probes: tuple[RouteProbeResult, ...]) -> str:
    if not probes:
        return f"Маршрут: {route}"
    values = []
    for result in probes:
        if result.error:
            values.append(f"{result.route}: недоступен")
        else:
            values.append(f"{result.route}: {result.speed_bps / 1024 / 1024:.2f} MB/s")
    return f"Маршрут: {route} · " + " · ".join(values)


def _system_proxy_configured() -> bool:
    return any((os.environ.get(name) or "").strip() for name in PROXY_ENV_NAMES)


def _redact_url_credentials(value: str) -> str:
    return re.sub(
        r"((?:https?|socks(?:4|5|5h)?)://)([^/@\s]+)@",
        r"\1***@",
        value,
        flags=re.IGNORECASE,
    )


def _check_cancel(cancel_event: Any | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("Загрузка модели остановлена; прогресс сохранён.")


def _emit_progress(
    callback: ProgressCallback | None,
    request_value: ModelDownloadRequest,
    stage: str,
    downloaded: int | None,
    total: int | None,
    *,
    speed_bps: float | None = None,
    eta_seconds: float | None = None,
    route: str | None = None,
    engine: str | None = None,
    retry_count: int = 0,
    resumed_bytes: int = 0,
    detail: str | None = None,
) -> None:
    if callback is None:
        return
    callback(
        ModelDownloadProgress(
            job_id=request_value.job_id,
            model_kind=request_value.model_kind,
            stage=stage,
            downloaded_bytes=downloaded,
            total_bytes=total,
            speed_bps=speed_bps,
            eta_seconds=eta_seconds,
            route=route,
            engine=engine,
            retry_count=retry_count,
            resumed_bytes=resumed_bytes,
            detail=detail,
            updated_at=time.time(),
        )
    )


def _download_worker_main(
    request_value: ModelDownloadRequest,
    event_queue: Any,
    cancel_event: Any,
    force_http: bool,
) -> None:
    def emit(event: ModelDownloadProgress) -> None:
        event_queue.put({"type": "progress", "payload": asdict(event)})

    try:
        result = download_model_request(
            request_value,
            emit,
            cancel_event,
            force_http=force_http,
        )
    except DownloadCancelled as exc:
        event_queue.put({"type": "cancelled", "message": str(exc)})
    except Exception as exc:
        event_queue.put(
            {
                "type": "error",
                "message": str(exc),
                "traceback": traceback.format_exc(),
            }
        )
    else:
        event_queue.put({"type": "result", "payload": asdict(result)})


class ModelDownloadService:
    def __init__(self, stall_seconds: float = XET_STALL_SECONDS) -> None:
        self._ctx = multiprocessing.get_context("spawn")
        self._process: multiprocessing.Process | None = None
        self._event_queue: Any | None = None
        self._cancel_event: Any | None = None
        self._request: ModelDownloadRequest | None = None
        self._stall_seconds = stall_seconds
        self._last_progress_at = 0.0
        self._last_downloaded = -1
        self._force_http = False
        self._route_cache = _SHARED_ROUTE_CACHE

    @property
    def active(self) -> bool:
        return self._process is not None and self._process.is_alive()

    @property
    def busy(self) -> bool:
        return self._process is not None

    def start(self, request_value: ModelDownloadRequest) -> None:
        if self.busy:
            raise RuntimeError("Другая модель уже скачивается.")
        normalized = request_value.normalized()
        cached_route = self._route_cache.get(normalized.endpoint)
        if (
            normalized.route_policy == "auto"
            and cached_route is not None
            and time.monotonic() - cached_route[1] < ROUTE_CACHE_SECONDS
        ):
            normalized = replace(normalized, route_hint=cached_route[0])
        self._request = normalized
        self._force_http = False
        self._start_process()

    def _start_process(self) -> None:
        if self._request is None:
            raise RuntimeError("Download request is missing")
        self._event_queue = self._ctx.Queue()
        self._cancel_event = self._ctx.Event()
        self._last_progress_at = time.monotonic()
        self._last_downloaded = -1
        self._process = self._ctx.Process(
            target=_download_worker_main,
            args=(self._request, self._event_queue, self._cancel_event, self._force_http),
            daemon=True,
        )
        self._process.start()

    def poll_events(self) -> list[ModelDownloadProgress | ModelDownloadResult | Exception]:
        events: list[ModelDownloadProgress | ModelDownloadResult | Exception] = []
        queue_value = self._event_queue

        def handle_raw(raw: dict[str, Any]) -> None:
            kind = raw.get("type")
            if kind == "progress":
                event = ModelDownloadProgress(**raw["payload"])
                events.append(event)
                if event.route in {"proxy", "direct"} and self._request is not None:
                    self._route_cache[self._request.endpoint] = (
                        event.route,
                        time.monotonic(),
                    )
                downloaded = event.downloaded_bytes
                if downloaded is not None and downloaded != self._last_downloaded:
                    self._last_downloaded = downloaded
                    self._last_progress_at = time.monotonic()
            elif kind == "result":
                events.append(ModelDownloadResult(**raw["payload"]))
                self._finish_process()
            elif kind == "cancelled":
                events.append(
                    DownloadCancelled(str(raw.get("message") or "Загрузка остановлена"))
                )
                self._finish_process()
            elif kind == "error":
                get_logger().error(
                    "model download worker failed: %s\n%s",
                    raw.get("message"),
                    raw.get("traceback"),
                )
                events.append(
                    RuntimeError(str(raw.get("message") or "Ошибка загрузки модели"))
                )
                self._finish_process()

        if queue_value is not None:
            while True:
                try:
                    raw = queue_value.get_nowait()
                except queue.Empty:
                    break
                handle_raw(raw)
                if self._event_queue is None:
                    break
        if (
            self.active
            and not self._force_http
            and time.monotonic() - self._last_progress_at >= self._stall_seconds
        ):
            request_value = self._request
            self._terminate_process()
            self._request = request_value
            self._force_http = True
            self._start_process()
            if request_value is not None:
                events.append(
                    ModelDownloadProgress(
                        job_id=request_value.job_id,
                        model_kind=request_value.model_kind,
                        stage="fallback",
                        downloaded_bytes=None,
                        total_bytes=None,
                        engine="http",
                        retry_count=1,
                        detail="Xet не передавал данные 120 секунд; продолжаю через HTTP Range",
                        updated_at=time.time(),
                    )
                )
        process = self._process
        if process is not None and not process.is_alive() and not events:
            exit_code = process.exitcode
            try:
                raw = queue_value.get(timeout=0.25) if queue_value is not None else None
            except queue.Empty:
                raw = None
            if isinstance(raw, dict):
                handle_raw(raw)
            elif exit_code not in {0, None}:
                self._finish_process()
                events.append(RuntimeError(f"Download worker завершился с кодом {exit_code}"))
            elif exit_code == 0:
                self._finish_process()
                events.append(RuntimeError("Download worker завершился без результата"))
        return events

    def cancel(self, job_id: str | None = None) -> None:
        if self._request is None or (job_id and self._request.job_id != job_id):
            return
        if self._cancel_event is not None:
            self._cancel_event.set()
        process = self._process
        if process is not None:
            process.join(timeout=1.5)
        if process is not None and process.is_alive():
            self._terminate_process()
        else:
            self._finish_process()

    def is_cached(self, request_value: ModelDownloadRequest) -> bool:
        return _cached_request_path(request_value.normalized()) is not None

    def close(self) -> None:
        self.cancel()

    def _terminate_process(self) -> None:
        process = self._process
        if process is not None and process.is_alive():
            process.terminate()
            process.join(timeout=2)
        self._finish_process()

    def _finish_process(self) -> None:
        self._process = None
        self._event_queue = None
        self._cancel_event = None
