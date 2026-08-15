from __future__ import annotations

import json
from pathlib import Path

import pytest

from pretty_listener.benchmark_live_replay import (
    BENCHMARK_SCHEMA_VERSION,
    DEVICE_POLICY_ALL,
    DEVICE_POLICY_PRIMARY_PAIR,
    EXECUTED_MODULE_FILES,
    FROZEN_PRE_CHANGE_SOURCE_HASHES,
    FROZEN_PRE_CHANGE_SOURCE_NOTES,
    RELATED_PRODUCTION_SOURCE_FILES,
    STOP_BEHAVIOR_DRAIN_FLUSH,
    STOP_BEHAVIOR_FORCE_CLEAR,
    CapturedEvent,
    ReferenceEvent,
    ReplayPolicy,
    ReplayScenario,
    benchmark_harness_hash,
    build_replay_scenarios,
    build_report,
    compact_report,
    evaluate_scenario,
    executed_module_hashes,
    live_source_hashes,
    main,
    related_production_source_hashes,
    word_error_counts,
)


_CANONICAL_GENERATED_AT = "2026-08-10T21:15:36+00:00"
_CANONICAL_FIXTURE_CASES = (
    (
        "counterfactual_endpoint_1000ms.json",
        {
            "report_label": "counterfactual_pre_change_policies_current_engine_1000ms",
            "silence_end_ms": 1_000,
            "workers": 1,
            "stop_behavior": STOP_BEHAVIOR_FORCE_CLEAR,
            "device_policy": DEVICE_POLICY_ALL,
            "echo_deduplication": False,
            "max_pending_batches": None,
            "comparison_reference_hashes": FROZEN_PRE_CHANGE_SOURCE_HASHES,
            "comparison_reference_notes": FROZEN_PRE_CHANGE_SOURCE_NOTES,
        },
    ),
    (
        "counterfactual_endpoint_1500ms.json",
        {
            "report_label": "counterfactual_pre_change_policies_current_engine_1500ms",
            "silence_end_ms": 1_500,
            "workers": 1,
            "stop_behavior": STOP_BEHAVIOR_FORCE_CLEAR,
            "device_policy": DEVICE_POLICY_ALL,
            "echo_deduplication": False,
            "max_pending_batches": None,
            "comparison_reference_hashes": FROZEN_PRE_CHANGE_SOURCE_HASHES,
            "comparison_reference_notes": FROZEN_PRE_CHANGE_SOURCE_NOTES,
        },
    ),
    (
        "counterfactual_baseline_3000ms.json",
        {
            "report_label": "counterfactual_pre_change_policies_current_engine",
            "silence_end_ms": 3_000,
            "workers": 1,
            "stop_behavior": STOP_BEHAVIOR_FORCE_CLEAR,
            "device_policy": DEVICE_POLICY_ALL,
            "echo_deduplication": False,
            "max_pending_batches": None,
            "comparison_reference_hashes": FROZEN_PRE_CHANGE_SOURCE_HASHES,
            "comparison_reference_notes": FROZEN_PRE_CHANGE_SOURCE_NOTES,
        },
    ),
    (
        "post_policy_1500ms.json",
        {
            "report_label": "post_policy_current_engine",
            "silence_end_ms": 1_500,
            "workers": 1,
            "stop_behavior": STOP_BEHAVIOR_DRAIN_FLUSH,
            "device_policy": DEVICE_POLICY_PRIMARY_PAIR,
            "echo_deduplication": True,
            "max_pending_batches": 2,
        },
    ),
)


def _scenario(name: str):
    return next(item for item in build_replay_scenarios() if item.name == name)


def test_replay_covers_every_required_live_scenario() -> None:
    names = {item.name for item in build_replay_scenarios()}

    assert names == {
        "self_only",
        "remote_only",
        "alternating_self_remote",
        "simultaneous_overlap",
        "pause_sweep_0_6_1_1_1_6_3_2",
        "remote_echo_into_mic",
        "duplicate_devices",
        "stop_tail_flush",
        "normal_transcriber_load",
        "slow_transcriber_backlog",
    }


