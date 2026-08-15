# Live replay: counterfactual pre-change policies

Generated at `2026-08-10T21:15:36+00:00` with harness SHA-256
`b2bffb6d93e58f670ad0db8c140b14649194e47c2a1e38055b2ffce265967bf6`.

This is not an execution of the old source snapshot. The replay imports and
executes the current `config.py`, `segmentation.py`, `models.py` and
`live_session.py`, then explicitly applies the earlier policies: 3000 ms
endpoint, all fixture devices, no echo suppression, an unbounded virtual queue,
and modeled force-clear on Stop. Other related production files are captured as
current-worktree provenance but are not executed by this harness. The stored
pre-change hashes are comparison-only metadata and were not executed.

This makes the report a deterministic policy A/B reference. It is not evidence
of the historical GUI lifecycle: the Stop outcome is modeled, platform device
enumeration is replaced by fixture filtering, and one explicit virtual ASR
worker is used. Runtime user settings are not loaded and the report does not
claim that the installed app uses one worker.

## Measurement scope

The replay runs the production `AudioSegmenter`. It generates distinct,
deterministic PCM for each event; only the echo fixture reuses the same waveform
with a 120 ms delay. Oracle tokens measure structural ordering, loss and
duplication. There are no frozen speech recordings with reference transcripts in
the repository, so acoustic WER is not measured.

Source metrics are synthetic routing metrics:

- precision = correctly sourced hypothesis events / all hypothesis events;
- recall = references with a correctly sourced hypothesis / effective references;
- coverage = references with any hypothesis / effective references.

References present only on a device filtered by the selected-device policy are
excluded and counted separately. The overload scenario is excluded from every
acceptance aggregate and appears only under `summary.stress`. Final latency and
RTF distributions are conditional on delivered work; loss remains visible in
structural WER, source recall/coverage, overflow and delivered counts.

## Counterfactual 3000 ms result

| Metric | Result |
|---|---:|
| Scenarios | 10: 9 acceptance + 1 stress |
| Acceptance captured / offered / accepted / delivered batches | 21 / 21 / 21 / 20 |
| Endpoint macro median (median of scenario p50) | 3.005 s |
| Acceptance structural WER | 31.25% |
| Structural S / D / I | 0 / 3 / 7 |
| Duplicate rate | 11.54% |
| Source precision / recall / coverage | 96.15% / 95.83% / 95.83% |
| Modeled Stop-tail retention | 0.00% |
| Acceptance overflow | 0 |
| Stress peak outstanding backlog | 9 |
| Stress final latency p50 / p95 | 41.800 / 68.935 s |
| Stress virtual processing RTF p50 / p95 | 2.361 / 2.361 |
| Stress backlog-before-submit p50 / p95 / peak | 4.00 / 7.55 / 9 |

The missing delivered batch is the modeled Stop tail. Duplicate insertions come
from the exact echo leak and duplicate physical-device fixtures. These are
pipeline errors, not recognition errors.

## Explicit endpoint matrix

Every row uses the same replay-executed module snapshot, explicit virtual
worker count and counterfactual lifecycle policies. Defaults cannot alter these
runs.

| Endpoint | Pause-sweep batches | Pause endpoint p50 / p95 | Acceptance macro endpoint | Structural WER | Modeled tail retained |
|---:|---:|---:|---:|---:|---:|
| 1000 ms | 4 | 1.025 / 1.030 s | 1.025 s | 25.00% | 0.0% |
| 1500 ms | 3 | 1.510 / 1.510 s | 1.510 s | 25.00% | 0.0% |
| 3000 ms | 2 | 3.005 / 3.010 s | 3.005 s | 31.25% | 0.0% |

At 1000 ms the 1.1, 1.6 and 3.2-second pauses split. At 1500 ms the
1.1-second pause remains inside a batch while 1.6 and 3.2 seconds split. The
1500 ms option therefore removes about 1.5 seconds of endpoint delay relative
to 3000 ms while creating fewer short ASR jobs than 1000 ms.

## Canonical tracked fixtures

| Fixture | SHA-256 |
|---|---|
| `benchmark_fixtures/live_replay/counterfactual_endpoint_1000ms.json` | `90223d7b700e350056a1efd204f1dc26ea963e22f961788d87828fb83f22411f` |
| `benchmark_fixtures/live_replay/counterfactual_endpoint_1500ms.json` | `3bd0484d995c3e426cc07a8f1a6dfa11db79d0902c38e666de4c8747a826802f` |
| `benchmark_fixtures/live_replay/counterfactual_baseline_3000ms.json` | `e5d0cf4561c0011771c596959fa6954c4f696c94651c874ca3271a8a58bef751` |

