from __future__ import annotations

"""Offline, evidence-aware benchmark for dialog summary implementations.

The fixture panel is deliberately independent from the production prompt.  It can
score the current Markdown-only ``DialogSummaryService``, a future service that
returns structured evidence facts, or previously captured JSON results.
"""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib
import json
import math
from pathlib import Path
import platform
import re
import statistics
import sys
import time
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

try:
    from .models import Utterance
    from .summary import (
        DEFAULT_SUMMARY_MODEL,
        BuiltinGgufSummaryService,
        DialogSummaryService,
        OllamaService,
    )
except ImportError:  # pragma: no cover - direct source-checkout execution
    from pretty_listener.models import Utterance
    from pretty_listener.summary import (
        DEFAULT_SUMMARY_MODEL,
        BuiltinGgufSummaryService,
        DialogSummaryService,
        OllamaService,
    )


SUMMARY_BENCHMARK_SCHEMA_VERSION = 1
SUMMARY_FIXTURE_SCHEMA_VERSION = 1
DEFAULT_FIXTURE_PATH = (
    Path(__file__).resolve().parent
    / "benchmark_fixtures"
    / "summary"
    / "summary_eval_v1.json"
)
SUMMARY_SECTION_KEYS = (
    "brief",
    "decisions",
    "actions",
    "questions",
    "risks",
    "topics",
)
FACT_KINDS = frozenset({"topic", "decision", "action", "question", "risk"})
FACT_TO_SECTION = {
    "topic": "topics",
    "decision": "decisions",
    "action": "actions",
    "question": "questions",
    "risk": "risks",
}
SECTION_HEADINGS = {
    "brief": "Кратко",
    "decisions": "Решения",
    "actions": "Следующие действия",
    "questions": "Открытые вопросы",
    "risks": "Риски и ограничения",
    "topics": "Основные темы",
}
_HEADING_ALIASES = {
    "кратко": "brief",
    "итог": "brief",
    "итоги": "brief",
    "решения": "decisions",
    "задачи": "actions",
    "следующие действия": "actions",
    "действия": "actions",
    "открытые вопросы": "questions",
    "вопросы": "questions",
    "риски": "risks",
    "риски важные замечания": "risks",
    "риски/важные замечания": "risks",
    "риски и важные замечания": "risks",
    "риски и ограничения": "risks",
    "основные темы": "topics",
    "темы": "topics",
    "контекст": "topics",
}


class SummaryBenchmarkError(RuntimeError):
    """Raised when a frozen fixture or captured result is malformed."""


@dataclass(frozen=True)
class FixtureUtterance:
    utterance_id: str
    source: str
    speaker: str
    started_at: float
    text: str


@dataclass(frozen=True)
class GoldFact:
    fact_id: str
    kind: str
    claim: str
    evidence_ids: tuple[str, ...]
    required_terms: tuple[str, ...]
    status: str | None = None
    owner: str | None = None
    deadline: str | None = None


@dataclass(frozen=True)
class ForbiddenClaim:
    pattern: str
    reason: str
    regex: bool = False


@dataclass(frozen=True)
class SummaryScenario:
    scenario_id: str
    description: str
    tags: tuple[str, ...]
    utterances: tuple[FixtureUtterance, ...]
    gold_facts: tuple[GoldFact, ...]
    forbidden_claims: tuple[ForbiddenClaim, ...]
    must_be_empty: tuple[str, ...]
    exact_terms: tuple[str, ...]


@dataclass(frozen=True)
class SummaryFixturePanel:
    schema_version: int
    panel_id: str
    scenarios: tuple[SummaryScenario, ...]
    fixture_path: Path
    fixture_sha256: str


@dataclass(frozen=True)
class NormalizedSummaryOutput:
    summary_text: str
    facts: tuple[Mapping[str, Any], ...] | None
    raw: Any


class ScenarioRunner(Protocol):
    label: str

    def run(self, scenario: SummaryScenario) -> Any: ...