@pytest.mark.parametrize(
    ("endpoint_ms", "expected_batches", "expected_p50", "expected_p95"),
    (
        (3_000, 2, 3.005, 3.0095),
        (1_500, 3, 1.51, 1.51),
        (1_000, 4, 1.025, 1.03),
    ),
)
def test_pause_sweep_explicit_endpoint_matrix(
    endpoint_ms: int,
    expected_batches: int,
    expected_p50: float,
    expected_p95: float,
) -> None:
    result = evaluate_scenario(
        _scenario("pause_sweep_0_6_1_1_1_6_3_2"),
        policy=ReplayPolicy(silence_end_ms=endpoint_ms),
    )

    assert result["batch_count"] == expected_batches
    assert result["endpoint_latency_seconds"]["p50"] == pytest.approx(
        expected_p50, abs=0.001
    )
    assert result["endpoint_latency_seconds"]["p95"] == pytest.approx(
        expected_p95, abs=0.001
    )


def test_self_and_remote_overlap_remain_separate_sources() -> None:
    result = evaluate_scenario(
        _scenario("simultaneous_overlap"),
        policy=ReplayPolicy(silence_end_ms=1_500),
    )

    assert result["batch_count"] == 2
    assert {item["source"] for item in result["batches"]} == {"self", "remote"}
    assert result["source_attribution"]["precision_percent"] == 100.0
    assert result["source_attribution"]["recall_percent"] == 100.0
    assert result["source_attribution"]["coverage_percent"] == 100.0
    assert result["missing_event_ids"] == []


def test_distinct_overlapping_voices_are_not_misclassified_as_echo() -> None:
    result = evaluate_scenario(
        _scenario("simultaneous_overlap"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            echo_deduplication=True,
        ),
    )

    assert result["scheduled_batch_count"] == 2
    assert result["dropped_batches"]["echo_guard"] == 0
    assert result["source_attribution"]["recall_percent"] == 100.0


def test_current_echo_policy_exposes_wrong_source_duplicate() -> None:
    result = evaluate_scenario(
        _scenario("remote_echo_into_mic"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            echo_deduplication=False,
        ),
    )

    assert result["duplicate_events"] == 1
    assert result["source_attribution"]["confused_hypothesis_events"] == 1
    assert result["source_attribution"]["precision_percent"] < 100.0
    assert result["source_attribution"]["recall_percent"] == 100.0
    assert result["source_attribution"]["coverage_percent"] == 100.0


def test_echo_dedup_policy_removes_only_mic_leak() -> None:
    result = evaluate_scenario(
        _scenario("remote_echo_into_mic"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            echo_deduplication=True,
        ),
    )

    assert result["duplicate_events"] == 0
    assert result["source_attribution"]["precision_percent"] == 100.0
    assert result["source_attribution"]["recall_percent"] == 100.0
    assert result["source_attribution"]["coverage_percent"] == 100.0
    assert result["missing_event_ids"] == []


def test_all_device_policy_quantifies_duplicate_capture() -> None:
    result = evaluate_scenario(
        _scenario("duplicate_devices"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            device_policy=DEVICE_POLICY_ALL,
        ),
    )

    assert result["hypothesis_events"] == 4
    assert result["duplicate_events"] == 2
    assert result["duplicate_rate_percent"] == 50.0


def test_primary_pair_policy_avoids_duplicate_devices() -> None:
    result = evaluate_scenario(
        _scenario("duplicate_devices"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            device_policy=DEVICE_POLICY_PRIMARY_PAIR,
        ),
    )

    assert result["hypothesis_events"] == 2
    assert result["duplicate_events"] == 0
    assert {item["device_name"] for item in result["batches"]} == {
        "mic-primary",
        "speaker-monitor",
    }


def test_current_force_clear_loses_stop_tail_after_capture_flush() -> None:
    result = evaluate_scenario(
        _scenario("stop_tail_flush"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            stop_behavior=STOP_BEHAVIOR_FORCE_CLEAR,
        ),
    )

    assert result["batch_count"] == 1
    assert result["offered_batch_count"] == 1
    assert result["scheduled_batch_count"] == 1
    assert result["delivered_batch_count"] == 0
    assert result["dropped_batches"]["stop_force_clear"] == 1
    assert result["tail_retention_percent"] == 0.0
    assert result["missing_event_ids"] == ["tail_1"]
    assert result["stop_lifecycle_evidence"] == "modeled_policy_not_ui_replay"


