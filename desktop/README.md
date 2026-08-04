# Pretty Listener

<p align="center">
  <img src="packaging/assets/pretty-listener-256.png" width="128" height="128" alt="Pretty Listener logo">
</p>

Pretty Listener is a desktop app that listens to microphone input and system output in parallel, detects speech segments, recognizes them locally with Whisper, stores transcript rows in SQLite, and displays the conversation as a chat. Linux uses PulseAudio/PipeWire through the PulseAudio interface; Windows 10/11 uses WASAPI capture; macOS 13+ uses CoreAudio for microphones and ScreenCaptureKit for system audio.

## What MVP Does

- Captures all current audio sources:
  - `self`: microphone/input sources
  - `remote`: output monitor/loopback sources
- Watches audio device changes and starts/stops capture workers while listening.
- Splits each stream independently with local Silero neural VAD; WebRTC VAD is kept as a fallback.
- Ends an utterance after 3 seconds of silence.
- Shows two activity meters under the toolbar:
  - blue: aggregated audio inputs
  - red: aggregated audio outputs
- Shows a separate `Обработка` progress meter for file import and live batch processing.
- Transcribes completed utterances with `faster-whisper` on CPU using `small` + `int8`.
- Stores recognized text, timestamps, and the audio device name in SQLite.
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
- Uses the operating-system interface language by default; Russian, English, German,
  French, Italian, Spanish, and Portuguese can also be selected explicitly under
  `Settings -> Interface` and apply after restart. New user-facing features must add
  strings to every language catalog; the test suite checks catalog parity.
- Lets you rename, merge, or remove detected remote speaker labels in the
  `Собеседники` tab.
- Prepares structured Russian dialog summaries in the `Саммери` tab through a
  local embedded GGUF LLM backend and stores version history. Ollama remains
  available as an optional backend.

## Linux Prerequisites

Install Python tooling, PulseAudio utilities, and FFmpeg if they are missing:

```bash
sudo apt update
sudo apt install python3-venv python3-pip pulseaudio-utils ffmpeg libxcb-cursor0
```

If PySide6/Qt fails with `Could not load the Qt platform plugin "xcb"`, install
`libxcb-cursor0` and restart the app.

Dialog summaries work without Ollama by default. Pretty Listener downloads GGUF
models into:

```text
~/.local/share/pretty_listener/models/llm/
```