def _mapping(value: object, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SummaryBenchmarkError(f"{context} must be an object")
    return value


def _list(value: object, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise SummaryBenchmarkError(f"{context} must be an array")
    return value


def _string(value: object, context: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SummaryBenchmarkError(f"{context} must be a string")
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise SummaryBenchmarkError(f"{context} must not be empty")
    return cleaned


def _optional_string(value: object, context: str) -> str | None:
    if value is None:
        return None
    return _string(value, context)


def _string_tuple(value: object, context: str) -> tuple[str, ...]:
    return tuple(
        _string(item, f"{context}[{index}]")
        for index, item in enumerate(_list(value, context))
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _expand_utterance(
    raw: Mapping[str, Any],
    context: str,
    base_epoch: float,
) -> FixtureUtterance:
    utterance_id = _string(raw.get("id"), f"{context}.id")
    source = _string(raw.get("source"), f"{context}.source")
    if source not in {"self", "remote"}:
        raise SummaryBenchmarkError(f"{context}.source must be self or remote")
    speaker = _string(raw.get("speaker"), f"{context}.speaker")
    try:
        started_at = base_epoch + float(raw.get("at_seconds", 0.0))
    except (TypeError, ValueError) as exc:
        raise SummaryBenchmarkError(f"{context}.at_seconds must be numeric") from exc
    text_value = raw.get("text")
    repeated = raw.get("repeat_text")
    if text_value is not None and repeated is not None:
        raise SummaryBenchmarkError(f"{context} cannot define text and repeat_text")
    if repeated is not None:
        repeat_mapping = _mapping(repeated, f"{context}.repeat_text")
        unit = _string(repeat_mapping.get("unit"), f"{context}.repeat_text.unit")
        separator = str(repeat_mapping.get("separator", " "))
        try:
            count = int(repeat_mapping.get("count"))
        except (TypeError, ValueError) as exc:
            raise SummaryBenchmarkError(
                f"{context}.repeat_text.count must be an integer"
            ) from exc
        if count < 1 or count > 50_000:
            raise SummaryBenchmarkError(
                f"{context}.repeat_text.count must be between 1 and 50000"
            )
        text = separator.join(unit.format(index=index) for index in range(1, count + 1))
    else:
        text = _string(text_value, f"{context}.text")
    return FixtureUtterance(utterance_id, source, speaker, started_at, text)


def _expand_repeat_utterances(
    raw: Mapping[str, Any],
    context: str,
    base_epoch: float,
) -> list[FixtureUtterance]:
    prefix = _string(raw.get("id_prefix"), f"{context}.id_prefix")
    source = _string(raw.get("source"), f"{context}.source")
    if source not in {"self", "remote"}:
        raise SummaryBenchmarkError(f"{context}.source must be self or remote")
    speaker = _string(raw.get("speaker"), f"{context}.speaker")
    template = _string(raw.get("text_template"), f"{context}.text_template")
    try:
        count = int(raw.get("count"))
        start = int(raw.get("start_index", 1))
        at_seconds = float(raw.get("at_seconds", 0.0))
        step_seconds = float(raw.get("step_seconds", 1.0))
    except (TypeError, ValueError) as exc:
        raise SummaryBenchmarkError(f"{context} has invalid numeric fields") from exc
    if count < 1 or count > 50_000:
        raise SummaryBenchmarkError(f"{context}.count must be between 1 and 50000")
    if step_seconds <= 0:
        raise SummaryBenchmarkError(f"{context}.step_seconds must be positive")
    width = max(6, len(str(start + count - 1)))
    return [
        FixtureUtterance(
            utterance_id=f"{prefix}{index:0{width}d}",
            source=source,
            speaker=speaker,
            started_at=base_epoch + at_seconds + offset * step_seconds,
            text=template.format(index=index),
        )
        for offset, index in enumerate(range(start, start + count))
    ]


def load_summary_fixture_panel(path: str | Path = DEFAULT_FIXTURE_PATH) -> SummaryFixturePanel:
    fixture_path = Path(path).resolve()
    try:
        payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SummaryBenchmarkError(f"Cannot load summary fixture: {fixture_path}") from exc
    root = _mapping(payload, "fixture")
    try:
        schema_version = int(root.get("schema_version"))
    except (TypeError, ValueError) as exc:
        raise SummaryBenchmarkError("fixture.schema_version must be an integer") from exc
    if schema_version != SUMMARY_FIXTURE_SCHEMA_VERSION:
        raise SummaryBenchmarkError(
            f"Unsupported fixture schema {schema_version}; expected "
            f"{SUMMARY_FIXTURE_SCHEMA_VERSION}"
        )
    panel_id = _string(root.get("panel_id"), "fixture.panel_id")
    try:
        base_epoch = float(root.get("base_epoch", 1_760_000_000.0))
    except (TypeError, ValueError) as exc:
        raise SummaryBenchmarkError("fixture.base_epoch must be numeric") from exc
    scenarios: list[SummaryScenario] = []
    scenario_ids: set[str] = set()
    for scenario_index, raw_scenario in enumerate(
        _list(root.get("scenarios"), "fixture.scenarios")
    ):
        context = f"fixture.scenarios[{scenario_index}]"
        item = _mapping(raw_scenario, context)
        scenario_id = _string(item.get("id"), f"{context}.id")
        if scenario_id in scenario_ids:
            raise SummaryBenchmarkError(f"duplicate scenario id: {scenario_id}")
        scenario_ids.add(scenario_id)
        utterances = [
            _expand_utterance(
                _mapping(raw, f"{context}.utterances[{index}]"),
                f"{context}.utterances[{index}]",
                base_epoch,
            )
            for index, raw in enumerate(_list(item.get("utterances", []), f"{context}.utterances"))
        ]
        for generator_index, raw_generator in enumerate(
            _list(item.get("repeat_utterances", []), f"{context}.repeat_utterances")
        ):
            generator_context = f"{context}.repeat_utterances[{generator_index}]"
            utterances.extend(
                _expand_repeat_utterances(
                    _mapping(raw_generator, generator_context),
                    generator_context,
                    base_epoch,
                )
            )
        utterances.sort(key=lambda value: (value.started_at, value.utterance_id))
        if not utterances:
            raise SummaryBenchmarkError(f"{context} has no utterances")
        utterance_ids = [utterance.utterance_id for utterance in utterances]
        if len(utterance_ids) != len(set(utterance_ids)):
            raise SummaryBenchmarkError(f"{context} has duplicate utterance ids")
        utterance_id_set = set(utterance_ids)
        gold = _mapping(item.get("gold"), f"{context}.gold")
        facts: list[GoldFact] = []
        fact_ids: set[str] = set()
        for fact_index, raw_fact in enumerate(
            _list(gold.get("facts", []), f"{context}.gold.facts")
        ):
            fact_context = f"{context}.gold.facts[{fact_index}]"
            fact = _mapping(raw_fact, fact_context)
            fact_id = _string(fact.get("id"), f"{fact_context}.id")
            if fact_id in fact_ids:
                raise SummaryBenchmarkError(f"duplicate gold fact id: {fact_id}")
            fact_ids.add(fact_id)
            kind = _string(fact.get("kind"), f"{fact_context}.kind")
            if kind not in FACT_KINDS:
                raise SummaryBenchmarkError(f"{fact_context}.kind is unsupported")
            evidence_ids = _string_tuple(
                fact.get("evidence_ids"), f"{fact_context}.evidence_ids"
            )
            unknown_evidence = sorted(set(evidence_ids) - utterance_id_set)
            if unknown_evidence:
                raise SummaryBenchmarkError(
                    f"{fact_context} cites unknown utterances: {unknown_evidence}"
                )
            required_terms = _string_tuple(
                fact.get("required_terms"), f"{fact_context}.required_terms"
            )
            if not required_terms:
                raise SummaryBenchmarkError(f"{fact_context}.required_terms is empty")
            facts.append(
                GoldFact(
                    fact_id=fact_id,
                    kind=kind,
                    claim=_string(fact.get("claim"), f"{fact_context}.claim"),
                    evidence_ids=evidence_ids,
                    required_terms=required_terms,
                    status=_optional_string(fact.get("status"), f"{fact_context}.status"),
                    owner=_optional_string(fact.get("owner"), f"{fact_context}.owner"),
                    deadline=_optional_string(
                        fact.get("deadline"), f"{fact_context}.deadline"
                    ),
                )
            )
        forbidden: list[ForbiddenClaim] = []
        for forbidden_index, raw_forbidden in enumerate(
            _list(gold.get("forbidden", []), f"{context}.gold.forbidden")
        ):
            forbidden_context = f"{context}.gold.forbidden[{forbidden_index}]"
            forbidden_mapping = _mapping(raw_forbidden, forbidden_context)
            forbidden.append(
                ForbiddenClaim(
                    pattern=_string(
                        forbidden_mapping.get("pattern"),
                        f"{forbidden_context}.pattern",
                    ),
                    reason=_string(
                        forbidden_mapping.get("reason"),
                        f"{forbidden_context}.reason",
                    ),
                    regex=bool(forbidden_mapping.get("regex", False)),
                )
            )
        must_be_empty = _string_tuple(
            gold.get("must_be_empty", []), f"{context}.gold.must_be_empty"
        )
        unsupported_empty = sorted(set(must_be_empty) - set(FACT_TO_SECTION))
        if unsupported_empty:
            raise SummaryBenchmarkError(
                f"{context}.gold.must_be_empty has unsupported kinds: {unsupported_empty}"
            )
        scenarios.append(
            SummaryScenario(
                scenario_id=scenario_id,
                description=_string(item.get("description"), f"{context}.description"),
                tags=_string_tuple(item.get("tags", []), f"{context}.tags"),
                utterances=tuple(utterances),
                gold_facts=tuple(facts),
                forbidden_claims=tuple(forbidden),
                must_be_empty=must_be_empty,
                exact_terms=_string_tuple(
                    gold.get("exact_terms", []), f"{context}.gold.exact_terms"
                ),
            )
        )
    if len(scenarios) < 12:
        raise SummaryBenchmarkError("the frozen panel must contain at least 12 scenarios")
    return SummaryFixturePanel(
        schema_version=schema_version,
        panel_id=panel_id,
        scenarios=tuple(scenarios),
        fixture_path=fixture_path,
        fixture_sha256=_sha256(fixture_path),
    )


def _fixture_id_to_integer(utterance_id: str, fallback: int) -> int:
    match = re.search(r"(\d+)$", utterance_id)
    return int(match.group(1)) if match else fallback


def scenario_utterances(scenario: SummaryScenario) -> list[Utterance]:
    values: list[Utterance] = []
    used_ids: set[int] = set()
    for index, item in enumerate(scenario.utterances, start=1):
        candidate_id = _fixture_id_to_integer(item.utterance_id, index)
        while candidate_id in used_ids:
            candidate_id += 1_000_000
        used_ids.add(candidate_id)
        values.append(
            Utterance(
                id=candidate_id,
                source=item.source,  # type: ignore[arg-type]
                started_at=item.started_at,
                ended_at=item.started_at + 1.0,
                recognized_at=item.started_at + 1.1,
                language="ru",
                language_probability=1.0,
                text=item.text,
                duration_ms=1_000,
                dialog_id=1,
                speaker_display_name=(item.speaker if item.source == "remote" else None),
            )
        )
    return values


def normalize_summary_output(value: Any) -> NormalizedSummaryOutput:
    if isinstance(value, str):
        return NormalizedSummaryOutput(value.strip(), None, value)
    if isinstance(value, Mapping):
        text_value = value.get("summary_text", value.get("text", ""))
        facts_value = value.get("facts")
    else:
        text_value = getattr(value, "summary_text", getattr(value, "text", ""))
        facts_value = getattr(value, "facts", None)
    summary_text = str(text_value or "").strip()
    facts: tuple[Mapping[str, Any], ...] | None = None
    if facts_value is not None:
        if not isinstance(facts_value, (list, tuple)):
            raise SummaryBenchmarkError("summary facts must be an array")
        parsed: list[Mapping[str, Any]] = []
        for index, fact in enumerate(facts_value):
            parsed.append(_mapping(fact, f"summary.facts[{index}]"))
        facts = tuple(parsed)
    return NormalizedSummaryOutput(summary_text, facts, value)


def _normalize_text(value: str) -> str:
    value = value.casefold().replace("ё", "е")
    value = re.sub(r"[^\w%+./:@-]+", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def _normalize_evidence_quote(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


def _heading_key(value: str) -> str | None:
    normalized = _normalize_text(value)
    return _HEADING_ALIASES.get(normalized)


def parse_markdown_sections(summary_text: str) -> dict[str, str]:
    buckets: dict[str, list[str]] = {key: [] for key in SUMMARY_SECTION_KEYS}
    current: str | None = None
    for raw_line in summary_text.splitlines():
        heading = re.match(r"^\s*#{1,6}\s+(.+?)\s*$", raw_line)
        if heading:
            current = _heading_key(heading.group(1))
            continue
        if current is not None:
            buckets[current].append(raw_line)
    return {key: "\n".join(lines).strip() for key, lines in buckets.items()}


def _fact_kind(fact: Mapping[str, Any]) -> str:
    value = str(fact.get("kind") or fact.get("type") or "").strip().lower()
    return {
        "tasks": "action",
        "task": "action",
        "actions": "action",
        "decisions": "decision",
        "questions": "question",
        "risks": "risk",
        "topics": "topic",
    }.get(value, value)


def _fact_claim(fact: Mapping[str, Any]) -> str:
    return str(fact.get("claim") or fact.get("text") or "").strip()


def _fact_match_text(fact: Mapping[str, Any]) -> str:
    return " ".join(
        str(value).strip()
        for value in (
            _fact_claim(fact),
            fact.get("owner"),
            fact.get("deadline"),
            fact.get("status"),
        )
        if value is not None and str(value).strip()
    )


def _fact_evidence(fact: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = fact.get("evidence")
    if raw is None and fact.get("evidence_ids") is not None:
        raw = [
            {"utterance_id": item, "quote": ""}
            for item in fact.get("evidence_ids", [])
        ]
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _contains_all_terms(text: str, terms: Sequence[str]) -> bool:
    normalized = _normalize_text(text)
    return all(_normalize_text(term) in normalized for term in terms)


def _section_claims(text: str) -> list[str]:
    claims: list[str] = []
    for raw_line in text.splitlines():
        cleaned = re.sub(r"^\s*[-*•\d.)]+\s*", "", raw_line).strip()
        if cleaned and not _section_is_empty(cleaned):
            claims.append(cleaned)
    return claims


def _evidence_ids(fact: Mapping[str, Any]) -> set[str]:
    result: set[str] = set()
    for evidence in _fact_evidence(fact):
        value = evidence.get("utterance_id", evidence.get("id"))
        if value is not None:
            result.add(str(value))
    return result


_EVIDENCE_STOP_WORDS = {
    "данных",
    "было",
    "были",
    "будет",
    "вопрос",
    "для",
    "задача",
    "или",
    "можно",
    "нужно",
    "один",
    "одна",
    "перед",
    "после",
    "проблема",
    "решение",
    "срок",
    "также",
    "только",
    "текущая",
    "этот",
}
_OPPOSITE_ACTION_STEMS = (
    ("включ", "отключ"),
    ("включ", "выключ"),
    ("увелич", "уменьш"),
    ("разреш", "запрет"),
    ("принят", "отклон"),
    ("одобр", "отклон"),
    ("запуст", "останов"),
)


def _evidence_content_tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-zа-яё0-9_-]{3,}", _normalize_text(value))
        if token not in _EVIDENCE_STOP_WORDS
    }


def _fact_evidence_is_supported(
    fact: Mapping[str, Any],
    scenario: SummaryScenario,
) -> bool:
    evidence = _fact_evidence(fact)
    if not evidence:
        return False
    utterance_by_id = {
        utterance.utterance_id: utterance for utterance in scenario.utterances
    }
    quotes: list[str] = []
    for item in evidence:
        utterance_id = str(item.get("utterance_id", item.get("id", ""))).strip()
        quote = str(item.get("quote") or "").strip()
        utterance = utterance_by_id.get(utterance_id)
        normalized_quote = _normalize_evidence_quote(quote)
        if (
            utterance is None
            or len(normalized_quote) < 3
            or normalized_quote not in _normalize_evidence_quote(utterance.text)
        ):
            return False
        quotes.append(quote)
    claim = _fact_match_text(fact)
    evidence_text = " ".join(quotes)
    claim_tokens = _evidence_content_tokens(claim)
    evidence_tokens = _evidence_content_tokens(evidence_text)
    shares_content = bool(claim_tokens.intersection(evidence_tokens)) or any(
        len(claim_token) >= 5
        and len(evidence_token) >= 5
        and claim_token[:5] == evidence_token[:5]
        for claim_token in claim_tokens
        for evidence_token in evidence_tokens
    )
    if not shares_content:
        return False
    claim_numbers = set(re.findall(r"\d+(?:[.,:]\d+)*", claim))
    owner_numbers = set(
        re.findall(r"\d+(?:[.,:]\d+)*", str(fact.get("owner") or ""))
    )
    claim_numbers -= owner_numbers
    evidence_numbers = set(re.findall(r"\d+(?:[.,:]\d+)*", evidence_text))
    if not claim_numbers.issubset(evidence_numbers):
        return False
    normalized_claim = _normalize_text(claim)
    normalized_evidence = _normalize_text(evidence_text)
    for left, right in _OPPOSITE_ACTION_STEMS:
        if (
            left in normalized_claim
            and right in normalized_evidence
            and left not in normalized_evidence
        ) or (
            right in normalized_claim
            and left in normalized_evidence
            and right not in normalized_evidence
        ):
            return False
    return True


def _match_gold_fact(
    scenario: SummaryScenario,
    gold: GoldFact,
    output: NormalizedSummaryOutput,
    sections: Mapping[str, str],
) -> Mapping[str, Any] | None:
    if output.facts is not None:
        candidates = [fact for fact in output.facts if _fact_kind(fact) == gold.kind]
        for fact in candidates:
            if not _contains_all_terms(_fact_match_text(fact), gold.required_terms):
                continue
            evidence_ids = _evidence_ids(fact)
            if (
                not evidence_ids
                or not evidence_ids.intersection(gold.evidence_ids)
                or not _fact_evidence_is_supported(fact, scenario)
            ):
                continue
            return fact
        return None
    section = sections.get(FACT_TO_SECTION[gold.kind], "")
    for claim in _section_claims(section):
        if _contains_all_terms(claim, gold.required_terms):
            return {"kind": gold.kind, "claim": claim}
    return None


def _section_is_empty(text: str) -> bool:
    normalized = _normalize_text(text)
    normalized = re.sub(
        r"\b(нет данных|нет зафиксированных данных|не зафиксировано)\b",
        "",
        normalized,
    )
    return not normalized.strip(" -*•.")


def _percent(numerator: int | float, denominator: int | float) -> float:
    if denominator == 0:
        return 100.0
    return round(float(numerator) / float(denominator) * 100.0, 4)


def score_summary_output(
    scenario: SummaryScenario,
    value: Any,
    *,
    completed: bool = True,
    error: str | None = None,
    wall_time_seconds: float | None = None,
) -> dict[str, Any]:
    output = normalize_summary_output(value)
    sections = parse_markdown_sections(output.summary_text)
    heading_presence = {key: bool(sections[key]) for key in SUMMARY_SECTION_KEYS}
    matched_facts: list[str] = []
    matched_structured: dict[str, Mapping[str, Any]] = {}
    for gold in scenario.gold_facts:
        matched = _match_gold_fact(scenario, gold, output, sections)
        if matched is not None:
            matched_facts.append(gold.fact_id)
            matched_structured[gold.fact_id] = matched

    forbidden_hits: list[dict[str, str]] = []
    searchable = output.summary_text
    if output.facts is not None:
        searchable += "\n" + "\n".join(_fact_claim(fact) for fact in output.facts)
    for forbidden in scenario.forbidden_claims:
        if forbidden.regex:
            hit = re.search(forbidden.pattern, searchable, flags=re.IGNORECASE) is not None
        else:
            hit = _normalize_text(forbidden.pattern) in _normalize_text(searchable)
        if hit:
            forbidden_hits.append(
                {"pattern": forbidden.pattern, "reason": forbidden.reason}
            )

    empty_results: dict[str, bool] = {}
    for kind in scenario.must_be_empty:
        if output.facts is not None:
            empty_results[kind] = not any(
                _fact_kind(fact) == kind for fact in output.facts
            )
        else:
            empty_results[kind] = _section_is_empty(
                sections.get(FACT_TO_SECTION[kind], "")
            )

    exact_hits = [
        term
        for term in scenario.exact_terms
        if term.casefold() in searchable.casefold()
    ]

    utterance_by_id = {
        utterance.utterance_id: utterance for utterance in scenario.utterances
    }
    evidence_checks: list[dict[str, Any]] = []
    if output.facts is not None:
        for fact_index, fact in enumerate(output.facts):
            evidence = _fact_evidence(fact)
            if not evidence:
                evidence_checks.append(
                    {"fact_index": fact_index, "valid": False, "reason": "missing evidence"}
                )
                continue
            for evidence_index, item in enumerate(evidence):
                utterance_id = str(
                    item.get("utterance_id", item.get("id", ""))
                ).strip()
                quote = str(item.get("quote") or "").strip()
                utterance = utterance_by_id.get(utterance_id)
                valid_id = utterance is not None
                normalized_quote = _normalize_evidence_quote(quote)
                valid_quote = bool(
                    utterance is not None
                    and len(normalized_quote) >= 3
                    and normalized_quote
                    in _normalize_evidence_quote(utterance.text)
                )
                evidence_checks.append(
                    {
                        "fact_index": fact_index,
                        "evidence_index": evidence_index,
                        "utterance_id": utterance_id,
                        "valid": valid_id and valid_quote,
                        "reason": (
                            None
                            if valid_id and valid_quote
                            else "unknown utterance id"
                            if not valid_id
                            else "quote is too short or not exact"
                        ),
                    }
                )
            fact_supported = _fact_evidence_is_supported(fact, scenario)
            evidence_checks.append(
                {
                    "fact_index": fact_index,
                    "valid": fact_supported,
                    "reason": (
                        None
                        if fact_supported
                        else "claim is not supported by cited evidence"
                    ),
                }
            )

    slot_checks: list[dict[str, Any]] = []
    if output.facts is not None:
        for gold in scenario.gold_facts:
            matched = matched_structured.get(gold.fact_id)
            if matched is None:
                # Slot scoring is intentionally independent from evidence
                # validity: a fact with a bad citation and a bad owner must
                # fail both metrics instead of disappearing from slot checks.
                matched = next(
                    (
                        fact
                        for fact in output.facts
                        if _fact_kind(fact) == gold.kind
                        and _contains_all_terms(_fact_match_text(fact), gold.required_terms)
                    ),
                    None,
                )
            if matched is None:
                continue
            for field in ("status", "owner", "deadline"):
                expected = getattr(gold, field)
                observed_raw = matched.get(field)
                observed = None if observed_raw is None else str(observed_raw).strip() or None
                slot_checks.append(
                    {
                        "fact_id": gold.fact_id,
                        "field": field,
                        "expected": expected,
                        "observed": observed,
                        "correct": (
                            _normalize_text(observed or "")
                            == _normalize_text(expected or "")
                        ),
                    }
                )

    generated_claims: list[tuple[str, str]] = []
    if output.facts is not None:
        generated_claims = [
            (_fact_kind(fact), _normalize_text(_fact_claim(fact)))
            for fact in output.facts
            if _fact_kind(fact) in FACT_KINDS and _fact_claim(fact)
        ]
    else:
        for kind, section_key in FACT_TO_SECTION.items():
            for line in sections.get(section_key, "").splitlines():
                cleaned = re.sub(r"^\s*[-*•\d.)]+\s*", "", line).strip()
                if cleaned and not _section_is_empty(cleaned):
                    generated_claims.append((kind, _normalize_text(cleaned)))
    unique_generated = set(generated_claims)
    duplicate_count = max(0, len(generated_claims) - len(unique_generated))

    structured_precision_matches = 0
    if output.facts is not None:
        matched_indexes: set[int] = set()
        for gold in scenario.gold_facts:
            for index, fact in enumerate(output.facts):
                if index in matched_indexes or _fact_kind(fact) != gold.kind:
                    continue
                if not _contains_all_terms(_fact_match_text(fact), gold.required_terms):
                    continue
                evidence_ids = _evidence_ids(fact)
                if (
                    not evidence_ids
                    or not evidence_ids.intersection(gold.evidence_ids)
                    or not _fact_evidence_is_supported(fact, scenario)
                ):
                    continue
                matched_indexes.add(index)
                break
        structured_precision_matches = len(matched_indexes)

    completed_ok = bool(completed and not error and output.summary_text)
    return {
        "scenario_id": scenario.scenario_id,
        "completed": completed_ok,
        "error": error,
        "wall_time_seconds": wall_time_seconds,
        "summary_text": output.summary_text,
        "facts": list(output.facts) if output.facts is not None else None,
        "utterance_count": len(scenario.utterances),
        "transcript_char_count": sum(len(item.text) for item in scenario.utterances),
        "rough_transcript_word_count": sum(
            len(item.text.split()) for item in scenario.utterances
        ),
        "headings": {
            "present": heading_presence,
            "complete": all(heading_presence.values()),
            "count": sum(heading_presence.values()),
            "required": len(SUMMARY_SECTION_KEYS),
        },
        "gold_facts": {
            "matched_ids": matched_facts,
            "missing_ids": [
                fact.fact_id
                for fact in scenario.gold_facts
                if fact.fact_id not in matched_facts
            ],
            "matched": len(matched_facts),
            "total": len(scenario.gold_facts),
            "recall_percent": _percent(len(matched_facts), len(scenario.gold_facts)),
        },
        "structured_fact_precision": (
            None
            if output.facts is None
            else {
                "matched": structured_precision_matches,
                "total": len(output.facts),
                "precision_percent": _percent(
                    structured_precision_matches, len(output.facts)
                ),
            }
        ),
        "forbidden": {
            "hits": forbidden_hits,
            "hit_count": len(forbidden_hits),
            "passed": not forbidden_hits,
        },
        "must_be_empty": {
            "results": empty_results,
            "correct": sum(empty_results.values()),
            "total": len(empty_results),
            "accuracy_percent": _percent(sum(empty_results.values()), len(empty_results)),
        },
        "exact_terms": {
            "matched": exact_hits,
            "missing": [term for term in scenario.exact_terms if term not in exact_hits],
            "matched_count": len(exact_hits),
            "total": len(scenario.exact_terms),
            "recall_percent": _percent(len(exact_hits), len(scenario.exact_terms)),
        },
        "evidence": {
            "available": output.facts is not None,
            "checks": evidence_checks,
            "valid": sum(bool(item["valid"]) for item in evidence_checks),
            "total": len(evidence_checks),
            "valid_percent": (
                None
                if output.facts is None
                else _percent(
                    sum(bool(item["valid"]) for item in evidence_checks),
                    len(evidence_checks),
                )
            ),
        },
        "slots": {
            "available": output.facts is not None,
            "checks": slot_checks,
            "correct": sum(bool(item["correct"]) for item in slot_checks),
            "total": len(slot_checks),
            "accuracy_percent": (
                None
                if output.facts is None
                else _percent(
                    sum(bool(item["correct"]) for item in slot_checks),
                    len(slot_checks),
                )
            ),
        },
        "duplicates": {
            "count": duplicate_count,
            "claim_count": len(generated_claims),
            "rate_percent": (
                0.0
                if not generated_claims
                else _percent(duplicate_count, len(generated_claims))
            ),
        },
    }


def _percentile(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def aggregate_summary_scores(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    completed = sum(bool(row.get("completed")) for row in rows)
    headings_complete = sum(bool(_mapping(row["headings"], "headings")["complete"]) for row in rows)
    gold_matched = sum(int(_mapping(row["gold_facts"], "gold_facts")["matched"]) for row in rows)
    gold_total = sum(int(_mapping(row["gold_facts"], "gold_facts")["total"]) for row in rows)
    macro_recall = [
        float(_mapping(row["gold_facts"], "gold_facts")["recall_percent"])
        for row in rows
    ]
    forbidden_hits = sum(int(_mapping(row["forbidden"], "forbidden")["hit_count"]) for row in rows)
    empty_correct = sum(int(_mapping(row["must_be_empty"], "must_be_empty")["correct"]) for row in rows)
    empty_total = sum(int(_mapping(row["must_be_empty"], "must_be_empty")["total"]) for row in rows)
    exact_matched = sum(int(_mapping(row["exact_terms"], "exact_terms")["matched_count"]) for row in rows)
    exact_total = sum(int(_mapping(row["exact_terms"], "exact_terms")["total"]) for row in rows)
    evidence_valid = evidence_total = 0
    evidence_rows = 0
    slot_correct = slot_total = 0
    structured_matched = structured_total = 0
    duplicate_count = duplicate_total = 0
    wall_times: list[float] = []
    for row in rows:
        evidence = _mapping(row["evidence"], "evidence")
        if evidence.get("available"):
            evidence_rows += 1
            evidence_valid += int(evidence["valid"])
            evidence_total += int(evidence["total"])
        slots = _mapping(row["slots"], "slots")
        if slots.get("available"):
            slot_correct += int(slots["correct"])
            slot_total += int(slots["total"])
        precision = row.get("structured_fact_precision")
        if isinstance(precision, Mapping):
            structured_matched += int(precision["matched"])
            structured_total += int(precision["total"])
        duplicates = _mapping(row["duplicates"], "duplicates")
        duplicate_count += int(duplicates["count"])
        duplicate_total += int(duplicates["claim_count"])
        wall = row.get("wall_time_seconds")
        if isinstance(wall, (int, float)):
            wall_times.append(float(wall))
    return {
        "run_count": len(rows),
        "completion_rate_percent": _percent(completed, len(rows)),
        "heading_complete_rate_percent": _percent(headings_complete, len(rows)),
        "gold_fact_recall_micro_percent": _percent(gold_matched, gold_total),
        "gold_fact_recall_macro_percent": (
            round(statistics.fmean(macro_recall), 4) if macro_recall else 100.0
        ),
        "structured_fact_precision_percent": (
            None if not any(row.get("structured_fact_precision") is not None for row in rows)
            else _percent(structured_matched, structured_total)
        ),
        "forbidden_hit_count": forbidden_hits,
        "must_be_empty_accuracy_percent": _percent(empty_correct, empty_total),
        "exact_term_recall_percent": _percent(exact_matched, exact_total),
        "evidence_available_run_count": evidence_rows,
        "evidence_valid_percent": (
            None if evidence_rows == 0 else _percent(evidence_valid, evidence_total)
        ),
        "slot_accuracy_percent": (
            None if evidence_rows == 0 else _percent(slot_correct, slot_total)
        ),
        "duplicate_rate_percent": (
            0.0
            if duplicate_total == 0
            else _percent(duplicate_count, duplicate_total)
        ),
        "wall_time_seconds": {
            "total": round(sum(wall_times), 6),
            "median": round(statistics.median(wall_times), 6) if wall_times else None,
            "p95": (
                round(value, 6)
                if (value := _percentile(wall_times, 0.95)) is not None
                else None
            ),
        },
    }


class GoldDryRunner:
    """Fixture oracle used to test the harness without loading an LLM."""

    label = "fixture-oracle-dry-run"

    def provenance(self) -> Mapping[str, Any]:
        return {"runner": "GoldDryRunner", "model_loaded": False}

    def run(self, scenario: SummaryScenario) -> Mapping[str, Any]:
        facts: list[dict[str, Any]] = []
        utterance_by_id = {
            utterance.utterance_id: utterance for utterance in scenario.utterances
        }
        by_section: dict[str, list[str]] = {key: [] for key in SUMMARY_SECTION_KEYS}
        for gold in scenario.gold_facts:
            evidence = [
                {
                    "utterance_id": evidence_id,
                    "quote": utterance_by_id[evidence_id].text,
                }
                for evidence_id in gold.evidence_ids
            ]
            facts.append(
                {
                    "kind": gold.kind,
                    "claim": gold.claim,
                    "status": gold.status,
                    "owner": gold.owner,
                    "deadline": gold.deadline,
                    "evidence": evidence,
                }
            )
            by_section[FACT_TO_SECTION[gold.kind]].append(gold.claim)
        priority = [
            fact.claim
            for kind in ("decision", "action", "risk", "question", "topic")
            for fact in scenario.gold_facts
            if fact.kind == kind
        ][:3]
        by_section["brief"] = priority
        lines: list[str] = []
        for key in SUMMARY_SECTION_KEYS:
            lines.append(f"## {SECTION_HEADINGS[key]}")
            values = by_section[key]
            lines.extend(f"- {value}" for value in values) if values else lines.append(
                "нет данных"
            )
            lines.append("")
        return {"summary_text": "\n".join(lines).strip(), "facts": facts}


class DialogSummaryServiceRunner:
    def __init__(
        self,
        service: Any,
        model_name: str,
        *,
        label: str,
        max_tokens: int = 1200,
    ) -> None:
        if not callable(getattr(service, "prepare_summary", None)):
            raise SummaryBenchmarkError("runner service must define prepare_summary")
        self.service = service
        self.model_name = model_name
        self.label = label
        self.max_tokens = max_tokens

    def run(self, scenario: SummaryScenario) -> Any:
        summary_text = self.service.prepare_summary(
            scenario_utterances(scenario),
            self.model_name,
            options={"max_tokens": self.max_tokens},
        )
        debug_facts = getattr(self.service, "summary_debug_facts", None)
        if callable(debug_facts):
            facts = debug_facts()
            position_to_fixture_id = {
                f"u{index:06d}": utterance.utterance_id
                for index, utterance in enumerate(scenario.utterances, start=1)
            }
            remapped_facts: list[dict[str, Any]] = []
            for raw_fact in facts:
                fact = dict(raw_fact)
                remapped_evidence: list[dict[str, Any]] = []
                for raw_evidence in fact.get("evidence") or []:
                    evidence = dict(raw_evidence)
                    production_id = str(evidence.get("utterance_id") or "")
                    evidence["utterance_id"] = position_to_fixture_id.get(
                        production_id,
                        production_id,
                    )
                    remapped_evidence.append(evidence)
                fact["evidence"] = remapped_evidence
                remapped_facts.append(fact)
            return {"summary_text": summary_text, "facts": remapped_facts}
        return summary_text

    def provenance(self) -> Mapping[str, Any]:
        backend = getattr(self.service, "backend", None)
        result: dict[str, Any] = {
            "runner": type(self).__name__,
            "service_class": type(self.service).__name__,
            "backend_class": type(backend).__name__ if backend is not None else None,
            "model": self.model_name,
            "max_tokens": self.max_tokens,
        }
        try:
            import llama_cpp

            result["llama_cpp_version"] = getattr(llama_cpp, "__version__", None)
        except Exception:
            result["llama_cpp_version"] = None
        model_paths = getattr(backend, "_model_paths", None)
        if isinstance(model_paths, Mapping):
            raw_path = model_paths.get(self.model_name)
            if raw_path:
                path = Path(str(raw_path)).resolve()
                if path.is_file():
                    result["model_file"] = {
                        "path": str(path),
                        "size_bytes": path.stat().st_size,
                        "sha256": _sha256(path),
                    }
        return result


def _runner_provenance(runner: ScenarioRunner) -> Mapping[str, Any]:
    provider = getattr(runner, "provenance", None)
    if not callable(provider):
        return {}
    value = provider()
    return value if isinstance(value, Mapping) else {}


def run_summary_benchmark(
    panel: SummaryFixturePanel,
    runner: ScenarioRunner,
    *,
    repeats: int = 1,
    scenario_ids: set[str] | None = None,
) -> dict[str, Any]:
    if repeats < 1:
        raise SummaryBenchmarkError("repeats must be positive")
    selected = [
        scenario
        for scenario in panel.scenarios
        if scenario_ids is None or scenario.scenario_id in scenario_ids
    ]
    if not selected:
        raise SummaryBenchmarkError("no fixture scenarios selected")
    unknown = (scenario_ids or set()) - {item.scenario_id for item in panel.scenarios}
    if unknown:
        raise SummaryBenchmarkError(f"unknown scenario ids: {sorted(unknown)}")
    rows: list[dict[str, Any]] = []
    for repeat in range(1, repeats + 1):
        for scenario in selected:
            started = time.perf_counter()
            error: str | None = None
            value: Any = ""
            try:
                value = runner.run(scenario)
            except Exception as exc:  # benchmark must preserve per-case failures
                error = f"{type(exc).__name__}: {exc}"
            elapsed = time.perf_counter() - started
            scored = score_summary_output(
                scenario,
                value,
                completed=error is None,
                error=error,
                wall_time_seconds=elapsed,
            )
            scored["repeat"] = repeat
            rows.append(scored)
    return {
        "schema_version": SUMMARY_BENCHMARK_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "panel": {
            "id": panel.panel_id,
            "schema_version": panel.schema_version,
            "path": str(panel.fixture_path),
            "sha256": panel.fixture_sha256,
            "scenario_count": len(selected),
        },
        "implementation": {"label": runner.label},
        "repeats": repeats,
        "summary": aggregate_summary_scores(rows),
        "runs": rows,
        "provenance": {
            "harness_sha256": _sha256(Path(__file__).resolve()),
            "production_summary_sha256": _sha256(
                Path(__file__).resolve().with_name("summary.py")
            ),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "implementation": dict(_runner_provenance(runner)),
        },
    }


def rescore_captured_results(
    panel: SummaryFixturePanel,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    captured_rows = _list(payload.get("runs"), "results.runs")
    by_id = {scenario.scenario_id: scenario for scenario in panel.scenarios}
    rescored: list[dict[str, Any]] = []
    for index, raw in enumerate(captured_rows):
        row = _mapping(raw, f"results.runs[{index}]")
        scenario_id = _string(row.get("scenario_id"), f"results.runs[{index}].scenario_id")
        scenario = by_id.get(scenario_id)
        if scenario is None:
            raise SummaryBenchmarkError(f"captured result has unknown scenario: {scenario_id}")
        value = {
            "summary_text": row.get("summary_text", row.get("text", "")),
            "facts": row.get("facts"),
        }
        scored = score_summary_output(
            scenario,
            value,
            completed=bool(row.get("completed", True)),
            error=str(row["error"]) if row.get("error") else None,
            wall_time_seconds=(
                float(row["wall_time_seconds"])
                if isinstance(row.get("wall_time_seconds"), (int, float))
                else None
            ),
        )
        scored["repeat"] = int(row.get("repeat", 1))
        rescored.append(scored)
    label = "rescored-captured-results"
    implementation = payload.get("implementation")
    if isinstance(implementation, Mapping) and implementation.get("label"):
        label = f"rescored:{implementation['label']}"
    return {
        "schema_version": SUMMARY_BENCHMARK_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "panel": {
            "id": panel.panel_id,
            "schema_version": panel.schema_version,
            "path": str(panel.fixture_path),
            "sha256": panel.fixture_sha256,
            "scenario_count": len({row["scenario_id"] for row in rescored}),
        },
        "implementation": {"label": label},
        "repeats": max((int(row["repeat"]) for row in rescored), default=0),
        "summary": aggregate_summary_scores(rescored),
        "runs": rescored,
        "provenance": {
            "harness_sha256": _sha256(Path(__file__).resolve()),
            "production_summary_sha256": _sha256(
                Path(__file__).resolve().with_name("summary.py")
            ),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
        },
    }


def build_markdown_report(report: Mapping[str, Any]) -> str:
    summary = _mapping(report.get("summary"), "report.summary")
    panel = _mapping(report.get("panel"), "report.panel")
    implementation = _mapping(report.get("implementation"), "report.implementation")
    wall = _mapping(summary.get("wall_time_seconds"), "report.summary.wall_time_seconds")
    rows = [
        "# Summary evaluation",
        "",
        f"- Panel: `{panel.get('id')}` ({panel.get('scenario_count')} scenarios)",
        f"- Fixture SHA256: `{panel.get('sha256')}`",
        f"- Implementation: `{implementation.get('label')}`",
        f"- Repeats: {report.get('repeats')}",
        "",
        "| Metric | Result |",
        "|---|---:|",
        f"| Completion | {summary.get('completion_rate_percent')}% |",
        f"| All headings | {summary.get('heading_complete_rate_percent')}% |",
        f"| Gold fact recall (micro) | {summary.get('gold_fact_recall_micro_percent')}% |",
        f"| Gold fact recall (macro) | {summary.get('gold_fact_recall_macro_percent')}% |",
        f"| Structured fact precision | {_display_optional_percent(summary.get('structured_fact_precision_percent'))} |",
        f"| Forbidden hits | {summary.get('forbidden_hit_count')} |",
        f"| Empty-section accuracy | {summary.get('must_be_empty_accuracy_percent')}% |",
        f"| Exact-term recall | {summary.get('exact_term_recall_percent')}% |",
        f"| Evidence validity | {_display_optional_percent(summary.get('evidence_valid_percent'))} |",
        f"| Structured slot accuracy | {_display_optional_percent(summary.get('slot_accuracy_percent'))} |",
        f"| Duplicate rate | {summary.get('duplicate_rate_percent')}% |",
        f"| Median wall time | {_display_seconds(wall.get('median'))} |",
        f"| p95 wall time | {_display_seconds(wall.get('p95'))} |",
        "",
        "## Per scenario",
        "",
        "| Scenario | Run | Complete | Recall | Forbidden | Evidence | Time |",
        "|---|---:|:---:|---:|---:|---:|---:|",
    ]
    for raw in _list(report.get("runs"), "report.runs"):
        row = _mapping(raw, "report.run")
        facts = _mapping(row.get("gold_facts"), "report.run.gold_facts")
        forbidden = _mapping(row.get("forbidden"), "report.run.forbidden")
        evidence = _mapping(row.get("evidence"), "report.run.evidence")
        evidence_value = evidence.get("valid_percent")
        rows.append(
            "| {scenario} | {repeat} | {completed} | {recall}% | {forbidden} | "
            "{evidence} | {wall} |".format(
                scenario=row.get("scenario_id"),
                repeat=row.get("repeat"),
                completed="yes" if row.get("completed") else "no",
                recall=facts.get("recall_percent"),
                forbidden=forbidden.get("hit_count"),
                evidence=("n/a" if evidence_value is None else f"{evidence_value}%"),
                wall=_display_seconds(row.get("wall_time_seconds")),
            )
        )
    return "\n".join(rows) + "\n"


def _display_optional_percent(value: object) -> str:
    return "n/a" if value is None else f"{value}%"


def _display_seconds(value: object) -> str:
    return "n/a" if value is None else f"{float(value):.3f} s"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _load_adapter(spec: str) -> Any:
    module_name, separator, attribute_name = spec.partition(":")
    if not separator or not module_name or not attribute_name:
        raise SummaryBenchmarkError("adapter must use MODULE:ATTRIBUTE syntax")
    module = importlib.import_module(module_name)
    value = getattr(module, attribute_name)
    if isinstance(value, type):
        value = value()
    elif callable(value) and not callable(getattr(value, "prepare_summary", None)):
        value = value()
    return value


def _build_runner(args: argparse.Namespace) -> ScenarioRunner:
    if args.backend == "fake":
        return GoldDryRunner()
    if args.backend == "adapter":
        service = _load_adapter(args.adapter)
        return DialogSummaryServiceRunner(
            service,
            args.model,
            label=f"adapter:{args.adapter}",
            max_tokens=args.max_tokens,
        )
    if args.backend == "ollama":
        service = DialogSummaryService(OllamaService(base_url=args.ollama_url))
        return DialogSummaryServiceRunner(
            service,
            args.model,
            label=f"current:ollama:{args.model}",
            max_tokens=args.max_tokens,
        )
    backend = BuiltinGgufSummaryService(
        device_mode=args.device,
        device_index=args.device_index,
        local_model_path=args.local_model,
    )
    return DialogSummaryServiceRunner(
        DialogSummaryService(backend),
        args.model,
        label=f"current:builtin:{args.model}",
        max_tokens=args.max_tokens,
    )


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURE_PATH)
    parser.add_argument(
        "--backend",
        choices=("fake", "builtin", "ollama", "adapter"),
        default="fake",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Use the deterministic fixture oracle; never load or contact a model",
    )
    parser.add_argument("--adapter", help="Candidate factory/service as MODULE:ATTRIBUTE")
    parser.add_argument("--model", default=DEFAULT_SUMMARY_MODEL)
    parser.add_argument("--local-model", type=Path)
    parser.add_argument("--device", choices=("auto", "cpu", "cuda", "metal"), default="auto")
    parser.add_argument("--device-index", type=int)
    parser.add_argument("--ollama-url", default="http://localhost:11434")
    parser.add_argument("--max-tokens", type=int, default=1200)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--scenario", action="append", dest="scenarios")
    parser.add_argument(
        "--score-results",
        type=Path,
        help="Re-score an existing report instead of invoking a backend",
    )
    parser.add_argument("--output", type=Path, default=Path("summary_benchmark.json"))
    parser.add_argument("--markdown", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _argument_parser().parse_args(argv)
    if args.dry_run:
        args.backend = "fake"
    if args.backend == "adapter" and not args.adapter:
        raise SystemExit("--adapter is required with --backend adapter")
    if args.max_tokens < 1:
        raise SystemExit("--max-tokens must be positive")
    panel = load_summary_fixture_panel(args.fixtures)
    if args.score_results:
        try:
            captured = json.loads(args.score_results.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"cannot read captured results: {exc}") from exc
        report = rescore_captured_results(panel, _mapping(captured, "results"))
    else:
        report = run_summary_benchmark(
            panel,
            _build_runner(args),
            repeats=args.repeats,
            scenario_ids=set(args.scenarios) if args.scenarios else None,
        )
    _atomic_write(args.output, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    markdown_path = args.markdown or args.output.with_suffix(".md")
    _atomic_write(markdown_path, build_markdown_report(report))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
