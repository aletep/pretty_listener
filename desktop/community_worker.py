"""Standalone JSON-lines worker for the isolated pyannote runtime.

This file deliberately has no Pretty Listener imports so it can run from the
small, separately versioned Community-1 virtual environment.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import traceback
import wave
import threading
import time


def _write(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _segments(annotation) -> list[dict[str, object]]:  # type: ignore[no-untyped-def]
    rows: list[dict[str, object]] = []
    try:
        iterator = annotation.itertracks(yield_label=True)
        for segment, _track, label in iterator:
            rows.append(
                {
                    "start": float(segment.start),
                    "end": float(segment.end),
                    "speaker": str(label),
                }
            )
    except AttributeError:
        for segment, label in annotation:
            rows.append(
                {
                    "start": float(segment.start),
                    "end": float(segment.end),
                    "speaker": str(label),
                }
            )
    rows.sort(key=lambda row: (float(row["start"]), float(row["end"]), str(row["speaker"])))
    return rows


def _embeddings(output) -> dict[str, list[float]]:  # type: ignore[no-untyped-def]
    values = getattr(output, "speaker_embeddings", None)
    if values is None:
        return {}
    labels = list(output.speaker_diarization.labels())
    try:
        array = values.detach().cpu().numpy()
    except AttributeError:
        array = values
    result: dict[str, list[float]] = {}
    for label, vector in zip(labels, array):
        try:
            result[str(label)] = [float(value) for value in vector]
        except TypeError:
            continue
    return result


def _set_parent_death_signal() -> None:
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes

        libc = ctypes.CDLL(None)
        libc.prctl(1, 15)
    except Exception:
        pass


def _parent_is_alive(parent_pid: int) -> bool:
    if parent_pid <= 0:
        return True
    if os.name != "nt":
        try:
            os.kill(parent_pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes

        synchronize = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, parent_pid)
        if not handle:
            return False
        try:
            return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        return True


def _monitor_parent(parent_pid: int) -> None:
    while True:
        time.sleep(1.0)
        if not _parent_is_alive(parent_pid):
            os._exit(1)


def _load_waveform(path: str, torch):  # type: ignore[no-untyped-def]
    """Read Pretty Listener's canonical mono PCM WAV without TorchCodec."""

    import numpy as np

    with wave.open(path, "rb") as wav_file:
        channels = wav_file.getnchannels()
        sample_width = wav_file.getsampwidth()
        sample_rate = wav_file.getframerate()
        frames = wav_file.readframes(wav_file.getnframes())
    if channels != 1 or sample_width != 2 or sample_rate != 16_000:
        raise ValueError("expected mono 16-bit PCM WAV sampled at 16 kHz")
    samples = np.frombuffer(frames, dtype="<i2").astype("float32") / 32768.0
    waveform = torch.from_numpy(samples).unsqueeze(0)
    return {"waveform": waveform, "sample_rate": sample_rate}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--parent-pid", type=int, default=0)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "0")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    _set_parent_death_signal()
    if args.parent_pid:
        threading.Thread(
            target=_monitor_parent,
            args=(args.parent_pid,),
            name="parent-monitor",
            daemon=True,
        ).start()
    try:
        import torch
        from pyannote.audio import Pipeline

        pipeline = Pipeline.from_pretrained(str(args.model))
        pipeline.to(torch.device(args.device))
    except Exception as exc:
        _write(
            {
                "type": "ready",
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
        return 1
    _write(
        {
            "type": "ready",
            "ok": True,
            "model_revision": args.revision,
        }
    )
    if args.check:
        return 0
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if request.get("command") == "shutdown":
                return 0
            request_id = request.get("request_id")
            audio_path = str(request["audio_path"])
            output = pipeline(_load_waveform(audio_path, torch))
            _write(
                {
                    "request_id": request_id,
                    "ok": True,
                    "model_revision": args.revision,
                    "regular": _segments(output.speaker_diarization),
                    "exclusive": _segments(output.exclusive_speaker_diarization),
                    "speaker_embeddings": _embeddings(output),
                }
            )
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            _write(
                {
                    "request_id": locals().get("request_id"),
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
