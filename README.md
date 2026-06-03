# Pretty Listener

Pretty Listener is a Linux-first desktop app that listens to microphone input and system output in parallel, detects speech segments, recognizes them locally with Whisper, stores transcript rows in SQLite, and displays the conversation as a chat.

## What MVP Does

- Captures all current PulseAudio sources:
  - `self`: microphone/input sources
  - `remote`: output monitor sources ending in `.monitor`
- Watches PulseAudio device changes and starts/stops capture workers while listening.
- Splits each stream independently with local Silero neural VAD; WebRTC VAD is kept as a fallback.
- Ends an utterance after 3 seconds of silence.
- Shows two activity meters under the toolbar:
  - blue: aggregated audio inputs
  - red: aggregated audio outputs
- Shows a separate `Обработка` progress meter for file import and live batch processing.
- Transcribes completed utterances with `faster-whisper` on CPU using `small` + `int8`.
- Stores recognized text, timestamps, and the PulseAudio device name in SQLite.
- Stores separate call transcripts as named dialogs shown in the left sidebar; dialogs
  can be created, renamed, and permanently deleted.
- Imports media files or folders with `Распознать`, extracts their audio track with
  `ffmpeg`, and saves the recognized speech into dialogs.
- Splits remote/output speech into speaker turns before Whisper transcription when
  local voiceprints show a speaker change without a 3-second pause.
- Adds local speaker labels for remote/output speech and stores lightweight voiceprints.
- Stores remote utterance voiceprints even when a phrase is too short or uncertain to
  receive a speaker label immediately, so later rebuild/repair can reuse that evidence.
- Shows remote speech on the left and self speech on the right.
- Lets you rename, merge, or remove detected remote speaker labels in the
  `Собеседники` tab.

## Linux Prerequisites

Install Python tooling, PulseAudio utilities, and FFmpeg if they are missing:

```bash
sudo apt update
sudo apt install python3-venv python3-pip pulseaudio-utils ffmpeg
```

Create a virtual environment and install the app:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

Run it:

```bash
pretty-listener
```

The first transcription can take a while because `faster-whisper` downloads the selected model.
The neural VAD model is bundled with `faster-whisper` and runs locally through ONNX Runtime.
Models are shown in increasing resource cost: `tiny`, `base`, `small`, `medium`,
`turbo`, `large`.
Before a selected model is loaded, Pretty Listener shows a confirmation with the
approximate download size and memory use. While the model is loading, the main
controls are locked; the processing area shows `Скачивание/загрузка модели`, elapsed
time, backend, downloaded MB during the HuggingFace download stage, and hints if the
first download takes several minutes. Loading the already downloaded model into memory
does not expose a reliable percent, so that stage is shown with elapsed time only.
Pretty Listener automatically prefers a CTranslate2-compatible CUDA GPU when one
is available; otherwise it falls back to `CPU · int8`. AMD/ROCm acceleration is
not enabled in this build, so AMD/Intel GPUs are diagnostic-only and use CPU
fallback.
Use the `⚙` settings button in the top-right toolbar to choose the transcription
model, compute device (`Авто`, `CPU`, or a CUDA GPU), and the worker-process limit.
Those settings are saved between app launches; `Авто` keeps the CUDA-first resolver.
When you change the model in settings, Pretty Listener can ask whether to download and
prepare it immediately. If you skip that step, or if the download fails, the same
download/load preflight runs before `Start` or `Распознать`.
If your environment uses a SOCKS proxy, Pretty Listener normalizes proxy URLs such as
`socks://127.0.0.1:12334/` to `socks5://127.0.0.1:12334/` before HuggingFace downloads.
Text transcription runs in worker processes. Pretty Listener chooses a memory-safe
worker count from the selected model, backend, and available RAM. Large models
such as `medium`, `turbo`, and `large` may run with one worker on 16 GB machines
to avoid out-of-memory kills. Limit workers with:

```bash
PRETTY_LISTENER_TRANSCRIPTION_WORKERS=2 pretty-listener
```

For experiments only, you can disable the RAM guard and return to CPU-based
parallelism:

```bash
PRETTY_LISTENER_ALLOW_UNSAFE_WORKERS=1 pretty-listener
```

## Development Checks

The core unit tests avoid GUI and Whisper dependencies:

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

## Data

The SQLite database is created at:

```text
~/.local/share/pretty_listener/transcripts.sqlite3
```

Runtime errors and import diagnostics are written to:

```text
~/.local/share/pretty_listener/logs/pretty-listener.log
```

Raw audio is not persisted. Temporary WAV files are removed after transcription.

Each call should be recorded in its own dialog. Create a dialog with `Новый`, select it
in the left sidebar, then press the red circle `●`; new utterances are saved only into
the selected dialog. Use `Переименовать` to rename a dialog and `Удалить` to
permanently remove the dialog and its transcript rows. Existing transcript rows from
older versions are moved into a single `Старые записи` dialog during migration.
Use the search field on the right side of the `Чат` / `Собеседники` / `Скачивание`
tab row to find words or phrases in the current dialog and move between matches with
the arrow buttons.

