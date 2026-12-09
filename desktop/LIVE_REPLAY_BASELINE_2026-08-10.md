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
| `benchmark_fixtures/live_replay/counterfactual_endpoint_1000ms.json` | `4087329eb49ae7d0372610bb29704f953869148aa2df5be1f5116b456e0aa0e6` |
| `benchmark_fixtures/live_replay/counterfactual_endpoint_1500ms.json` | `a1d978814550511df811c8916cda8928004d9232daca5673c8492752a6d3a4ee` |
| `benchmark_fixtures/live_replay/counterfactual_baseline_3000ms.json` | `7d7c597f2be3ab2c3479e576caecd5f1df5f91c2cd3f14b045f5c2c58ba29e43` |

The compact files are outside the ignored `results/` directory. They contain
schema-v4 executed-module and related-source provenance, the harness hash,
timestamp, explicit policies, aggregate denominators and per-scenario
distributions. The benchmark test reconstructs every fixture byte-for-byte.
Full traces and rendered reports are generated under
`results/live_replay_baseline_2026-08-10/`.

## Replay-executed production module SHA-256

- `config.py`: `d595b99966324264a653e97fb25da71d167f89d2c653829befc783e99ee52f8a`
- `live_session.py`: `261b31adf928bf0991a125118c5e71986721d95d619091e4ce2f19f2dfaaf18b`
- `models.py`: `391ef2936e0828813ef6217444750ac8d1a333a7a23b65849ac8f70a208e90ea`
- `segmentation.py`: `e4ceac659486627c4ce7a0978aaa53c815302efb2a14bd07b02999e79ec61261`

## Related production source SHA-256 (captured, not executed)

- `app.py`: `3aec4c40a34317f5b9b0ebf713c9636eedd7e849fd662ec74c6515ac7218b660`
- `audio.py`: `cc4859fd87d83f9abd6708d5eb58c099243756a16ab74ceb8d42a04ef061a9d5`
- `audio_macos.py`: `90e47a77187ecc2f6b5aa967f4f1385ccb0a7eb4007131e6d628b494d16ba534`
- `parakeet_transcription.py`: `7733811b97382b03be06df30c05a60adf57ded75870f8e3522f0903a97f8d325`
- `runtime.py`: `a7ed4424dd8441f0fb4e7ea621227217f96dffcbff7f432edc0769f03525f9a1`
- `settings.py`: `3f3731c9da9d27253ce38d0e61d83a5910fa14aa8116da1d65c8c3f18aee5146`
- `transcription.py`: `7e9e00009e9a11ff0bebd4d57def51f3a08d2dff8dfb7d83635355287113ce71`
- `ui.py`: `b043a4a0d30f2b1eb72ba35492106e159b1fc8ccd56969eac9382e817b1dd604`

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
