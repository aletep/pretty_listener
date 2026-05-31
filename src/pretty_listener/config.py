from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Pretty Listener"
APP_ID = "pretty_listener"

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2
FRAME_MS = 30
VAD_MODE = 2
PRE_ROLL_MS = 300
SILENCE_END_MS = 3_000
START_VOICED_FRAMES = 3
MIN_VOICE_RMS = 0.01
SELF_VOICE_RMS_MARGIN = 0.02
NOISE_FLOOR_ALPHA = 0.05
DEVICE_RECONCILE_SECONDS = 2.0
ACTIVITY_IDLE_SECONDS = 1.5

DEFAULT_MODEL_SIZE = "small"
DEFAULT_DEVICE = "cpu"
DEFAULT_COMPUTE_TYPE = "int8"
TRANSCRIPTION_WORKERS = 2


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        root = Path(base)
    else:
        root = Path.home() / ".local" / "share"
    return root / APP_ID


def database_path() -> Path:
    return data_dir() / "transcripts.sqlite3"