def test_drain_flush_policy_retains_stop_tail() -> None:
    result = evaluate_scenario(
        _scenario("stop_tail_flush"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            stop_behavior=STOP_BEHAVIOR_DRAIN_FLUSH,
        ),
    )

    assert result["dropped_batches"]["stop_force_clear"] == 0
    assert result["delivered_batch_count"] == 1
    assert result["tail_retention_percent"] == 100.0
    assert result["missing_event_ids"] == []
    assert result["stop_lifecycle_evidence"] == "modeled_policy_not_ui_replay"


def test_unbounded_scheduler_records_slow_backlog() -> None:
    result = evaluate_scenario(
        _scenario("slow_transcriber_backlog"),
        policy=ReplayPolicy(silence_end_ms=1_500, max_pending_batches=None),
    )

    assert result["peak_backlog"] > 2
    assert result["dropped_batches"]["backpressure"] == 0
    assert result["queue_wait_seconds"]["p95"] > 30.0


def test_normal_primary_pair_load_has_no_overflow() -> None:
    result = evaluate_scenario(
        _scenario("normal_transcriber_load"),
        policy=ReplayPolicy(
            silence_end_ms=1_500,
            device_policy=DEVICE_POLICY_PRIMARY_PAIR,
            max_pending_batches=2,
        ),
    )

    assert result["reference_events"] == 6
    assert result["hypothesis_events"] == 6
    assert result["excluded_reference_events_by_device_policy"] == 0
    assert result["dropped_batches"]["backpressure"] == 0
    assert result["structural_wer"]["wer_percent"] == 0.0


def test_bounded_scheduler_caps_pending_jobs_deterministically() -> None:
    result = evaluate_scenario(
        _scenario("slow_transcriber_backlog"),
        policy=ReplayPolicy(silence_end_ms=1_500, max_pending_batches=2),
    )

    assert result["peak_pending_per_device"] == 2
    assert result["peak_backlog"] <= 6  # 2 devices × (1 active + 2 pending)
    assert result["backlog_before_submit"]["p95"] is not None
    assert result["dropped_batches"]["backpressure"] == 2
    assert result["offered_batch_count"] == 10
    assert result["scheduled_batch_count"] == 8
    assert result["delivered_batch_count"] == 8
    assert result["missing_event_ids"] == ["backlog_8", "backlog_9"]
    assert result["source_attribution"]["precision_percent"] == 100.0
    assert result["source_attribution"]["coverage_percent"] == 80.0
    assert result["source_attribution"]["recall_percent"] == 80.0


def test_primary_policy_excludes_secondary_only_reference_from_denominator() -> None:
    primary = ReferenceEvent("primary", "self", 0.6, 1.2, ("one",))
    secondary = ReferenceEvent("secondary", "self", 0.6, 1.2, ("two",))
    scenario = ReplayScenario(
        name="device_reference_scope",
        duration_seconds=3.0,
        references=(primary, secondary),
        captures=(
            CapturedEvent("primary", "self", "mic-primary", 0.6, 1.2),
            CapturedEvent("secondary", "self", "mic-secondary", 0.6, 1.2),
        ),
    )

    result = evaluate_scenario(
        scenario,
        policy=ReplayPolicy(
            silence_end_ms=1_000,
            device_policy=DEVICE_POLICY_PRIMARY_PAIR,
        ),
    )

    assert result["reference_events"] == 1
    assert result["excluded_reference_events_by_device_policy"] == 1
    assert result["missing_event_ids"] == []
    assert result["structural_wer"]["wer_percent"] == 0.0


def test_word_error_counts_reports_substitutions_deletions_insertions() -> None:
    assert word_error_counts(
        ["one", "two", "three"],
        ["one", "too", "extra"],
    ) == {"substitutions": 2, "deletions": 0, "insertions": 0}
    assert word_error_counts(["one", "two"], ["one"]) == {
        "substitutions": 0,
        "deletions": 1,
        "insertions": 0,
    }
    assert word_error_counts(["one"], ["one", "extra"]) == {
        "substitutions": 0,
        "deletions": 0,
        "insertions": 1,
    }