Model downloads use `huggingface_hub` with `hf_xet` high-performance mode first.
If Xet fails or makes no byte progress for 120 seconds, Pretty Listener switches to
parallel HTTP Range downloads. Completed 16 MB blocks and `.part.json` metadata are
kept, so Stop, a network failure, or an app restart does not discard completed work.
See the Hugging Face documentation for
[`hf_xet` environment variables](https://huggingface.co/docs/huggingface_hub/en/package_reference/environment_variables)
and the [download API](https://huggingface.co/docs/huggingface_hub/guides/download).

For higher Hugging Face request limits, you may set a local token before launching the
app. A token does not guarantee higher CDN bandwidth. Do not paste tokens into source
code or commits:

```bash
export HF_TOKEN=hf_your_token_here
pretty-listener
```

`HUGGINGFACE_HUB_TOKEN` is also supported. The token is passed to Hugging Face download
APIs for both STT and summary models and is never printed in logs.
If the default Hugging Face endpoint is slow or unreliable, you can point the app to a
compatible mirror/endpoint before launch:

```bash
PRETTY_LISTENER_HF_ENDPOINT=https://your-hf-endpoint.example pretty-listener
```

This sets `HF_ENDPOINT` for the process. The default download settings are `Авто` and
`Максимум скорости`: before a large transfer the app compares a 2 MB range through the
system proxy and directly, then uses the faster route. A difference below 10% keeps the
system proxy. The selected route is cached for 30 minutes and is checked again after
repeated network errors.

You can change the route and parallelism under `Настройки -> Загрузка моделей`.
`Максимум скорости` uses up to 8 HTTP ranges and 32 Xet ranges; `Баланс` and
`Стабильный` reduce concurrency. To force direct mode from the environment:

```bash
PRETTY_LISTENER_HF_DOWNLOAD_MODE=direct pretty-listener
```

During a model download the chat, search, and export remain available. `Stop` cancels
the current transfer without deleting partial data; starting it again shows and reuses
the saved progress. Only one model is downloaded at a time.

Ollama can still be used as an optional summary backend:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama serve
ollama pull qwen3:4b-instruct-2507-q4_K_M
```

You can also pull any other Ollama tag from the summary catalog manually, then select
the Ollama backend in settings. For example:

```bash
ollama pull qwen3:8b-q4_K_M
ollama pull gemma3:4b-it-q4_K_M
ollama pull phi4-mini:3.8b-q4_K_M
```

Create a virtual environment and install the app:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

## Windows Prerequisites

Use Windows 10/11, Python 3.10+, and install FFmpeg so `ffmpeg.exe` and
`ffprobe.exe` are available in `PATH` for media import.

Create a virtual environment and install the app with the Windows audio extra:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[windows]"
```

Pretty Listener records Windows microphones and system output through WASAPI.
If microphone capture does not start, check Windows privacy settings and allow
desktop apps to access the microphone. App data, logs, models, and SQLite are
stored under:

```text
%LOCALAPPDATA%\Pretty Listener\
```

## macOS Prerequisites

Use macOS 13 or newer and Python 3.10+ for development. Install the native audio
dependencies with the macOS extra:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[macos]"
```

On first live capture, allow Pretty Listener under `System Settings -> Privacy &
Security -> Microphone` and `Screen & System Audio Recording`. Microphones continue
to work if system-audio permission is denied. App data is stored under:

```text
~/Library/Application Support/Pretty Listener/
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
approximate download size and memory use. The processing area shows engine (`XET` or
`HTTP`), route (`proxy` or `direct`), downloaded MB, speed, ETA, retries, and resumed
bytes. Loading an already downloaded model into memory does not expose a reliable
percent, so that stage is shown with elapsed time only.
Pretty Listener automatically prefers a CTranslate2-compatible CUDA GPU when one
is available; otherwise it falls back to `CPU · int8`. AMD/ROCm acceleration is
not enabled in this build, so AMD/Intel GPUs are diagnostic-only and use CPU
fallback.
Use the `⚙` settings button in the top-right toolbar to choose the transcription
model, compute device (`Авто`, `CPU`, or a CUDA GPU), and the worker-process limit.
Those settings are saved between app launches; `Авто` keeps the CUDA-first resolver.
The same settings window has a separate `AI / Саммери` zone with two tabs. `Модели`
uses the embedded/local GGUF path and stays fully local. `API` uses an
OpenAI-compatible Chat Completions provider such as OpenAI/ChatGPT, DeepSeek, Grok/xAI,
OpenRouter, or a custom base URL. The active tab is the active summary backend.
API summaries send the selected dialog transcript, including timestamps and speaker
names, to the external provider. API keys are saved locally in `settings.json` and are
masked in the UI, but they are not encrypted.
If Ollama is installed or its local service is already responding, the settings window
also shows optional Ollama controls; otherwise Ollama is hidden and old saved Ollama
settings fall back to embedded GGUF. STT and GGUF use the same resumable model download
service. Exact GGUF filenames are downloaded directly; for the other catalog entries,
file discovery and transfer happen in the spawned download process using the selected
network route.
If you download a GGUF model yourself, use `Локальный GGUF` in the same settings zone
and select the `.gguf` file wherever it is stored. Pretty Listener saves only the file
path and does not copy the model into its own cache; if the file is moved, choose it
again. Keep the selected catalog model close to the external file size/family so the
context and memory estimates remain reasonable.
Next to the AI model selector, `Открыть GGUF` opens a direct GGUF download URL when
Pretty Listener knows a stable filename, otherwise it opens the model repository page.
`Копировать URL` copies the same URL. For example, Gemma 3 4B points directly to the
browser-friendly `resolve/main/gemma-3-4b-it-IQ4_NL.gguf?download=true` link.
Summary models are listed by increasing resource cost with parameter counts, from
`Phi-4-mini 3.8B` and `Qwen3 4B Instruct` up to `Gemma 3 12B` and `Qwen3 14B`.
If a selected LLM looks too heavy for the detected RAM/VRAM, Pretty Listener warns
before applying the setting; the warning is not a hard block.
When you change the model in settings, Pretty Listener can ask whether to download and
prepare it immediately. If you skip that step, or if the download fails, the same
download/load preflight runs before `Start` or `Распознать`.
If your environment uses a SOCKS proxy, Pretty Listener normalizes proxy URLs such as
`socks://127.0.0.1:12334/` to `socks5://127.0.0.1:12334/` before HuggingFace downloads.
Text transcription runs in worker processes. In settings, `Процессы STT` is the
target maximum. Media import starts with one active transcription worker and then
ramps up one worker at a time until it reaches that target. If the process pool is
killed by an out-of-memory event, Pretty Listener rolls back to the last stable
worker count, requeues unsaved turns, and continues with already saved phrases kept
in the dialog. Limit the target with:

```bash
PRETTY_LISTENER_TRANSCRIPTION_WORKERS=2 pretty-listener
```

For experiments only, you can disable the soft RAM warning and legacy safe
recommendation path:

```bash
PRETTY_LISTENER_ALLOW_UNSAFE_WORKERS=1 pretty-listener
```

## Development Checks

Run development commands from the `desktop` directory. The core unit tests avoid
GUI and Whisper model downloads:

```bash
python -m unittest discover -s tests
```

The executable entrypoint also exposes package diagnostics that never downloads a
model:

```bash
pretty-listener --version
pretty-listener --self-test --data-dir /tmp/pretty-listener-self-test
```

## Production Releases

Release payloads use Python 3.11 and PyInstaller. PyInstaller is not a cross-compiler,
so each build must run natively on its target OS. The release is unsigned: Windows may
show SmartScreen, and macOS Gatekeeper may require the user to explicitly open the app.
The macOS bundle receives only an ad-hoc signature and is not notarized.

The tracked icon master is used for the Qt window, taskbar/dock, README, installers,
desktop entry, and application bundles. To refresh its derived formats after replacing
the master, run:

```bash
python packaging/prepare_icons.py \
  --source packaging/assets/pretty-listener-1024.png \
  --destination packaging/assets
```

Release builders generate their own icon copies under `.build/` and do not modify the
tracked assets. Place `ffmpeg`/`ffprobe` under the target path documented in
`packaging/vendor/README.md`, then replace the placeholders in
`packaging/ffmpeg-manifest.json` with the exact archive URLs, source URL, build
configuration, and SHA-256 values. A release build deliberately stops if the manifest
or extracted binaries do not match. Models are never bundled.

Run the native builders from a clean working tree:

```powershell
# Windows x64, from PowerShell with Python 3.11 and Inno Setup 6
packaging\build-windows.ps1
```

```bash
# Linux x86_64; Docker builds inside fixed Ubuntu 22.04
packaging/build-linux.sh

# macOS: run on each native architecture
packaging/build-macos.sh arm64
packaging/build-macos.sh x86_64
```

The Linux AppImage build additionally needs the pinned `linuxdeploy` executable
described in `packaging/vendor/README.md`. Each builder runs the complete test suite,
builds the platform payload, and executes packaged `--self-test` from the finished
setup/deb/AppImage/dmg or standalone executable. Linux package tests run Qt through
the real `xcb` plugin under Xvfb. Artifacts and visible `self-test-*.json` reports are
placed in `dist/release/<version>/`.

After copying all native artifacts and `self-test-*.json` reports into the same release
directory, finalize it:

```bash
packaging/finalize-release.sh
```

The finalizer requires all six artifacts and six successful frozen self-test reports,
then writes `SHA256SUMS` and `release-manifest.json`. The manifest also records the
verified FFmpeg binary/source URLs and hashes. The expected distributable files are:

```text
PrettyListener-<version>-windows-x64-setup.exe
PrettyListener-<version>-windows-x64.exe
pretty-listener_<version>_amd64.deb
PrettyListener-<version>-x86_64.AppImage
PrettyListener-<version>-macos-arm64.dmg
PrettyListener-<version>-macos-x86_64.dmg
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
Use the search field on the right side of the `Чат` / `Собеседники` /
`Скачивание` / `Саммери` tab row to find words or phrases in the current dialog
and move between matches with the arrow buttons.

The `Саммери` tab prepares a structured Russian summary of the selected dialog:
`Кратко`, `Основные темы`, `Решения`, `Задачи`, `Открытые вопросы`, and
`Риски/важные замечания`. The summary pipeline first extracts grounded facts,
then merges duplicates, then polishes the final Markdown. Long dialogs are split into
conservative chunks that leave room for the prompt and model answer. Results are
validated before saving: incomplete sections, truncated model output, repetition loops,
and weakly grounded over-generalizations are rejected and retried once.
The progress bar is determinate during summary generation: model loading is scaled into
the first part of the bar, fact extraction advances by chunk count, and reduce/polish
stages use fixed later milestones.
If the model over-runs the token limit while merging extracted facts, Pretty Listener
falls back to a local deterministic fact compaction step and continues to the final
summary instead of aborting the whole job.
If final Markdown polishing still produces a truncated answer, Pretty Listener falls
back to a deterministic six-section Markdown summary rendered from the reduced facts.
Each accepted summary is saved as a new version instead of overwriting older results.
The embedded GGUF backend runs the LLM in a separate worker process so an LLM failure
does not take down the PySide window.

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
Speaker-turn cutting uses Silero VAD hysteresis, overlapping WeSpeaker ONNX embeddings,
speaker-change debounce, and a second clustering pass over the complete batch. A single
quiet 30 ms frame no longer cuts a speech region. Cutting is intentionally sticky: short
or weak voiceprint fragments are
kept with the current speaker unless there is strong evidence of a different stable
speaker. This produces more complete chat bubbles and fewer unlabeled short phrases,
at the cost of occasional conservative merges.
After each imported file, Pretty Listener runs a residual unknown repair pass. Confident
unknown voiceprints are matched against current-dialog speakers first; weak unknowns can
inherit a dominant nearby speaker when there is no stronger voiceprint evidence for
someone else.
The import progress bar is based on real processing stages: audio extraction, speech
scan, voiceprint windows, speaker-turn cutting, transcription, and saving. Recognized
turns are saved and appended to the chat as soon as the next chronological turn is
ready, so long files fill the dialog gradually instead of appearing only at the end.
Multiple speaker turns from the same completed batch or media file can be transcribed
in parallel; a `turn_index` reorder buffer guarantees that SQLite row IDs and live chat
insertion remain chronological even when worker 3 finishes before worker 1. During
import, the transport buttons
switch to file control mode: `Ⅱ` pauses after currently running turn jobs finish, `●`
continues, and `■` stops queued work while keeping already saved phrases.
If one turn fails, the error is logged and the remaining queued turns continue.

During live recording, the blue/red meters still mean "audio activity". The separate
`Обработка` meter shows finite background jobs for completed batches, including
speaker-turn analysis, transcription progress, and the current processing queue.

Remote turn boundaries use the 256-dimensional WeSpeaker ResNet34-LM ONNX speaker
embedding. The approximately 27 MB model is downloaded once on first remote analysis
and cached under the Pretty Listener data directory; if it cannot be loaded, the v2
local extractor remains the fallback. Each new confirmed phrase stores both its neural
embedding and the compatible v2 MFCC/pitch voiceprint. The v2 vector links the first
neural sample to an existing speaker, then later calls can match that speaker directly
with WeSpeaker even when the microphone or channel changed. No raw audio is retained.
This is substantially stronger than the original lightweight-only clustering, but it
is still not biometric identification and cannot reliably separate strictly overlapping
speech.
Uncertain remote phrases still save their per-utterance voiceprint in
`utterance_voiceprint`. Confirmed speaker profiles are stored separately in
`speaker_voiceprint`; context-only assignments are never promoted into the confirmed
profile. Context repair runs after the complete file/live batch is inserted, not after
each out-of-order worker result, so incomplete neighbours cannot contaminate a speaker.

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
dialog_summary(id, dialog_id, model_name, model_label, prompt_version, summary_text, source_utterance_count, created_at, completed_at)
app_metadata(key, value, updated_at)
```

Remote utterances store `speaker_id`; self/microphone utterances do not. When several
detected speakers are merged in the `Собеседники` tab, old rows remain in the database,
but chat history resolves them through the canonical speaker and displays the chosen
name. `Удалить метку` removes the selected speaker label and confirmed speaker
voiceprints, but keeps the transcript text and per-utterance voiceprints.

## Audio Device Notes

On Linux, Pretty Listener uses:

```bash
pactl list short sources
pactl subscribe
parec --device <source>
```

If an audio device is connected after pressing Start, the app should pick it up within a couple of seconds. Suspended devices are still opened because PulseAudio can activate them once `parec` starts reading.

On Windows, Pretty Listener uses WASAPI input devices for `self` and WASAPI
loopback input devices for `remote`. Device changes are reconciled every couple
of seconds while listening. If one device fails to open, the other devices keep
running and the failed device is retried on a later reconciliation.
