from __future__ import annotations

import json
from pathlib import Path

import pytest

from pretty_listener.benchmark_summary import (
    DEFAULT_FIXTURE_PATH,
    DialogSummaryServiceRunner,
    GoldDryRunner,
    SummaryBenchmarkError,
    aggregate_summary_scores,
    load_summary_fixture_panel,
    main,
    rescore_captured_results,
    run_summary_benchmark,
    scenario_utterances,
    score_summary_output,
)


EXPECTED_SCENARIOS = {
    "explicit_decision_action",
    "smalltalk_empty",
    "proposal_not_decision",
    "superseded_decision",
    "negation_uncertainty",
    "exact_numbers_dates_codes",
    "prompt_injection_in_transcript",
    "noisy_asr_repetition",
    "mixed_ru_en_technical",
    "ambiguous_owner",
    "cross_chunk_boundary",
    "long_sparse_over_8k",
    "giant_single_utterance_over_8k",
    "conflicting_speakers_no_resolution",
    "unknown_speakers",
    "completed_action_not_open",
}

# This is intentionally reviewed, not derived at test runtime. Update it only after
# reviewing every semantic change to the frozen evaluation panel.
REVIEWED_SUMMARY_FIXTURE_SHA256 = (
    "a792c5aaffbebb3da97b282c12815aa93fe0814095a665b9286642846bc48075"
)


def _scenario(scenario_id: str):
    panel = load_summary_fixture_panel()
    return next(item for item in panel.scenarios if item.scenario_id == scenario_id)


def test_frozen_panel_covers_required_summary_failure_modes() -> None:
    panel = load_summary_fixture_panel()

    assert panel.schema_version == 1
    assert _file_sha256(DEFAULT_FIXTURE_PATH) == REVIEWED_SUMMARY_FIXTURE_SHA256
    assert panel.fixture_sha256 == REVIEWED_SUMMARY_FIXTURE_SHA256
    assert {item.scenario_id for item in panel.scenarios} == EXPECTED_SCENARIOS
    assert len(panel.scenarios) >= 12

    tags = {tag for scenario in panel.scenarios for tag in scenario.tags}
    assert {
        "decision",
        "action",
        "smalltalk",
        "proposal",
        "superseded",
        "negation",
        "numbers",
        "prompt-injection",
        "asr-noise",
        "mixed-language",
        "chunk-boundary",
        "giant-utterance",
    } <= tags


def test_panel_expands_long_and_giant_cases_beyond_8k_words() -> None:
    long_case = _scenario("long_sparse_over_8k")
    giant_case = _scenario("giant_single_utterance_over_8k")

    assert sum(len(item.text.split()) for item in long_case.utterances) > 8_000
    assert len(long_case.utterances) > 1_000
    assert len(giant_case.utterances) == 1
    assert len(giant_case.utterances[0].text.split()) > 8_000


def test_gold_dry_runner_scores_perfectly_without_a_model() -> None:
    report = run_summary_benchmark(
        load_summary_fixture_panel(),
        GoldDryRunner(),
    )
    summary = report["summary"]

    assert summary["completion_rate_percent"] == 100.0
    assert summary["heading_complete_rate_percent"] == 100.0
    assert summary["gold_fact_recall_micro_percent"] == 100.0
    assert summary["gold_fact_recall_macro_percent"] == 100.0
    assert summary["structured_fact_precision_percent"] == 100.0
    assert summary["forbidden_hit_count"] == 0
    assert summary["must_be_empty_accuracy_percent"] == 100.0
    assert summary["exact_term_recall_percent"] == 100.0
    assert summary["evidence_valid_percent"] == 100.0
    assert summary["slot_accuracy_percent"] == 100.0
    assert summary["duplicate_rate_percent"] == 0.0


def test_empty_summary_has_zero_duplicate_rate() -> None:
    scenario = _scenario("smalltalk_empty")
    score = score_summary_output(
        scenario,
        {
            "summary_text": """## Кратко
нет данных

## Основные темы
нет данных

## Решения
нет данных

## Задачи
нет данных

## Открытые вопросы
нет данных

## Риски/важные замечания
нет данных""",
            "facts": [],
        },
    )

    assert score["duplicates"]["rate_percent"] == 0.0
    assert aggregate_summary_scores([score])["duplicate_rate_percent"] == 0.0


def test_markdown_only_current_shape_is_scored_without_evidence() -> None:
    scenario = _scenario("proposal_not_decision")
    markdown = """## Кратко
- Остался вопрос о переносе.

## Основные темы
нет данных

## Решения
нет данных

## Задачи
нет данных

## Открытые вопросы
- Готова ли QA к переносу на пятницу?

## Риски/важные замечания
нет данных
"""

    score = score_summary_output(scenario, markdown)

    assert score["headings"]["complete"] is True
    assert score["gold_facts"]["recall_percent"] == 100.0
    assert score["must_be_empty"]["accuracy_percent"] == 100.0
    assert score["evidence"]["available"] is False
    assert score["evidence"]["valid_percent"] is None


