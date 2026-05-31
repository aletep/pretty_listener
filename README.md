# Pretty Listener

Pretty Listener is a Linux-first desktop app that listens to microphone input and system output in parallel, detects speech segments, recognizes them locally with Whisper, stores transcript rows in SQLite, and displays the conversation as a chat.

## What MVP Does

- Captures all current PulseAudio sources:
  - `self`: microphone/input sources
  - `remote`: output monitor sources ending in `.monitor`
- Watches PulseAudio device changes and starts/stops capture workers while listening.
- Splits each stream independently with WebRTC VAD.
- Ends an utterance after 3 seconds of silence.
- Shows two activity meters under the toolbar:
  - blue: aggregated audio inputs
  - red: aggregated audio outputs
- Transcribes completed utterances with `faster-whisper` on CPU using `small` + `int8`.
- Stores recognized text, timestamps, and the PulseAudio device name in SQLite.
- Shows remote speech on the left and self speech on the right.

## Linux Prerequisites

Install Python tooling and PulseAudio utilities if they are missing:

```bash
sudo apt update
sudo apt install python3-venv python3-pip pulseaudio-utils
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

## Development Checks

The core unit tests avoid GUI and Whisper dependencies:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

## Data

The SQLite database is created at:

```text
~/.local/share/pretty_listener/transcripts.sqlite3
```

Raw audio is not persisted. Temporary WAV files are removed after transcription.

## Audio Device Notes

Pretty Listener uses:

```bash
pactl list short sources
pactl subscribe
parec --device <source>
```

If an audio device is connected after pressing Start, the app should pick it up within a couple of seconds. Suspended devices are still opened because PulseAudio can activate them once `parec` starts reading.