def test_report_declares_synthetic_scope_and_explicit_virtual_policy() -> None:
    report = build_report(
        silence_end_ms=1_500,
        generated_at="fixed",
    )

    assert report["measurement_scope"]["uses_real_asr_model"] is False
    assert report["measurement_scope"]["structural_wer"].startswith("oracle tokens")
    assert report["measurement_scope"]["execution_engine"] == (
        "current_worktree_imported_modules_at_run_time"
    )
    assert report["measurement_scope"]["executed_module_files"] == list(
        EXECUTED_MODULE_FILES
    )
    assert report["measurement_scope"][
        "related_production_source_files_not_executed_by_replay"
    ] == list(RELATED_PRODUCTION_SOURCE_FILES)
    assert report["measurement_scope"]["comparison_reference_executed"] is None
    assert "stress_only" in report["measurement_scope"]["aggregate_denominators"]
    assert report["measurement_scope"]["source_metric_definitions"]["coverage"].startswith(
        "reference events"
    )
    assert report["production_parameters"]["stop_behavior"] == STOP_BEHAVIOR_FORCE_CLEAR
    assert report["production_parameters"]["scheduler"] == "unbounded"
    assert report["production_parameters"]["device_policy"] == DEVICE_POLICY_ALL
    assert report["production_parameters"]["cross_device_deduplication"] is False
    assert report["production_parameters"]["workers"] == 1
    assert report["production_parameters"]["worker_policy"] == (
        "explicit_virtual_workers"
    )
    assert report["production_parameters"]["runtime_user_settings_loaded"] is False
    assert report["source_sha256"] == live_source_hashes()
    assert report["executed_module_sha256"] == executed_module_hashes()
    assert report["related_production_source_sha256"] == (
        related_production_source_hashes()
    )
    assert set(report["executed_module_sha256"]).isdisjoint(
        report["related_production_source_sha256"]
    )
    assert set(report["source_sha256"]) == (
        set(report["executed_module_sha256"])
        | set(report["related_production_source_sha256"])
    )
    assert report["harness_sha256"] == benchmark_harness_hash()
    assert report["source_sha256"]["settings.py"] is not None
    assert report["source_sha256"]["audio_macos.py"] is not None
    assert all(
        item["acoustic_wer"]["status"] == "not_measured"
        for item in report["scenarios"]
    )
    assert report["summary"]["overflow_batches"] == 0
    assert report["summary"]["stress"]["peak_backlog"] > 2


def test_prechange_hashes_are_comparison_metadata_not_executed_source() -> None:
    report = build_report(
        silence_end_ms=3_000,
        stop_behavior=STOP_BEHAVIOR_FORCE_CLEAR,
        generated_at="frozen",
        comparison_reference_hashes=FROZEN_PRE_CHANGE_SOURCE_HASHES,
        comparison_reference_notes=FROZEN_PRE_CHANGE_SOURCE_NOTES,
    )
    assert report["source_sha256"] == live_source_hashes()
    assert report["source_hash_mode"] == (
        "captured_current_worktree_files_at_run_time"
    )
    assert report["comparison_reference_sha256"]["config.py"] == (
        "40fac9b1f4834ce672931c644d6a38b990b283750a9207fe77295b6a1ef9d47a"
    )
    assert report["comparison_reference_sha256"]["settings.py"] is None
    assert report["comparison_reference_mode"] == "metadata_only_not_executed"
    assert report["measurement_scope"]["comparison_reference_executed"] is False


@pytest.mark.parametrize(
    ("filename", "label", "silence_end_ms", "stop_behavior", "device_policy"),
    (
        (
            "counterfactual_baseline_3000ms.json",
            "counterfactual_pre_change_policies_current_engine",
            3_000,
            STOP_BEHAVIOR_FORCE_CLEAR,
            DEVICE_POLICY_ALL,
        ),
        (
            "post_policy_1500ms.json",
            "post_policy_current_engine",
            1_500,
            STOP_BEHAVIOR_DRAIN_FLUSH,
            DEVICE_POLICY_PRIMARY_PAIR,
        ),
    ),
)
def test_tracked_compact_fixture_has_honest_scope_and_denominators(
    filename: str,
    label: str,
    silence_end_ms: int,
    stop_behavior: str,
    device_policy: str,
) -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "benchmark_fixtures"
        / "live_replay"
        / filename
    )
    report = json.loads(path.read_text(encoding="utf-8"))
    acceptance = [item for item in report["scenarios"] if not item["stress_only"]]
    stress = [item for item in report["scenarios"] if item["stress_only"]]
    tail = next(item for item in acceptance if item["name"] == "stop_tail_flush")

    assert report["schema_version"] == BENCHMARK_SCHEMA_VERSION
    assert report["report_label"] == label
    assert report["production_parameters"]["silence_end_ms"] == silence_end_ms
    assert report["production_parameters"]["stop_behavior"] == stop_behavior
    assert report["production_parameters"]["device_policy"] == device_policy
    assert report["production_parameters"]["workers"] == 1
    assert report["production_parameters"]["runtime_user_settings_loaded"] is False
    assert report["source_hash_mode"] == (
        "captured_current_worktree_files_at_run_time"
    )
    assert report["source_sha256"]["settings.py"] is not None
    assert report["source_sha256"]["audio_macos.py"] is not None
    assert report["summary"]["structural_wer"]["reference_words"] == sum(
        item["reference_words"] for item in acceptance
    )
    assert report["summary"]["stress"]["structural_wer"]["reference_words"] == sum(
        item["reference_words"] for item in stress
    )
    assert tail["stop_lifecycle_evidence"] == "modeled_policy_not_ui_replay"


