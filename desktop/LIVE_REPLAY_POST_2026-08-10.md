# Live replay: post-policy result

Generated at `2026-08-10T21:15:36+00:00` from the same replay-executed module
snapshot and with the same harness SHA-256
`b2bffb6d93e58f670ad0db8c140b14649194e47c2a1e38055b2ffce265967bf6`
as the counterfactual reports. Related production files are captured as
current-worktree provenance but are not executed by this replay harness.

The explicit post-policy configuration is:

- 1500 ms endpoint;
- one modeled primary microphone and one modeled primary loopback;
- production `LiveEchoGuard` on the exact delayed-copy fixture;
- modeled Stop drain/flush;
- production per-device scheduler with two pending batches plus one active;
- one explicit virtual ASR worker; runtime user settings are not loaded.

This is a deterministic structural replay, not a full GUI/device run and not an
acoustic ASR benchmark. Device enumeration, the GUI Stop lifecycle and model
execution are not replayed. Source attribution uses synthetic capture routing;
100% here does not establish reliable separation on real microphones, speakers
or rooms.

## Acceptance comparison

The first comparison shows the full earlier-policy bundle at 3000 ms versus the
post-policy bundle at 1500 ms. Both execute the same four current module hashes;
the related production files are hash-only provenance.

| Metric | Counterfactual 3000 ms | Post policy 1500 ms | Change |
|---|---:|---:|---:|
| Captured / offered / accepted / delivered batches | 21 / 21 / 21 / 20 | 23 / 22 / 22 / 22 | tail and echo handled explicitly |
| Endpoint macro median | 3.005 s | 1.510 s | −1.495 s |
| Structural WER | 31.25% | 0.00% | −31.25 pp |
| Structural S / D / I | 0 / 3 / 7 | 0 / 0 / 0 | structural loss/duplicates removed |
| Duplicate rate | 11.54% | 0.00% | −11.54 pp |
| Source precision / recall / coverage | 96.15% / 95.83% / 95.83% | 100% / 100% / 100% | synthetic fixture only |
| Modeled Stop-tail retention | 0.00% | 100.00% | +100 pp |
| Acceptance overflow | 0 | 0 | unchanged |

At the same 1500 ms endpoint, the counterfactual all-device/no-echo/force-clear
policy has 25.00% structural WER while the post policy has 0.00%. The normal
six-batch primary mic/monitor workload has no overflow and no structural loss.
One of 23 captured post-policy acceptance batches is the verified exact-copy mic
echo, suppressed before scheduling; all 22 offered batches are delivered.

These improvements are pipeline-structure results. They must not be read as an
improvement in recognition WER because the virtual transcriber returns oracle
tokens and acoustic WER remains unmeasured.

## Separate overload stress

The stress comparison uses the same 1500 ms endpoint on both sides, one primary
mic/monitor pair and a deliberately slow virtual transcriber. It is excluded
from acceptance aggregates.

| Metric | Unbounded counterfactual | Bounded post policy |
|---|---:|---:|
| Captured / offered / accepted / delivered | 10 / 10 / 10 / 10 | 10 / 10 / 8 / 8 |
| Peak total outstanding | 8 | 6 |
| Peak pending per device | unbounded / not recorded | 2 |
| Explicit overflow | 0 | 2 |
| Source precision / recall / coverage | 100% / 100% / 100% | 100% / 80% / 80% |
| Structural WER | 0.00% | 20.00% (2 deletions) |
| Final latency p50 / p95 | 30.250 / 50.095 s | 25.350 / 38.445 s |
| Backlog-before-submit p50 / p95 / peak | 3.50 / 6.55 / 8 | 3.50 / 5.55 / 6 |

Post-policy final latency is conditional on the eight retained events, so its
lower value is not presented as a free quality gain. The two rejected batches
remain explicit as overflow, deletions and 80% source recall/coverage. Under
normal load the same cap has zero overflow.

## Canonical tracked fixture

`benchmark_fixtures/live_replay/post_policy_1500ms.json` has SHA-256
`c5a585c3a8f62d345183d442f5376280573c54c1ea95c6b5e376400ce44d393c`.
It is a schema-v4 fixture stored outside the ignored results directory. The
benchmark test reconstructs it byte-for-byte. Full traces and the generic
rendered report are under `results/live_replay_baseline_2026-08-10/`.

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

## Reproduction

From the repository root:

```bash
cd desktop
.venv/bin/python -m pretty_listener.benchmark_live_replay \
  --silence-end-ms 1500 --workers 1 \
  --stop-behavior drain_flush --device-policy primary_pair \
  --echo-deduplication --max-pending-batches 2 \
  --generated-at 2026-08-10T21:15:36+00:00 \
  --report-label post_policy_current_engine \
  --json-output results/live_replay_baseline_2026-08-10/post_policy_1500ms.json \
  --compact-json-output benchmark_fixtures/live_replay/post_policy_1500ms.json \
  --markdown-output results/live_replay_baseline_2026-08-10/POST_POLICY_1500MS.md
```
