from __future__ import annotations

import os
import subprocess
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import runtime

_AV_STUB_MARKER = "__pretty_listener_frozen_av_stub__"
_AV_DISABLED_MESSAGE = (
    "PyAV is deliberately excluded from Pretty Listener release artifacts. "
    "Audio must be decoded to NumPy PCM with the verified bundled FFmpeg."
)


class _FrozenAvStub(types.ModuleType):
    """Import-only compatibility module for faster-whisper's audio module."""

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        raise RuntimeError(_AV_DISABLED_MESSAGE)


def install_frozen_av_stub() -> bool:
    """Install the minimal ``av`` import stub used by frozen releases.

    ``faster_whisper`` imports its PyAV decoder at package-import time even when
    callers pass an already decoded NumPy array. Frozen builds never ship PyAV,
    so the stub exists solely to let that import complete. Any attempt to use a
    PyAV API still fails closed.
    """

    if not runtime.is_frozen():
        return False
    existing = sys.modules.get("av")
    if existing is not None:
        if bool(getattr(existing, _AV_STUB_MARKER, False)):
            return False
        raise RuntimeError(
            "A real PyAV module was loaded in the frozen runtime before the "
            "Pretty Listener import guard."
        )
    stub = _FrozenAvStub("av", _AV_DISABLED_MESSAGE)
    setattr(stub, _AV_STUB_MARKER, True)
    sys.modules["av"] = stub
    return True


def frozen_av_stub_active() -> bool:
    module = sys.modules.get("av")
    return bool(module is not None and getattr(module, _AV_STUB_MARKER, False))


def _verified_ffmpeg_path() -> Path:
    ffmpeg = runtime.bundled_tool_path("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("The verified FFmpeg decoder was not found.")
    resolved = ffmpeg.resolve()
    if runtime.is_frozen():
        bundle_root = runtime.bundle_root().resolve()
        try:
            resolved.relative_to(bundle_root)
        except ValueError as exc:
            raise RuntimeError(
                "Frozen releases may only decode Whisper input with the "
                f"bundled FFmpeg under {bundle_root}; found {resolved}."
            ) from exc
    return resolved


def decode_audio_with_bundled_ffmpeg(
    audio_path: str | os.PathLike[str],
) -> np.ndarray:
    """Decode one audio stream to mono 16 kHz float32 PCM without PyAV."""

    source = Path(audio_path)
    if not source.is_file():
        raise RuntimeError(f"Whisper audio input is missing: {source}")
    command = [
        str(_verified_ffmpeg_path()),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "pipe:1",
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise RuntimeError(f"Could not start the verified FFmpeg decoder: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            "Verified FFmpeg could not decode the Whisper input"
            + (f": {detail}" if detail else ".")
        )
    if len(completed.stdout) % np.dtype("<f4").itemsize:
        raise RuntimeError("Verified FFmpeg returned a truncated float32 PCM stream.")
    return np.frombuffer(completed.stdout, dtype="<f4").astype(np.float32, copy=True)


class BundledFfmpegWhisperModel:
    """Force a real faster-whisper model to consume decoded NumPy PCM."""

    def __init__(
        self,
        delegate: Any,
        *,
        decoder: Callable[[str | os.PathLike[str]], np.ndarray] = (
            decode_audio_with_bundled_ffmpeg
        ),
    ) -> None:
        self._delegate = delegate
        self._decoder = decoder

    def transcribe(self, audio: object, *args: object, **kwargs: object) -> Any:
        if isinstance(audio, (str, os.PathLike)):
            pcm = self._decoder(audio)
        elif isinstance(audio, np.ndarray):
            pcm = audio
        else:
            raise TypeError(
                "Whisper input must be a filesystem path or a NumPy PCM array; "
                "PyAV decoding is disabled."
            )
        return self._delegate.transcribe(pcm, *args, **kwargs)

    def __getattr__(self, name: str) -> object:
        return getattr(self._delegate, name)