The selected dialog can be exported from the `Скачивание` tab. Choose one or more
formats with checkboxes, set the time/speaker options, then press `Скачать` and select
an output folder. Time and speaker can also be disabled with `Не добавлять`.
Supported formats are `.txt`, `.md`, `.html`, `.csv`, `.pdf`, and `.docx`. Each
utterance is exported as one row:

```text
date time / speaker / text
```

To transcribe an existing recording, click `Распознать`, choose a media file or a
folder, and Pretty Listener will create dialog rows from the extracted audio track.
Imported dialogs are named from the file or folder plus the recognition date/time.
Supported inputs include common audio/video containers such as `.mkv`, `.mp4`,
`.mp3`, `.wav`, `.m4a`, `.ogg`, `.flac`, `.webm`, `.avi`, and `.mov`. Folder import
can create one dialog per file or one combined dialog for the folder. Imported media
is treated as remote/mixed call audio, so it appears on the left side of the chat and
uses the same speaker labels/voiceprints as system-output speech.
During import the app first analyzes local speaker turns, then transcribes each turn
separately. This reduces cases where one file creates hundreds of `Собеседник_N`
labels. Pretty Listener also repairs obvious duplicate default speakers automatically
when their voiceprint profiles are nearly identical; manually renamed speakers are left
alone unless you merge them yourself.
Speaker-turn cutting is intentionally sticky: short or weak voiceprint fragments are
kept with the current speaker unless there is strong evidence of a different stable
speaker. This produces more complete chat bubbles and fewer unlabeled short phrases,
at the cost of occasional conservative merges.
After each imported file, Pretty Listener runs a residual unknown repair pass. Confident
unknown voiceprints are matched against current-dialog speakers first; weak unknowns can
inherit a dominant nearby speaker when there is no stronger voiceprint evidence for
someone else.
The import progress bar is based on real processing stages: audio extraction, speech
scan, voiceprint windows, speaker-turn cutting, transcription, and saving. Recognized
turns are saved and appended to the chat as soon as each turn finishes, so long files
fill the dialog gradually instead of appearing only at the end. Multiple speaker turns
from the same completed batch or media file can be transcribed in parallel, while chat
insertion stays ordered by the turn timestamps. During import, the transport buttons
switch to file control mode: `Ⅱ` pauses after currently running turn jobs finish, `●`
continues, and `■` stops queued work while keeping already saved phrases.
If one turn fails, the error is logged and the remaining queued turns continue.

During live recording, the blue/red meters still mean "audio activity". The separate
`Обработка` meter shows finite background jobs for completed batches, including
speaker-turn analysis, transcription progress, and the current processing queue.

Remote speaker labels use local v2 voiceprints computed from the captured PCM before the
temporary WAV is deleted. These embeddings use lightweight MFCC-like, spectral, and
pitch-like statistics stored in SQLite, not raw audio recordings. They are useful for
rough recurring labels such as `Собеседник_1` or a manually renamed `Алексей`, but they
are not biometric-grade speaker recognition and cannot reliably split two people who
speak at exactly the same time.
Uncertain remote phrases still save their per-utterance voiceprint in
`utterance_voiceprint`. Confirmed speaker profiles are stored separately in
`speaker_voiceprint`; this lets the app avoid polluting known speakers with weak
evidence while still keeping enough local data to rebuild labels later.

When upgrading from the first voiceprint version, Pretty Listener performs a one-time
speaker reset: transcript text and timestamps stay in `utterances`, but old speaker
labels, speakers, and v1 voiceprints are removed. New remote speaker labels are then
learned from v2 voiceprints.

The speaker tables are:

```text
dialog(id, title, created_at, updated_at)
utterances(..., dialog_id, source, device_name, speaker_id, started_at, ended_at, recognized_at, language, language_probability, text, duration_ms)
speaker(id, display_name, canonical_speaker_id, created_at, updated_at)
speaker_voiceprint(id, speaker_id, embedding_model, embedding_version, vector_json, source_utterance_id, created_at)
utterance_voiceprint(id, utterance_id, embedding_model, embedding_version, vector_json, quality_json, created_at)
app_metadata(key, value, updated_at)
```

Remote utterances store `speaker_id`; self/microphone utterances do not. When several
detected speakers are merged in the `Собеседники` tab, old rows remain in the database,
but chat history resolves them through the canonical speaker and displays the chosen
name. `Удалить метку` removes the selected speaker label and confirmed speaker
voiceprints, but keeps the transcript text and per-utterance voiceprints.

## Audio Device Notes

Pretty Listener uses:

```bash
pactl list short sources
pactl subscribe
parec --device <source>
```

If an audio device is connected after pressing Start, the app should pick it up within a couple of seconds. Suspended devices are still opened because PulseAudio can activate them once `parec` starts reading.