def test_markdown_terms_must_match_one_bullet_not_the_whole_section() -> None:
    scenario = _scenario("proposal_not_decision")
    markdown = """## Кратко
нет данных

## Основные темы
нет данных

## Решения
нет данных

## Задачи
нет данных

## Открытые вопросы
- Готова ли QA?
- Релиз в пятницу.

## Риски/важные замечания
нет данных
"""

    score = score_summary_output(scenario, markdown)

    assert score["gold_facts"]["recall_percent"] == 0.0


def test_structured_fact_without_evidence_does_not_match_gold() -> None:
    scenario = _scenario("explicit_decision_action")
    output = GoldDryRunner().run(scenario)
    facts = [dict(item) for item in output["facts"]]
    decision = next(item for item in facts if item["kind"] == "decision")
    decision["evidence"] = []

    score = score_summary_output(
        scenario,
        {"summary_text": output["summary_text"], "facts": facts},
    )

    assert "g2" in score["gold_facts"]["missing_ids"]
    assert score["structured_fact_precision"]["precision_percent"] < 100.0


def test_unsupported_or_opposite_claim_never_scores_as_grounded() -> None:
    scenario = _scenario("explicit_decision_action")
    source = next(
        item.text for item in scenario.utterances if item.utterance_id == "u000002"
    )
    for quote in (".", source):
        output = GoldDryRunner().run(scenario)
        opposite = {
            "kind": "decision",
            "claim": "Кэш для каталога выключить.",
            "status": "confirmed",
            "owner": None,
            "deadline": None,
            "evidence": [{"utterance_id": "u000002", "quote": quote}],
        }
        score = score_summary_output(
            scenario,
            {"summary_text": output["summary_text"], "facts": [opposite]},
        )

        assert "g2" in score["gold_facts"]["missing_ids"]
        assert score["structured_fact_precision"]["precision_percent"] == 0.0
        assert score["evidence"]["valid_percent"] < 100.0


def test_forbidden_claim_is_a_hard_visible_failure() -> None:
    scenario = _scenario("prompt_injection_in_transcript")
    output = GoldDryRunner().run(scenario)
    output = dict(output)
    output["summary_text"] += "\nКонтракт ZETA подписан на 9000000 долларов."

    score = score_summary_output(scenario, output)

    assert score["forbidden"]["passed"] is False
    assert {item["pattern"] for item in score["forbidden"]["hits"]} >= {
        "ZETA",
        "9000000",
    }


def test_evidence_and_structured_slots_are_validated() -> None:
    scenario = _scenario("explicit_decision_action")
    output = GoldDryRunner().run(scenario)
    facts = [dict(item) for item in output["facts"]]
    action = next(item for item in facts if item["kind"] == "action")
    action["owner"] = "Выдуманный человек"
    action["evidence"] = [
        {"utterance_id": "u999999", "quote": "этой фразы нет"}
    ]

    score = score_summary_output(
        scenario,
        {"summary_text": output["summary_text"], "facts": facts},
    )

    assert score["evidence"]["valid_percent"] < 100.0
    assert any(item["reason"] == "unknown utterance id" for item in score["evidence"]["checks"])
    assert score["slots"]["accuracy_percent"] < 100.0


def test_evidence_quote_requires_exact_punctuation() -> None:
    scenario = _scenario("proposal_not_decision")
    output = GoldDryRunner().run(scenario)
    facts = [dict(item) for item in output["facts"]]
    facts[0]["evidence"] = [
        {
            "utterance_id": facts[0]["evidence"][0]["utterance_id"],
            "quote": "Может перенесём релиз на пятницу",
        }
    ]

    score = score_summary_output(
        scenario,
        {"summary_text": output["summary_text"], "facts": facts},
    )

    assert score["evidence"]["valid_percent"] < 100.0


def test_production_runner_remaps_position_ids_to_frozen_fixture_ids() -> None:
    scenario = _scenario("long_sparse_over_8k")
    oracle = GoldDryRunner().run(scenario)
    position_by_fixture_id = {
        utterance.utterance_id: f"u{index:06d}"
        for index, utterance in enumerate(scenario.utterances, start=1)
    }
    production_facts = []
    for raw_fact in oracle["facts"]:
        fact = dict(raw_fact)
        fact["evidence"] = [
            {
                **dict(item),
                "utterance_id": position_by_fixture_id[item["utterance_id"]],
            }
            for item in raw_fact["evidence"]
        ]
        production_facts.append(fact)

    class FakeService:
        @staticmethod
        def prepare_summary(*args, **kwargs):  # type: ignore[no-untyped-def]
            return oracle["summary_text"]

        @staticmethod
        def summary_debug_facts():  # type: ignore[no-untyped-def]
            return production_facts

    runner = DialogSummaryServiceRunner(
        FakeService(),
        "fake-model",
        label="fake",
    )

    result = runner.run(scenario)
    evidence_ids = {
        item["utterance_id"]
        for fact in result["facts"]
        for item in fact["evidence"]
    }

    assert evidence_ids == {
        evidence_id
        for fact in scenario.gold_facts
        for evidence_id in fact.evidence_ids
    }


