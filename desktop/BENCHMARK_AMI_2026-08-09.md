# Legacy ONNX AMI benchmark (pre-Community-1) — 2026-08-09

This historical report records the legacy Silero/WeSpeaker desktop-pipeline evaluation performed against
official AMI mixed-headset audio and manual annotations. The reusable evaluator is
`benchmark_ami.py`; every JSON result records input hashes and runtime settings.

## Protocol

- Audio: AMI `Mix-Headset.wav`, converted/cropped to mono PCM16 at 16 kHz.
- Transcript reference: official AMI manual word XML.
- Diarization reference: word-bounded RTTM generated from the same manual XML with a
  documented 0.5-second same-speaker merge gap.
- WER: case/punctuation-normalized word error rate.
- cpWER: concatenated minimum-permutation speaker-attributed WER.
- DER: optimal one-to-one speaker mapping, 0.25-second collar, reference overlap
  ignored. Miss, false alarm, and speaker confusion are included.
- `UI DER`: the same metric over final word-bounded chat bubbles. Planned DER is the
  primary diarization metric because chat bubbles intentionally omit silence.
- Development and validation recordings were used for iteration. `IS1009a` was chosen,
  downloaded, cropped, hashed, and frozen before the final code was run on it. No code
  or threshold was changed after seeing that result.

Official sources:

- AMI corpus: <https://groups.inf.ed.ac.uk/ami/corpus/>
- Manual annotations: <https://groups.inf.ed.ac.uk/ami/AMICorpusAnnotations/ami_public_manual_1.6.2.zip>
- License (CC BY 4.0): <https://groups.inf.ed.ac.uk/ami/corpus/license.shtml>

## Final results

| Split | Recording | Duration | Reference words | Speech overlap | WER | WER without fillers | cpWER | DER | UI DER | Detected clusters | Final labels |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Dev | ES2002a, 52.343–177.384 s | 125.04 s | 306 | 5.04% | 25.82% | 19.06% | 28.43% | 9.86% | 20.35% | 4 | 4 |
| Validation | ES2004a, 779.790–862.300 s | 82.51 s | 312 | 20.23% | 22.12% | 19.54% | 23.72% | 2.40% | 4.41% | 4 | 4 |
| Frozen final | IS1009a, 480.000–580.000 s | 100.00 s | 385 | 27.86% | 34.81% | 31.79% | 38.96% | 7.87% | 9.49% | 4 | 3 + unknown |

The final holdout is deliberately difficult and highly overlapped. Its fourth reference
speaker has 16.83 seconds of speech, but only 0.04 seconds are non-overlapping. A
single-channel representation that permits only one active speaker cannot recover or
attribute both simultaneous word streams perfectly. The extra detected cluster around
82.7–83.7 seconds was conservatively left `unknown` instead of being promoted to a
global speaker.

## Iterations retained

1. Separated local change detection (`0.72` cosine) from recording-wide identity
   reclustering (`0.28`). This reduced severe fragmentation to four clusters on both
   development recordings.
2. Corrected the neural window boundary origin by 0.5 seconds and prevented the
   coalescer/storage repair stages from erasing short acoustically distinct turns.
3. Added media-specific local-label viability and prevented neural-only/orthogonal
   unknown utterances from being absorbed by context.
4. Transcribed bounded recordings once with Whisper word timestamps, then attributed
   words to speaker turns. Connected quiet word chains can recover into nearby speech;
   isolated distant text remains explicitly unknown.
5. Selected `beam_size=2` on development data and confirmed it on validation. The
   multilingual auto-language behavior remains enabled.
6. Calibrated a more sensitive Silero VAD only for complete offline media
   (`speech=0.35`, `silence=0.15`, start confirmation 90 ms). Live microphone VAD is
   unchanged.
7. Added a five-minute whole-file limit, long-file/per-turn fallback, OOM retry,
   immediate cancellation, stale-callback generations, and chronological result
   accounting.
8. Rebuilt-speaker operations now prefer current WeSpeaker vectors deterministically,
   preserve quality/context metadata, and use the same recording-wide clustering
   thresholds.

The original ES2002a run produced 31 local clusters for four people and SQLite finally
collapsed all 30 utterances to one speaker. Its WER was 28.76%, cpWER 48.37%, and
its original segment-reference DER report was 34.70%. Re-scoring the saved baseline
turns against the final word-bounded RTTM gives 37.26%. The final dev run produced four
clusters/four labels, WER 25.82%, cpWER 28.43%, and DER 9.86%. Per-turn STT originally took
330.34 seconds; the final complete pipeline took 58.32 seconds on the same CPU-class
environment.

## Reproducibility

Runtime:

- Python 3.10.12
- faster-whisper 1.2.1
- CTranslate2 4.8.1
- ONNX Runtime 1.23.2
- NumPy 2.2.6
- Whisper `turbo`, CPU int8, one worker
- WeSpeaker ResNet34-LM ONNX

Input SHA256:

| Recording | WAV SHA256 | RTTM SHA256 |
|---|---|---|
| ES2002a | `d32f2cc60936d414acdf17071410a6dc5116245e8df73071c45597ca08cdcaea` | `3153efc675b16b7c47c6e49a3b48602613b3dfcf0ca16f590fb7541176c0f0b2` |
| ES2004a | `e71512283c6c54c141bfff88666a047b3245344dd92caffecd2ba435fb95b5e1` | `9869c6146c2fd9595403edb36c2caeda65c12ffa2c0af4ce48d6814b673fd5a9` |
| IS1009a | `caf8fb44623a995c60a9c8695a3426d1b44b9fee709f21c569c7581bd7af47a2` | `0313d04e2907485190004a2083dd6401b7f01759dca853608e79225cfcaa7f20` |

Result JSON SHA256:

- ES2002a: `54ed79db33848396069f769536fc2539f6afeb8467143941189eed8165f85900`
- ES2004a: `e29a0eff6a9ea77026124488d1ff9e0496ff53c8bf3e9b68bac1bacec68232b6`
- IS1009a: `b6eda1306b43d6007b7a2b6346f76905e6423446f329585bead66d8a3a76650f`

Verification at the time of this pre-Community benchmark: 280 desktop tests passed. `git diff --check` and Python bytecode
compilation passed. The benchmark also ran successfully through its direct source-file
entrypoint in diarization-only mode.

## Remaining ceiling

This is a substantial improvement, not an honest claim of an ideal/zero-error system.
The largest remaining errors come from simultaneous single-channel speech, Whisper
deletions on dense conversational English, and voices with almost no clean solo audio.
A material next step requires an overlap-capable data model and separation/overlap-aware
diarization, evaluated on more languages and noisy real-world recordings; another
threshold pass over these same AMI clips would be overfitting rather than progress.