@pytest.mark.parametrize(
    ("filename", "build_kwargs"),
    _CANONICAL_FIXTURE_CASES,
    ids=[item[0] for item in _CANONICAL_FIXTURE_CASES],
)
def test_canonical_fixture_byte_exactly_reconstructs_current_code_and_harness(
    filename: str,
    build_kwargs: dict[str, object],
) -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "benchmark_fixtures"
        / "live_replay"
        / filename
    )
    tracked = json.loads(path.read_text(encoding="utf-8"))
    reconstructed = compact_report(
        build_report(generated_at=_CANONICAL_GENERATED_AT, **build_kwargs)
    )
    reconstructed_bytes = (
        json.dumps(
            reconstructed,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")

    assert tracked["source_sha256"] == live_source_hashes()
    assert tracked.get("executed_module_sha256") == executed_module_hashes()
    assert tracked.get("related_production_source_sha256") == (
        related_production_source_hashes()
    )
    assert tracked["harness_sha256"] == benchmark_harness_hash()
    assert tracked == reconstructed
    assert path.read_bytes() == reconstructed_bytes


def test_post_fixture_reports_overload_loss_as_stress_not_acceptance() -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "benchmark_fixtures"
        / "live_replay"
        / "post_policy_1500ms.json"
    )
    report = json.loads(path.read_text(encoding="utf-8"))

    assert report["summary"]["overflow_batches"] == 0
    assert report["summary"]["stress"]["overflow_batches"] == 2
    assert report["summary"]["stress"]["source_attribution_precision_percent"] == 100.0
    assert report["summary"]["stress"]["source_coverage_percent"] == 80.0
    assert report["summary"]["stress"]["source_attribution_recall_percent"] == 80.0


def test_compact_report_omits_large_batch_trace_but_keeps_provenance() -> None:
    report = build_report(silence_end_ms=1_500, generated_at="fixed")
    compact = compact_report(report)

    assert compact["source_sha256"] == report["source_sha256"]
    assert compact["executed_module_sha256"] == report["executed_module_sha256"]
    assert compact["related_production_source_sha256"] == (
        report["related_production_source_sha256"]
    )
    assert compact["harness_sha256"] == report["harness_sha256"]
    assert all("batches" not in item for item in compact["scenarios"])
    assert compact["summary"] == report["summary"]


def test_cli_writes_all_reproducible_output_forms(tmp_path: Path) -> None:
    full_path = tmp_path / "full.json"
    compact_path = tmp_path / "compact.json"
    markdown_path = tmp_path / "report.md"

    assert main(
        [
            "--silence-end-ms",
            "3000",
            "--workers",
            "1",
            "--stop-behavior",
            STOP_BEHAVIOR_FORCE_CLEAR,
            "--device-policy",
            DEVICE_POLICY_ALL,
            "--generated-at",
            "fixed",
            "--report-label",
            "cli_reproduction_test",
            "--frozen-pre-change-hashes",
            "--json-output",
            str(full_path),
            "--compact-json-output",
            str(compact_path),
            "--markdown-output",
            str(markdown_path),
        ]
    ) == 0

    full = json.loads(full_path.read_text(encoding="utf-8"))
    compact = json.loads(compact_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")
    assert full["generated_at"] == "fixed"
    assert full["report_label"] == "cli_reproduction_test"
    assert full["comparison_reference_mode"] == "metadata_only_not_executed"
    assert "batches" in full["scenarios"][0]
    assert "batches" not in compact["scenarios"][0]
    assert "Replay-executed production module hashes" in markdown
    assert "not executed by this replay harness" in markdown
    assert "These hashes are metadata only" in markdown