The compact files are outside the ignored `results/` directory. They contain
schema-v4 executed-module and related-source provenance, the harness hash,
timestamp, explicit policies, aggregate denominators and per-scenario
distributions. The benchmark test reconstructs every fixture byte-for-byte.
Full traces and rendered reports are generated under
`results/live_replay_baseline_2026-08-10/`.

## Replay-executed production module SHA-256

- `config.py`: `712f2691aa5872dae89ff30a977d0d4178a032ff4b1c64ea6f61a8637af55e2a`
- `live_session.py`: `dd2dde4f9997dab8770d2c42775570496fe3919a0c786fb9440a90d401330b6b`
- `models.py`: `391ef2936e0828813ef6217444750ac8d1a333a7a23b65849ac8f70a208e90ea`
- `segmentation.py`: `99c449c29bdda09c4ccb338276a9d02ef1b9477db0445c6c2925287c57dc36f6`

## Related production source SHA-256 (captured, not executed)

- `app.py`: `3aec4c40a34317f5b9b0ebf713c9636eedd7e849fd662ec74c6515ac7218b660`
- `audio.py`: `a0b5442bb22fa541cc6d45ff8203db80db19eb7dfa82ceede4bf6350eb2c5373`
- `audio_macos.py`: `90e47a77187ecc2f6b5aa967f4f1385ccb0a7eb4007131e6d628b494d16ba534`
- `parakeet_transcription.py`: `7733811b97382b03be06df30c05a60adf57ded75870f8e3522f0903a97f8d325`
- `runtime.py`: `9c2e9e61dad03f0c62c333c5da0460c8bb8259e2d24be6d416267990a33203dc`
- `settings.py`: `0f101a97d007ffd3a3752c0d08438d9cbc1931f985ca0c71e1d0b4cc85767aff`
- `transcription.py`: `dfa20a064a28b707426bb892fb039604c32ec223ee26baf06da653b4174c7ded`
- `ui.py`: `5dba4e9a0e734fa384ab05737879d7a80e0d7e440858edb09c1fcbeddaa1eee0`

Pre-change comparison metadata is embedded in every counterfactual fixture.
`live_session.py` did not exist then; a `settings.py` digest was not captured.

## Reproduction

From the repository root, run all three explicit counterfactual reports:

```bash
cd desktop
.venv/bin/python -m pretty_listener.benchmark_live_replay \
  --silence-end-ms 1000 --workers 1 \
  --stop-behavior current_force_clear --device-policy all \
  --generated-at 2026-08-10T21:15:36+00:00 \
  --report-label counterfactual_pre_change_policies_current_engine_1000ms \
  --frozen-pre-change-hashes \
  --json-output results/live_replay_baseline_2026-08-10/baseline_endpoint_1000ms.json \
  --compact-json-output benchmark_fixtures/live_replay/counterfactual_endpoint_1000ms.json \
  --markdown-output results/live_replay_baseline_2026-08-10/COUNTERFACTUAL_ENDPOINT_1000MS.md

.venv/bin/python -m pretty_listener.benchmark_live_replay \
  --silence-end-ms 1500 --workers 1 \
  --stop-behavior current_force_clear --device-policy all \
  --generated-at 2026-08-10T21:15:36+00:00 \
  --report-label counterfactual_pre_change_policies_current_engine_1500ms \
  --frozen-pre-change-hashes \
  --json-output results/live_replay_baseline_2026-08-10/baseline_endpoint_1500ms.json \
  --compact-json-output benchmark_fixtures/live_replay/counterfactual_endpoint_1500ms.json \
  --markdown-output results/live_replay_baseline_2026-08-10/COUNTERFACTUAL_ENDPOINT_1500MS.md

.venv/bin/python -m pretty_listener.benchmark_live_replay \
  --silence-end-ms 3000 --workers 1 \
  --stop-behavior current_force_clear --device-policy all \
  --generated-at 2026-08-10T21:15:36+00:00 \
  --report-label counterfactual_pre_change_policies_current_engine \
  --frozen-pre-change-hashes \
  --json-output results/live_replay_baseline_2026-08-10/baseline_3000ms.json \
  --compact-json-output benchmark_fixtures/live_replay/counterfactual_baseline_3000ms.json \
  --markdown-output results/live_replay_baseline_2026-08-10/BASELINE_3000MS.md
```