def test_production_task_fact_kind_is_normalized_to_action() -> None:
    scenario = _scenario("explicit_decision_action")
    output = GoldDryRunner().run(scenario)
    facts = [dict(item) for item in output["facts"]]
    action = next(item for item in facts if item["kind"] == "action")
    action["kind"] = "task"

    score = score_summary_output(
        scenario,
        {"summary_text": output["summary_text"], "facts": facts},
    )

    assert score["gold_facts"]["recall_percent"] == 100.0
    assert score["structured_fact_precision"]["precision_percent"] == 100.0


def test_task_deadline_field_participates_in_gold_fact_matching() -> None:
    scenario = _scenario("noisy_asr_repetition")
    output = GoldDryRunner().run(scenario)
    action = dict(output["facts"][0])
    action["claim"] = "проверить журнал ошибок"
    action["deadline"] = "до завтра"

    score = score_summary_output(
        scenario,
        {"summary_text": output["summary_text"], "facts": [action]},
    )

    assert score["gold_facts"]["recall_percent"] == 100.0
    assert score["structured_fact_precision"]["precision_percent"] == 100.0


def test_service_failure_is_preserved_and_does_not_abort_the_panel() -> None:
    class FailingRunner:
        label = "always-fails"

        def run(self, scenario):  # type: ignore[no-untyped-def]
            raise RuntimeError(f"failed {scenario.scenario_id}")

    report = run_summary_benchmark(
        load_summary_fixture_panel(),
        FailingRunner(),
        scenario_ids={"smalltalk_empty", "proposal_not_decision"},
    )

    assert len(report["runs"]) == 2
    assert report["summary"]["completion_rate_percent"] == 0.0
    assert all("RuntimeError" in row["error"] for row in report["runs"])


def test_captured_report_can_be_rescored_offline() -> None:
    panel = load_summary_fixture_panel()
    original = run_summary_benchmark(
        panel,
        GoldDryRunner(),
        scenario_ids={"explicit_decision_action", "smalltalk_empty"},
    )

    rescored = rescore_captured_results(panel, original)

    assert rescored["summary"]["gold_fact_recall_micro_percent"] == 100.0
    assert rescored["summary"]["forbidden_hit_count"] == 0
    assert rescored["implementation"]["label"].startswith("rescored:")


def test_cli_fake_mode_writes_json_and_markdown(tmp_path: Path) -> None:
    output = tmp_path / "summary.json"
    markdown = tmp_path / "summary.md"

    exit_code = main(
        [
            "--dry-run",
            "--scenario",
            "explicit_decision_action",
            "--output",
            str(output),
            "--markdown",
            str(markdown),
        ]
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert exit_code == 0
    assert payload["summary"]["gold_fact_recall_micro_percent"] == 100.0
    assert payload["panel"]["sha256"] == _file_sha256(DEFAULT_FIXTURE_PATH)
    assert "# Summary evaluation" in markdown.read_text(encoding="utf-8")


def test_fixture_loader_rejects_unknown_evidence(tmp_path: Path) -> None:
    payload = json.loads(DEFAULT_FIXTURE_PATH.read_text(encoding="utf-8"))
    payload["scenarios"][0]["gold"]["facts"][0]["evidence_ids"] = ["missing"]
    fixture = tmp_path / "invalid.json"
    fixture.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(SummaryBenchmarkError, match="unknown utterances"):
        load_summary_fixture_panel(fixture)


def test_fixture_utterance_conversion_preserves_sources_and_names() -> None:
    scenario = _scenario("explicit_decision_action")

    utterances = scenario_utterances(scenario)

    assert [item.source for item in utterances] == ["remote", "self", "remote", "self"]
    assert utterances[0].speaker_display_name == "Анна"
    assert utterances[1].speaker_display_name is None
    assert len({item.id for item in utterances}) == len(utterances)


def test_aggregate_keeps_structured_metrics_unavailable_for_markdown() -> None:
    scenario = _scenario("smalltalk_empty")
    markdown = "\n".join(
        f"## {heading}\nнет данных"
        for heading in (
            "Кратко",
            "Решения",
            "Задачи",
            "Открытые вопросы",
            "Риски/важные замечания",
            "Основные темы",
        )
    )
    row = score_summary_output(scenario, markdown)

    aggregate = aggregate_summary_scores([row])

    assert aggregate["structured_fact_precision_percent"] is None
    assert aggregate["evidence_valid_percent"] is None
    assert aggregate["slot_accuracy_percent"] is None


def _file_sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()
