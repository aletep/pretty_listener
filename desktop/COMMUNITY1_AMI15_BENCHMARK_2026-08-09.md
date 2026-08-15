# pyannote Community-1 vs legacy: paired AMI-15 benchmark

Date: 2026-08-09. Lower error is better.

## Outcome

The desktop media-import path now uses pinned `pyannote Community-1` for offline
speaker diarization and keeps the legacy Silero/WeSpeaker pipeline as its fallback.
Live capture remains on the lightweight legacy pipeline.

On the frozen 15-clip panel, Community-1 materially improves diarization and
speaker-attributed transcription while leaving the Whisper transcript unchanged:

| Metric | Legacy | Community-1 | Delta | Relative error reduction | Wins/ties/losses |
|---|---:|---:|---:|---:|---:|
| WER | 34.70% | 34.70% | 0.00 pp | 0.0% | 0/15/0 |
| WER without fillers | 31.75% | 31.75% | 0.00 pp | 0.0% | 0/15/0 |
| cpWER | 66.21% | 49.15% | -17.05 pp | 25.8% | 12/0/3 |
| Regular DER, 0.25 s collar, overlap ignored | 25.87% | 9.87% | -16.00 pp | 61.8% | 14/0/1 |
| Exclusive DER, 0.25 s collar, overlap ignored | 25.87% | 9.70% | -16.17 pp | 62.5% | 14/0/1 |
| Final UI-bubble DER, 0.25 s collar, overlap ignored | 24.35% | 15.56% | -8.79 pp | 36.1% | 12/2/1 |
| Strict regular DER, no collar, overlap included | 48.22% | 31.34% | -16.88 pp | 35.0% | 14/0/1 |

The standard paired bootstrap 95% intervals for the Community-minus-legacy delta are:

- cpWER: -27.34 to -7.25 percentage points;
- regular DER: -23.60 to -9.22 points;
- exclusive DER: -23.73 to -9.42 points;
- final UI DER: -14.04 to -4.33 points.

These intervals describe stability on this deliberately stratified panel. They are
not confidence intervals for the whole AMI corpus or for arbitrary real-world audio.

## Per-clip results

Every reference clip contains four speakers. `DER` below is the primary regular DER;
`cpWER` is speaker-attributed word error. The ASR word sequence is exactly identical
between both sides for every row.

| Clip | DER legacy → Community | cpWER legacy → Community | Community speakers | Outcome |
|---|---:|---:|---:|---|
| EN2002b, 705–780 s | 35.03% → 0.17% | 48.68% → 36.84% | 4 | win |
| EN2006a, 600–675 s | 50.84% → 4.26% | 71.19% → 53.11% | 4 | win |
| ES2003b, 1825–1900 s | 13.86% → 7.87% | 53.33% → 45.88% | 3 | win |
| ES2009a, 1145–1220 s | 53.78% → 34.69% | 58.62% → 50.00% | 3 | win |
| ES2010a, 265–340 s | 49.48% → 21.02% | 111.11% → 70.78% | 3 | win |
| ES2011b, 1295–1370 s | 45.43% → 3.73% | 85.98% → 37.69% | 3 | win |
| ES2013d, 1765–1840 s | 15.83% → 1.52% | 57.75% → 39.57% | 4 | win |
| ES2014c, 1945–2020 s | 9.49% → 2.13% | 35.83% → 37.80% | 4 | DER win, cpWER loss |
| ES2016d, 690–765 s | 5.90% → 23.45% | 35.19% → 62.23% | 4 | loss |
| IS1007d, 1875–1950 s | 50.42% → 21.14% | 90.68% → 36.65% | 4 | win |
| TS3003d, 770–845 s | 20.06% → 5.53% | 56.98% → 32.56% | 4 | win |
| TS3005d, 725–800 s | 2.52% → 1.57% | 65.33% → 65.67% | 4 | DER win, cpWER loss |
| TS3007b, 1985–2060 s | 15.95% → 9.66% | 65.23% → 49.10% | 3 | win |
| TS3010c, 1105–1180 s | 14.67% → 6.26% | 71.20% → 57.20% | 2 | win |
| TS3011c, 1405–1480 s | 25.45% → 18.74% | 83.20% → 51.95% | 2 | win |

Community-1 estimated the exact four-speaker count on 8/15 clips versus 6/15 final
streams for legacy. Its speaker-count MAE fell from 1.13 to 0.60, while signed bias
improved from -1.00 to -0.60 speakers. Community still under-counts speakers on seven
clips, and ES2016d is a clear regression; the result is not perfect or universal.

## Paired protocol

- Dataset: 15 distinct AMI meetings, numeric series, and participant components.
- Audio: 15 clips x 75 seconds = 1,125 seconds (18.75 minutes), 16 kHz mono PCM.
- Reference: official AMI manual word XML and manual-segment RTTM.
- Panel: 3 unseen, 10 seen, and 2 AMI-metadata `unknown` meetings; overlap spans
  3.14–43.27% by the diagnostic word-timeline definition.
- Reference size: 3,504 timed XML word elements, normalized to 3,548 scoring tokens.
- ASR: Whisper `turbo`, CPU/int8, one worker. A clip was decoded exactly once to a
  checksum-pinned timed-word artifact, then that same artifact was attributed by both
  diarization pipelines. All 15 normalized transcripts and WER edit counts match.
- Diarization: Community regular overlap-aware output is used for primary DER;
  Community exclusive output assigns each word to one chat speaker. Legacy has only
  one timeline, so its regular and exclusive comparators are identical.
- Speaker storage: policy `community-authoritative-injective-v1` prevents different
  Community clusters from being automatically matched or merged into one speaker.
  All 51 detected/attributed Community clusters retained 51 distinct final streams;
  collapse, unassigned, and conflict diagnostics are zero.
- Each clip uses an isolated fresh SQLite database. This tests anonymous diarization,
  not recognition of a person's identity across separate recordings.

## Runtime

The attribution-only rerun (the shared Whisper artifacts already existed) took:

- legacy diarization: 125.38 s total, RTF 0.111;
- Community-1: 868.92 s total, RTF 0.772.

Every clip ran in a separate cold process for crash isolation and resumability, so
Community loads once per clip here. The desktop process keeps its Community worker
alive across files; this benchmark is therefore not steady-state folder-import latency.

## Reproducibility and integrity

- Community model revision:
  `3533c8cf8e369892e6b79ff1bf80f7b0286a54ee`.
- Community runtime: `pyannote.audio 4.0.7`, `torch/torchaudio 2.8.0+cpu`,
  `torchcodec 0.7.0`, Python 3.10.12.
- A/B schema: 4.
- Runtime source inventory: 16 files, SHA256
  `e8cb0efb96c3ebefdaea531ce52917a94e9adde34e6e65f06706c245632c2780`.
- Declared A/B plan SHA256:
  `782286f5dad76cf1a63d4ffc1fff982e2485387894ee001454b872864ed104f7`.
- Frozen panel manifest SHA256:
  `bbb7a850e7bc137eb6de4a436b7688564f086f020a9884fd8cb1f82da0f1554b`.
- Timed-word artifact inventory SHA256:
  `021688e699f27106c029d90d600b03ed6363cb891b25961c3fce17b7ffa9b267`.
- Machine-readable comparison SHA256:
  `a459a6ca6bca64512c1d32fb26335768e164633e5da3369c43fb91ec74440be3`.
- Final output root:
  `/tmp/pretty-listener-ami-15-community1-final-v4`.
- Verification: 331 desktop tests passed; source self-test passed and reported the
  pinned Community model ready; `py_compile` and `git diff --check` passed.

The saved timed-word artifacts make the attribution comparison reproducible. A fresh
Whisper decode is not guaranteed bit-for-bit because the artifact metadata records the
model label/settings but not every package and Whisper snapshot hash.

## Implementation notes

The integration includes a version-pinned, offline Community sidecar; regular and
exclusive activity persistence; authoritative-cluster preservation; safe stop/OOM and
legacy fallback behavior; fail-closed metadata persistence; Community-safe speaker
rebuild behavior; complete-link duplicate repair; package/license notices; and a
schema-v4 paired benchmark harness that validates all transitive runtime source hashes.
