from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import math
import multiprocessing
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Iterable
from urllib import error, request
from urllib.parse import quote

from .config import available_memory_mb, data_dir
from .diagnostics import get_logger
from .runtime import build_capabilities
from .model_download import (
    DownloadCancelled,
    ModelDownloadProgress,
    ModelDownloadRequest,
    ModelDownloadResult,
    ModelDownloadService,
)
from .models import Utterance
from .transcription import (
    huggingface_download_mode,
    huggingface_token,
    list_whisper_devices,
    normalize_proxy_environment,
)

SUMMARY_PROMPT_VERSION = "summary_ru_v2"
SUMMARY_BACKEND_AUTO = "auto"
SUMMARY_BACKEND_BUILTIN_GGUF = "builtin_gguf"
SUMMARY_BACKEND_OLLAMA = "ollama"
SUMMARY_BACKEND_API = "api"
SUMMARY_BACKENDS = {
    SUMMARY_BACKEND_AUTO,
    SUMMARY_BACKEND_API,
    SUMMARY_BACKEND_BUILTIN_GGUF,
    SUMMARY_BACKEND_OLLAMA,
}
SUMMARY_MODEL_AUTO = "auto"
DEFAULT_SUMMARY_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
DEFAULT_SUMMARY_API_PROVIDER = "openai"
OLLAMA_BASE_URL = "http://localhost:11434"
SUMMARY_DOWNLOAD_ALLOW_PATTERNS = ("*.gguf", "*.GGUF")
SUMMARY_DEFAULT_MAX_TOKENS = 1200
SUMMARY_PROMPT_RESERVE_TOKENS = 1100
SUMMARY_CHARS_PER_TOKEN_SAFETY = 1.6
SUMMARY_SYSTEM_PROMPT = (
    "Ты аккуратный помощник для саммаризации русскоязычных рабочих созвонов. "
    "Отвечай только полезным итоговым текстом на русском, не продолжай расшифровку, "
    "не повторяй одну фразу много раз и не выдумывай факты."
)
SUMMARY_REQUIRED_HEADINGS = (
    "кратко",
    "основные темы",
    "решения",
    "задачи",
    "открытые вопросы",
    "риски/важные замечания",
)
SUMMARY_FACT_KEYS = (
    "topics",
    "decisions",
    "tasks",
    "questions",
    "risks",
    "evidence_terms",
)
SUMMARY_FACT_LIMITS = {
    "topics": 6,
    "decisions": 5,
    "tasks": 5,
    "questions": 5,
    "risks": 5,
    "evidence_terms": 8,
}
SUMMARY_TRUNCATION_REASONS = {"length", "max_tokens", "max_length", "context_length"}
SUMMARY_STOP_WORDS = {
    "данных",
    "диалога",
    "диалог",
    "задачи",
    "задача",
    "решения",
    "решение",
    "вопросы",
    "вопрос",
    "риски",
    "риск",
    "основные",
    "темы",
    "тема",
    "кратко",
    "нужно",
    "можно",
    "будет",
    "были",
    "было",
    "есть",
    "нет",
    "обсуждаются",
    "обсуждали",
    "сделать",
    "система",
    "системы",
    "работы",
    "работа",
    "ошибки",
    "ошибка",
    "проверка",
    "проверить",
}
logger = get_logger()


@dataclass(frozen=True)
class SummaryModelSpec:
    name: str
    label: str
    parameters: str
    complexity: int
    estimated_memory_mb: int
    recommended_vram_mb: int
    input_budget_chars: int
    ollama_name: str
    gguf_repos: tuple[str, ...]
    manual_download_filename: str | None = None
    gguf_file_patterns: tuple[str, ...] = (
        r"(?i).*q4[_-]k[_-]m.*\.gguf$",
        r"(?i).*Q4_K_M.*\.gguf$",
    )

    @property
    def combo_label(self) -> str:
        return f"{self.label}    {self.parameters}"

    @property
    def slug(self) -> str:
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", self.name).strip("_")


@dataclass(frozen=True)
class SummaryApiProviderSpec:
    provider_id: str
    label: str
    base_url: str
    default_model: str
    context_budget_chars: int


@dataclass(frozen=True)
class SummaryApiProfile:
    provider: str = DEFAULT_SUMMARY_API_PROVIDER
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    context_budget_chars: int = 48_000

    def normalized(self) -> "SummaryApiProfile":
        provider_spec = summary_api_provider_by_id(self.provider)
        base_url = (self.base_url or provider_spec.base_url).strip().rstrip("/")
        model = (self.model or provider_spec.default_model).strip()
        api_key = (self.api_key or "").strip()
        try:
            budget = int(self.context_budget_chars)
        except (TypeError, ValueError):
            budget = provider_spec.context_budget_chars
        budget = max(8_000, min(240_000, budget))
        return SummaryApiProfile(
            provider=provider_spec.provider_id,
            base_url=base_url,
            model=model,
            api_key=api_key,
            context_budget_chars=budget,
        )

    @property
    def storage_model_name(self) -> str:
        profile = self.normalized()
        return f"{profile.provider}:{profile.model}"

    @property
    def display_label(self) -> str:
        profile = self.normalized()
        provider = summary_api_provider_by_id(profile.provider)
        return f"API · {provider.label} · {profile.model}"

    def to_json(self) -> dict[str, object]:
        profile = self.normalized()
        return {
            "base_url": profile.base_url,
            "model": profile.model,
            "api_key": profile.api_key,
            "context_budget_chars": profile.context_budget_chars,
        }


@dataclass(frozen=True)
class SummaryProgress:
    stage: str
    completed_units: int
    total_units: int | None
    percent: int | None
    label: str
    detail: str | None = None

    @property
    def progress_percent(self) -> int:
        if self.percent is not None:
            return max(0, min(100, self.percent))
        if not self.total_units:
            return 0
        return max(0, min(100, round(self.completed_units / self.total_units * 100)))


@dataclass(frozen=True)
class SummaryGenerationResult:
    text: str
    finish_reason: str | None = None
    generated_tokens: int | None = None
    backend: str | None = None
    model: str | None = None
    stage: str | None = None


@dataclass(frozen=True)
class SummaryHardwareEstimate:
    label: str
    warning: str | None
    available_memory_mb: int | None
    selected_vram_mb: int | None


@dataclass(frozen=True)
class SummaryModelRecommendation:
    spec: SummaryModelSpec
    reason: str
    hardware_label: str


SUMMARY_API_PROVIDERS: tuple[SummaryApiProviderSpec, ...] = (
    SummaryApiProviderSpec(
        "openai",
        "OpenAI / ChatGPT",
        "https://api.openai.com/v1",
        "gpt-4o-mini",
        64_000,
    ),
    SummaryApiProviderSpec(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com",
        "deepseek-chat",
        64_000,
    ),
    SummaryApiProviderSpec(
        "xai",
        "Grok / xAI",
        "https://api.x.ai/v1",
        "grok-3-mini",
        64_000,
    ),
    SummaryApiProviderSpec(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        "openai/gpt-4o-mini",
        64_000,
    ),
    SummaryApiProviderSpec(
        "custom",
        "Custom OpenAI-compatible",
        "https://api.example.com/v1",
        "model-name",
        48_000,
    ),
)


SUMMARY_MODELS: tuple[SummaryModelSpec, ...] = (
    SummaryModelSpec(
        "phi4-mini:3.8b-q4_K_M",
        "Phi-4-mini",
        "3.8B",
        1,
        3_000,
        6_000,
        28_000,
        "phi4-mini:3.8b-q4_K_M",
        (
            "tensorblock/Phi-4-mini-instruct-GGUF",
            "unsloth/Phi-4-mini-instruct-GGUF",
        ),
    ),
    SummaryModelSpec(
        "qwen3:4b-instruct-2507-q4_K_M",
        "Qwen3 4B Instruct",
        "4B",
        2,
        3_300,
        6_000,
        32_000,
        "qwen3:4b-instruct-2507-q4_K_M",
        ("Qwen/Qwen3-4B-GGUF",),
    ),
    SummaryModelSpec(
        "gemma3:4b-it-q4_K_M",
        "Gemma 3 4B IT",
        "4B",
        3,
        3_400,
        6_000,
        30_000,
        "gemma3:4b-it-q4_K_M",
        (
            "unsloth/gemma-3-4b-it-GGUF",
            "lmstudio-community/gemma-3-4b-it-GGUF",
        ),
        manual_download_filename="gemma-3-4b-it-IQ4_NL.gguf",
    ),
    SummaryModelSpec(
        "mistral:7b-instruct-v0.3-q4_K_M",
        "Mistral 7B Instruct",
        "7B",
        4,
        5_000,
        8_000,
        24_000,
        "mistral:7b-instruct-v0.3-q4_K_M",
        (
            "bartowski/Mistral-7B-Instruct-v0.3-GGUF",
            "macandchiz/Mistral-7B-Instruct-v0.3-GGUF",
            "LiteLLMs/Mistral-7B-Instruct-v0.3-GGUF",
        ),
    ),
    SummaryModelSpec(
        "llama3.1:8b-instruct-q4_K_M",
        "Llama 3.1 8B Instruct",
        "8B",
        5,
        5_600,
        8_000,
        28_000,
        "llama3.1:8b-instruct-q4_K_M",
        (
            "bartowski/Meta-Llama-3.1-8B-Instruct-GGUF",
            "lmstudio-community/Meta-Llama-3.1-8B-Instruct-GGUF",
        ),
    ),
    SummaryModelSpec(
        "qwen3:8b-q4_K_M",
        "Qwen3 8B",
        "8B",
        6,
        5_800,
        8_000,
        32_000,
        "qwen3:8b-q4_K_M",
        (
            "Qwen/Qwen3-8B-GGUF",
            "macandchiz/Qwen3-8B-GGUF",
            "Antigma/Qwen3-8B-GGUF",
        ),
    ),
    SummaryModelSpec(
        "yandex/YandexGPT-5-Lite-8B-instruct-GGUF:Q4_K_M",
        "YandexGPT-5 Lite",
        "8B",
        7,
        6_200,
        8_000,
        26_000,
        "yandex/YandexGPT-5-Lite-8B-instruct-GGUF:Q4_K_M",
        (
            "yandex/YandexGPT-5-Lite-8B-instruct-GGUF",
            "mradermacher/YandexGPT-5-Lite-8B-instruct-GGUF",
            "itlwas/YandexGPT-5-Lite-8B-instruct-Q4_K_M-GGUF",
        ),
    ),
    SummaryModelSpec(
        "gemma3:12b-it-q4_K_M",
        "Gemma 3 12B IT",
        "12B",
        8,
        8_500,
        16_000,
        34_000,
        "gemma3:12b-it-q4_K_M",
        (
            "unsloth/gemma-3-12b-it-GGUF",
            "eaddario/gemma-3-12b-it-GGUF",
            "lthn/Gemma3-12B-IT-GGUF",
        ),
    ),
    SummaryModelSpec(
        "qwen3:14b-q4_K_M",
        "Qwen3 14B",
        "14B",
        9,
        9_800,
        16_000,
        40_000,
        "qwen3:14b-q4_K_M",
        (
            "Qwen/Qwen3-14B-GGUF",
            "lmstudio-community/Qwen3-14B-GGUF",
        ),
    ),
)


def summary_model_specs() -> tuple[SummaryModelSpec, ...]:
    return SUMMARY_MODELS


def summary_api_provider_specs() -> tuple[SummaryApiProviderSpec, ...]:
    return SUMMARY_API_PROVIDERS


def summary_api_provider_by_id(provider_id: str | None) -> SummaryApiProviderSpec:
    normalized = (provider_id or DEFAULT_SUMMARY_API_PROVIDER).strip().lower()
    for spec in SUMMARY_API_PROVIDERS:
        if spec.provider_id == normalized:
            return spec
    for spec in SUMMARY_API_PROVIDERS:
        if spec.provider_id == DEFAULT_SUMMARY_API_PROVIDER:
            return spec
    return SUMMARY_API_PROVIDERS[0]


def summary_api_default_profiles() -> dict[str, SummaryApiProfile]:
    return {
        spec.provider_id: SummaryApiProfile(
            provider=spec.provider_id,
            base_url=spec.base_url,
            model=spec.default_model,
            context_budget_chars=spec.context_budget_chars,
        )
        for spec in SUMMARY_API_PROVIDERS
    }


def summary_api_profile_from_mapping(
    provider_id: str,
    payload: object,
) -> SummaryApiProfile:
    provider = summary_api_provider_by_id(provider_id)
    if not isinstance(payload, dict):
        return summary_api_default_profiles()[provider.provider_id]
    return SummaryApiProfile(
        provider=provider.provider_id,
        base_url=str(payload.get("base_url") or provider.base_url),
        model=str(payload.get("model") or provider.default_model),
        api_key=str(payload.get("api_key") or ""),
        context_budget_chars=_int_or_none(payload.get("context_budget_chars"))
        or provider.context_budget_chars,
    ).normalized()


def summary_api_model_spec(profile: SummaryApiProfile) -> SummaryModelSpec:
    normalized = profile.normalized()
    provider = summary_api_provider_by_id(normalized.provider)
    return SummaryModelSpec(
        normalized.storage_model_name,
        normalized.display_label,
        "API",
        0,
        0,
        0,
        normalized.context_budget_chars,
        "",
        (),
    )


def resolve_summary_backend(backend: str | None) -> str:
    normalized = (backend or SUMMARY_BACKEND_AUTO).strip().lower()
    if normalized == SUMMARY_BACKEND_API:
        return SUMMARY_BACKEND_API
    if normalized == SUMMARY_BACKEND_OLLAMA:
        return SUMMARY_BACKEND_OLLAMA
    if normalized == SUMMARY_BACKEND_BUILTIN_GGUF:
        return SUMMARY_BACKEND_BUILTIN_GGUF
    return SUMMARY_BACKEND_BUILTIN_GGUF


def summary_model_is_selected(name: str | None) -> bool:
    return bool(name and name not in {SUMMARY_MODEL_AUTO, "none", ""})


def summary_model_by_name(name: str | None) -> SummaryModelSpec:
    for spec in SUMMARY_MODELS:
        if spec.name == name:
            return spec
    for spec in SUMMARY_MODELS:
        if spec.name == DEFAULT_SUMMARY_MODEL:
            return spec
    return SUMMARY_MODELS[0]


def summary_model_repository_url(name: str | None) -> str:
    spec = summary_model_by_name(name)
    repo_id = spec.gguf_repos[0] if spec.gguf_repos else ""
    return f"https://huggingface.co/{repo_id}" if repo_id else "https://huggingface.co/models"


def summary_model_manual_download_url(name: str | None) -> str:
    spec = summary_model_by_name(name)
    repo_id = spec.gguf_repos[0] if spec.gguf_repos else ""
    if repo_id and spec.manual_download_filename:
        filename = quote(spec.manual_download_filename, safe="/")
        return f"https://huggingface.co/{repo_id}/resolve/main/{filename}?download=true"
    return summary_model_repository_url(name)


def summary_model_ollama_tag(name: str | None) -> str:
    return summary_model_by_name(name).ollama_name


def ollama_command_available() -> bool:
    return shutil.which("ollama") is not None


def ollama_service_available(
    base_url: str = OLLAMA_BASE_URL,
    timeout: float = 0.35,
) -> bool:
    try:
        with request.urlopen(
            f"{base_url.rstrip('/')}/api/version",
            timeout=timeout,
        ):
            return True
    except Exception:
        return False


def ollama_is_available() -> bool:
    return ollama_command_available() or ollama_service_available()


def recommend_summary_model(
    device_mode: str = "auto",
    device_index: int | None = None,
) -> SummaryModelRecommendation:
    available_ram = available_memory_mb()
    vram = _selected_cuda_vram_mb(device_mode, device_index)
    hardware_label = "CPU"
    if device_mode == "auto":
        vram = _best_cuda_vram_mb()
        hardware_label = "Авто · CPU" if vram is None else f"Авто · CUDA {_format_memory(vram)}"
    elif device_mode == "cuda":
        index = 0 if device_index is None else device_index
        hardware_label = f"CUDA {index}"
    if vram is not None:
        if vram >= 16_000:
            return SummaryModelRecommendation(
                summary_model_by_name("qwen3:14b-q4_K_M"),
                "обнаружена GPU примерно на 16 GB+ VRAM",
                hardware_label,
            )
        if vram >= 8_000:
            return SummaryModelRecommendation(
                summary_model_by_name("qwen3:8b-q4_K_M"),
                "обнаружена GPU примерно на 8 GB+ VRAM",
                hardware_label,
            )
        if vram >= 6_000:
            return SummaryModelRecommendation(
                summary_model_by_name(DEFAULT_SUMMARY_MODEL),
                "обнаружена GPU примерно на 6 GB+ VRAM",
                hardware_label,
            )
        return SummaryModelRecommendation(
            summary_model_by_name("phi4-mini:3.8b-q4_K_M"),
            "VRAM мало, выбран лёгкий вариант",
            hardware_label,
        )
    if available_ram is not None and available_ram >= 20_000:
        return SummaryModelRecommendation(
            summary_model_by_name("qwen3:8b-q4_K_M"),
            f"CUDA GPU не найдена, но доступно {_format_memory(available_ram)} RAM",
            hardware_label,
        )
    if available_ram is not None and available_ram < 8_000:
        return SummaryModelRecommendation(
            summary_model_by_name("phi4-mini:3.8b-q4_K_M"),
            f"CUDA GPU не найдена, доступно только {_format_memory(available_ram)} RAM",
            hardware_label,
        )
    return SummaryModelRecommendation(
        summary_model_by_name(DEFAULT_SUMMARY_MODEL),
        "универсальный вариант для CPU/неизвестной конфигурации",
        hardware_label,
    )


def format_summary_transcript_line(utterance: Utterance) -> str:
    timestamp = datetime.fromtimestamp(utterance.started_at).strftime("%Y-%m-%d %H:%M:%S")
    speaker = "Я"
    if utterance.source == "remote":
        speaker = utterance.speaker_display_name or "Собеседник"
    text = " ".join(utterance.text.split())
    return f"{timestamp} / {speaker} / {text}"


def transcript_lines_for_summary(utterances: Iterable[Utterance]) -> list[str]:
    return [
        format_summary_transcript_line(utterance)
        for utterance in utterances
        if utterance.text.strip()
    ]


def chunk_transcript_lines(
    lines: list[str],
    max_chars: int,
) -> list[list[str]]:
    if not lines:
        return []
    budget = max(4_000, max_chars)
    chunks: list[list[str]] = []
    current: list[str] = []
    current_size = 0
    for raw_line in lines:
        for line in _split_line_for_budget(raw_line, budget):
            line_size = len(line) + 1
            if current and current_size + line_size > budget:
                chunks.append(current)
                current = []
                current_size = 0
            current.append(line)
            current_size += line_size
    if current:
        chunks.append(current)
    return chunks


def _split_line_for_budget(line: str, budget: int) -> list[str]:
    if len(line) <= budget:
        return [line]
    parts: list[str] = []
    remaining = line
    while len(remaining) > budget:
        split_at = remaining.rfind(" ", 0, budget)
        if split_at < max(200, budget // 2):
            split_at = budget
        parts.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    if remaining:
        parts.append(remaining)
    return parts


def summary_chunk_char_budget(
    spec: SummaryModelSpec,
    max_tokens: int = SUMMARY_DEFAULT_MAX_TOKENS,
) -> int:
    context_tokens = _context_tokens_for_spec(spec)
    usable_tokens = max(
        1024,
        context_tokens - max_tokens - SUMMARY_PROMPT_RESERVE_TOKENS,
    )
    safe_chars = math.floor(usable_tokens * SUMMARY_CHARS_PER_TOKEN_SAFETY)
    return max(3_000, min(spec.input_budget_chars, safe_chars))


def _summary_max_tokens(options: dict[str, object] | None) -> int:
    try:
        value = int((options or {}).get("max_tokens") or SUMMARY_DEFAULT_MAX_TOKENS)
    except (TypeError, ValueError):
        return SUMMARY_DEFAULT_MAX_TOKENS
    return max(256, value)


def build_summary_prompt(transcript: str) -> str:
    return (
        "Ты готовишь структурное саммери русскоязычного созвона. "
        "Опирайся только на расшифровку. Если раздел пустой, напиши \"нет данных\".\n\n"
        "Важно: не копируй расшифровку подряд, не продолжай диалог и не повторяй "
        "одну и ту же фразу. Ответ должен быть именно саммери.\n\n"
        "Формат ответа строго:\n"
        "## Кратко\n"
        "## Основные темы\n"
        "## Решения\n"
        "## Задачи\n"
        "## Открытые вопросы\n"
        "## Риски/важные замечания\n\n"
        "Расшифровка:\n"
        f"{transcript}"
    )


def build_chunk_prompt(transcript: str, chunk_index: int, total_chunks: int) -> str:
    return (
        f"Это часть {chunk_index}/{total_chunks} длинного диалога. "
        "Извлеки только явно подтверждённые факты из расшифровки. "
        "Не делай красивое саммери, не добавляй выводы от себя и не превращай "
        "одиночное случайное упоминание в главную тему.\n\n"
        "Верни компактную структуру на русском:\n"
        "topics: [...]\n"
        "decisions: [...]\n"
        "tasks: [...]\n"
        "questions: [...]\n"
        "risks: [...]\n"
        "evidence_terms: [...]\n\n"
        "Каждый пункт должен быть коротким и опираться на конкретную фразу ниже. "
        "Если данных нет, используй пустой список [].\n\n"
        "Расшифровка:\n"
        f"{transcript}"
    )


def build_reduce_prompt(partial_summaries: list[str]) -> str:
    joined = "\n\n---\n\n".join(partial_summaries)
    return (
        "Ниже извлечённые факты из частей одного диалога. Объедини их в один "
        "краткий список фактов, удали дубли и слабые обобщения. Не добавляй "
        "ничего, чего нет в исходных фактах.\n\n"
        "Жёсткий лимит: не больше 6 коротких пунктов в topics и не больше 5 "
        "коротких пунктов в остальных списках. Пункт — одна строка до 120 символов. "
        "Не пиши пояснения, вступления, Markdown и длинные абзацы.\n\n"
        "Сохрани структуру:\n"
        "topics: [...]\n"
        "decisions: [...]\n"
        "tasks: [...]\n"
        "questions: [...]\n"
        "risks: [...]\n"
        "evidence_terms: [...]\n\n"
        f"{joined}"
    )


def build_polish_prompt(reduced_facts: str) -> str:
    return (
        "Ниже проверенные факты из созвона. Оформи их как финальное саммери "
        "на русском в Markdown. Не добавляй новые факты и не усиливай слабые "
        "упоминания. Каждый пункт заканчивай точкой. Если для раздела нет фактов, "
        "напиши ровно \"нет данных\".\n\n"
        "Жёсткий лимит: весь ответ до 900 слов, в разделе \"Кратко\" максимум "
        "2 предложения, в остальных разделах максимум 3 пункта. Если фактов больше, "
        "выбери самые важные. Обязательно завершай последний раздел полностью.\n\n"
        "Формат ответа строго, все 6 заголовков обязательны и в этом порядке:\n"
        "## Кратко\n"
        "## Основные темы\n"
        "## Решения\n"
        "## Задачи\n"
        "## Открытые вопросы\n"
        "## Риски/важные замечания\n\n"
        "Пиши сжато: 1 абзац в разделе \"Кратко\", далее до 6 коротких пунктов "
        "на раздел.\n\n"
        "Факты:\n"
        f"{reduced_facts}"
    )


def render_summary_from_facts(reduced_facts: str) -> str:
    compact = compact_fact_blocks([reduced_facts])
    facts = _fact_dict_from_compact(compact)
    topics = facts.get("topics", [])
    decisions = facts.get("decisions", [])
    tasks = facts.get("tasks", [])
    questions = facts.get("questions", [])
    risks = facts.get("risks", [])
    brief_parts: list[str] = []
    if topics:
        brief_parts.append("Основной фокус: " + "; ".join(topics[:2]) + ".")
    if decisions:
        brief_parts.append("Зафиксированы решения: " + "; ".join(decisions[:2]) + ".")
    if tasks:
        brief_parts.append("К выполнению: " + "; ".join(tasks[:2]) + ".")
    brief = " ".join(brief_parts) if brief_parts else "нет данных"
    return "\n".join(
        [
            "## Кратко",
            brief,
            "",
            "## Основные темы",
            _render_fact_section(topics),
            "",
            "## Решения",
            _render_fact_section(decisions),
            "",
            "## Задачи",
            _render_fact_section(tasks),
            "",
            "## Открытые вопросы",
            _render_fact_section(questions),
            "",
            "## Риски/важные замечания",
            _render_fact_section(risks),
        ]
    )


def compact_fact_blocks(fact_blocks: list[str]) -> str:
    buckets: dict[str, list[str]] = {key: [] for key in SUMMARY_FACT_KEYS}
    seen: dict[str, set[str]] = {key: set() for key in SUMMARY_FACT_KEYS}
    for block in fact_blocks:
        current_key: str | None = None
        for raw_line in block.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            key_match = re.match(
                r"^(topics|decisions|tasks|questions|risks|evidence_terms)\s*:\s*(.*)$",
                line,
                flags=re.IGNORECASE,
            )
            if key_match:
                current_key = key_match.group(1).lower()
                for item in _split_fact_items(key_match.group(2)):
                    _add_compact_fact_item(buckets, seen, current_key, item)
                continue
            if current_key and re.match(r"^[-*•\d.)\s]+", line):
                _add_compact_fact_item(buckets, seen, current_key, line)
    lines: list[str] = []
    for key in SUMMARY_FACT_KEYS:
        values = buckets[key][: SUMMARY_FACT_LIMITS[key]]
        if values:
            rendered = "; ".join(values)
            lines.append(f"{key}: [{rendered}]")
        else:
            lines.append(f"{key}: []")
    return "\n".join(lines)


def _fact_dict_from_compact(compact: str) -> dict[str, list[str]]:
    facts: dict[str, list[str]] = {key: [] for key in SUMMARY_FACT_KEYS}
    for line in compact.splitlines():
        match = re.match(
            r"^(topics|decisions|tasks|questions|risks|evidence_terms)\s*:\s*(.*)$",
            line.strip(),
            flags=re.IGNORECASE,
        )
        if not match:
            continue
        facts[match.group(1).lower()] = _split_fact_items(match.group(2))
    return facts


def _render_fact_section(items: list[str]) -> str:
    if not items:
        return "нет данных"
    return "\n".join(f"- {_ensure_sentence_end(item)}" for item in items[:3])


def _ensure_sentence_end(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return "нет данных"
    if cleaned.endswith((".", "!", "?")):
        return cleaned
    return cleaned.rstrip(",;:") + "."


def _split_fact_items(value: str) -> list[str]:
    cleaned = value.strip()
    if not cleaned or cleaned == "[]":
        return []
    cleaned = cleaned.strip("[]")
    if not cleaned:
        return []
    separator = ";" if ";" in cleaned else ","
    return [part for part in cleaned.split(separator) if part.strip()]


def _add_compact_fact_item(
    buckets: dict[str, list[str]],
    seen: dict[str, set[str]],
    key: str,
    item: str,
) -> None:
    if len(buckets[key]) >= SUMMARY_FACT_LIMITS[key]:
        return
    cleaned = re.sub(r"^[-*•\d.)\s]+", "", item).strip()
    cleaned = cleaned.strip("\"'`[] ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned or cleaned.lower() in {"нет данных", "none", "null"}:
        return
    if len(cleaned) > 160:
        cleaned = cleaned[:157].rsplit(" ", 1)[0].rstrip(",.;:") + "..."
    fingerprint = re.sub(r"[^\wа-яё]+", "", cleaned.lower(), flags=re.IGNORECASE)
    if not fingerprint or fingerprint in seen[key]:
        return
    seen[key].add(fingerprint)
    buckets[key].append(cleaned)


def summary_validation_error(
    text: str | SummaryGenerationResult,
    require_sections: bool = False,
    generation: SummaryGenerationResult | None = None,
    transcript_text: str | None = None,
) -> str | None:
    if isinstance(text, SummaryGenerationResult):
        generation = text
        text = text.text
    cleaned = _strip_thinking_blocks(text).strip()
    if len(cleaned) < 20:
        return "ответ слишком короткий"
    if generation and _finish_reason_indicates_truncation(generation.finish_reason):
        return "ответ оборвался по лимиту токенов"
    if _is_repetitive_summary(cleaned):
        return "ответ похож на зацикленный повтор"
    if require_sections:
        missing = _missing_required_headings(cleaned)
        if missing:
            return "нет обязательных разделов: " + ", ".join(missing)
        if _looks_truncated_output(cleaned):
            return "ответ оборвался"
    if require_sections and transcript_text:
        weak_terms = weak_grounding_terms(cleaned, transcript_text)
        if len(weak_terms) >= 6:
            return "слабая опора на расшифровку: " + ", ".join(weak_terms[:6])
    return None


def _strip_thinking_blocks(text: str) -> str:
    return re.sub(r"(?is)<think>.*?</think>", "", text or "").strip()


def _finish_reason_indicates_truncation(reason: str | None) -> bool:
    if not reason:
        return False
    normalized = str(reason).strip().lower()
    return normalized in SUMMARY_TRUNCATION_REASONS or "length" in normalized


def _missing_required_headings(text: str) -> list[str]:
    lines = [
        re.sub(r"^[#*\-\s]+|[:*\s]+$", "", line.strip().lower())
        for line in text.splitlines()
    ]
    missing: list[str] = []
    for heading in SUMMARY_REQUIRED_HEADINGS:
        if not any(line == heading or line.startswith(f"{heading} ") for line in lines):
            missing.append(heading)
    return missing


def _required_heading_count(text: str) -> int:
    return len(SUMMARY_REQUIRED_HEADINGS) - len(_missing_required_headings(text))


def _looks_truncated_output(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return True
    if cleaned.endswith(("...", "…")):
        return True
    if cleaned[-1] in {",", ";", ":", "-", "—", "/"}:
        return True
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return True
    last = re.sub(r"^[*\-\d.)\s]+", "", lines[-1]).strip()
    if last.lower() == "нет данных":
        return False
    if len(last) >= 24 and not last.endswith((".", "!", "?", ")", "]")):
        return True
    last_word = re.sub(r"[^\wа-яё-]+", "", last.split()[-1].lower()) if last.split() else ""
    return last_word in {
        "и",
        "или",
        "но",
        "что",
        "чтобы",
        "для",
        "по",
        "при",
        "нового",
        "новой",
        "этого",
    }


def _is_repetitive_summary(text: str) -> bool:
    normalized = re.sub(r"[^\wа-яё]+", " ", text.lower(), flags=re.IGNORECASE)
    words = [word for word in normalized.split() if word]
    if len(words) < 60:
        return False
    for size in (3, 4, 5):
        total = len(words) - size + 1
        if total <= 0:
            continue
        counts: dict[tuple[str, ...], int] = {}
        for index in range(total):
            key = tuple(words[index : index + size])
            counts[key] = counts.get(key, 0) + 1
        most_common = max(counts.values(), default=0)
        if most_common >= 12 and most_common / total >= 0.12:
            return True
    return _has_repeated_line_loop(text)


def _has_repeated_line_loop(text: str) -> bool:
    lines = [
        re.sub(r"\s+", " ", line.strip().lower())
        for line in text.splitlines()
        if len(line.strip()) >= 12
    ]
    if len(lines) < 8:
        return False
    counts: dict[str, int] = {}
    for line in lines:
        counts[line] = counts.get(line, 0) + 1
    most_common = max(counts.values(), default=0)
    return most_common >= 5 and most_common / len(lines) >= 0.35


def weak_grounding_terms(summary_text: str, transcript_text: str) -> list[str]:
    summary_counts = _candidate_term_counts(summary_text)
    transcript_lower = transcript_text.lower()
    weak: list[str] = []
    for term, count in summary_counts.items():
        if count < 2:
            continue
        if _grounding_count(term, transcript_lower) <= 1:
            weak.append(term)
    return sorted(weak)


def _grounding_count(term: str, transcript_lower: str) -> int:
    if re.fullmatch(r"[a-z0-9_-]+", term):
        return transcript_lower.count(term)
    if len(term) >= 5:
        return transcript_lower.count(term[:5])
    return transcript_lower.count(term)


def _candidate_term_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for token in re.findall(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9_-]{4,}", text.lower()):
        if token in SUMMARY_STOP_WORDS:
            continue
        if token.startswith("собеседник"):
            continue
        counts[token] = counts.get(token, 0) + 1
    return counts


def _strict_summary_options(options: dict[str, object] | None) -> dict[str, object]:
    strict = dict(options or {})
    strict["temperature"] = min(float(strict.get("temperature") or 0.2), 0.1)
    strict["top_p"] = min(float(strict.get("top_p") or 0.9), 0.75)
    strict["repeat_penalty"] = max(float(strict.get("repeat_penalty") or 1.0), 1.22)
    strict["top_k"] = min(int(strict.get("top_k") or 40), 30)
    return strict


def _retry_summary_prompt(prompt: str, reason: str) -> str:
    return (
        "Предыдущий ответ был отклонён: "
        f"{reason}. Сформируй ответ заново.\n\n"
        "Сожми ответ сильнее и обязательно заверши все обязательные разделы. "
        "Запрещено повторять одну и ту же фразу, продолжать расшифровку или "
        "добавлять неподтверждённые обобщения.\n\n"
        f"{prompt}"
    )


def _can_use_compact_fallback(error: str) -> bool:
    normalized = error.lower()
    return "лимиту токенов" in normalized or "ответ оборвался" in normalized


def _raw_instruction_prompt(prompt: str) -> str:
    return (
        f"{SUMMARY_SYSTEM_PROMPT}\n\n"
        "Задание:\n"
        f"{prompt}\n\n"
        "Ответ:"
    )


def _as_generation_result(
    result: str | SummaryGenerationResult,
    backend: str | None = None,
    model: str | None = None,
    stage: str | None = None,
) -> SummaryGenerationResult:
    if isinstance(result, SummaryGenerationResult):
        if result.backend and result.model and result.stage:
            return result
        return SummaryGenerationResult(
            text=result.text,
            finish_reason=result.finish_reason,
            generated_tokens=result.generated_tokens,
            backend=result.backend or backend,
            model=result.model or model,
            stage=result.stage or stage,
        )
    return SummaryGenerationResult(
        text=str(result),
        backend=backend,
        model=model,
        stage=stage,
    )


def estimate_summary_hardware(
    model_name: str,
    device_mode: str,
    device_index: int | None = None,
    stt_runtime_label: str | None = None,
) -> SummaryHardwareEstimate:
    spec = summary_model_by_name(model_name)
    available_ram = available_memory_mb()
    selected_vram = _selected_cuda_vram_mb(device_mode, device_index)
    built_in_accelerator = build_capabilities().builtin_summary_accelerator
    label = "CPU"
    warning: str | None = None
    if device_mode == "metal":
        label = "Apple Metal"
        selected_vram = None
    elif device_mode == "cuda" and built_in_accelerator != "cuda":
        label = "CPU"
        selected_vram = None
        warning = "Эта сборка встроенного GGUF backend не содержит CUDA; будет использован CPU."
    elif device_mode == "cuda":
        label = f"CUDA {0 if device_index is None else device_index}"
        if selected_vram is None:
            warning = "Выбранная CUDA GPU не найдена; Ollama может перейти на CPU."
        elif selected_vram < spec.recommended_vram_mb:
            warning = (
                f"Для {spec.label} желательно около "
                f"{_format_memory(spec.recommended_vram_mb)} VRAM, доступно "
                f"{_format_memory(selected_vram)}. Возможна медленная работа или OOM."
            )
    elif (
        device_mode == "auto"
        and built_in_accelerator == "metal"
    ):
        label = "Авто · Apple Metal"
        selected_vram = None
    elif device_mode == "auto" and built_in_accelerator == "cuda":
        label = "Авто"
        selected_vram = _best_cuda_vram_mb()
        if selected_vram is not None:
            label = f"Авто · CUDA {_format_memory(selected_vram)}"
            if selected_vram < spec.recommended_vram_mb:
                warning = (
                    f"Авто нашёл GPU с {_format_memory(selected_vram)} VRAM. "
                    f"Для {spec.label} рекомендуется {_format_memory(spec.recommended_vram_mb)}."
                )
        elif available_ram is not None:
            label = "Авто · CPU"
    if device_mode in {"auto", "cpu"} and selected_vram is None and available_ram is not None:
        reserve = 4_096
        if available_ram - reserve < spec.estimated_memory_mb:
            warning = (
                f"Для {spec.label} нужно примерно "
                f"{_format_memory(spec.estimated_memory_mb)} RAM плюс запас системы; "
                f"сейчас доступно {_format_memory(available_ram)}."
            )
    if warning and stt_runtime_label and "cuda" in stt_runtime_label.lower():
        warning += " STT тоже настроен на GPU; лучше запускать summary когда запись idle."
    return SummaryHardwareEstimate(label, warning, available_ram, selected_vram)


class OllamaService:
    def __init__(self, base_url: str = OLLAMA_BASE_URL, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def check_available(self) -> str:
        try:
            with request.urlopen(
                f"{self.base_url}/api/version",
                timeout=self.timeout,
            ) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
        except error.URLError as exc:
            raise RuntimeError(
                "Ollama не отвечает на http://localhost:11434. "
                "Установите Ollama и запустите сервис: https://ollama.com/download"
            ) from exc
        return str(payload.get("version") or "unknown")

    def list_models(self) -> set[str]:
        self.check_available()
        try:
            with request.urlopen(
                f"{self.base_url}/api/tags",
                timeout=self.timeout,
            ) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
        except error.URLError:
            return set()
        models = payload.get("models")
        if not isinstance(models, list):
            return set()
        names: set[str] = set()
        for model in models:
            if isinstance(model, dict) and model.get("name"):
                names.add(str(model["name"]))
        return names

    def has_model(self, model_name: str) -> bool:
        model_name = summary_model_by_name(model_name).ollama_name
        names = self.list_models()
        return model_name in names

    def ensure_model(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None = None,
    ) -> None:
        spec = summary_model_by_name(model_name)
        ollama_name = spec.ollama_name
        if self.has_model(spec.name):
            if progress:
                progress(
                    SummaryProgress(
                        stage="модель готова",
                        completed_units=1,
                        total_units=1,
                        percent=100,
                        label=spec.label,
                        detail="Модель уже есть локально в Ollama",
                    )
                )
            return
        self.pull_model(ollama_name, progress)

    def pull_model(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None = None,
        prefer_cli: bool = False,
    ) -> None:
        if prefer_cli:
            self.pull_model_cli(model_name, progress)
            return
        try:
            self._pull_model_rest(model_name, progress)
        except RuntimeError as exc:
            if shutil.which("ollama"):
                logger.warning("Ollama REST pull failed, trying CLI pull", exc_info=exc)
                self._pull_model_cli(model_name, progress, str(exc))
                return
            raise

    def _pull_model_rest(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None,
    ) -> None:
        self.check_available()
        payload = json.dumps({"name": model_name, "stream": True}).encode("utf-8")
        req = request.Request(
            f"{self.base_url}/api/pull",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=None) as response:
                for line in response:
                    if not line.strip():
                        continue
                    item = json.loads(line.decode("utf-8"))
                    if "error" in item:
                        raise RuntimeError(str(item["error"]))
                    if progress:
                        completed = _int_or_none(item.get("completed"))
                        total = _int_or_none(item.get("total"))
                        percent = None
                        if completed is not None and total:
                            percent = max(0, min(100, round(completed / total * 100)))
                        progress(
                            SummaryProgress(
                                stage="скачивание модели",
                                completed_units=completed or 0,
                                total_units=total,
                                percent=percent,
                                label=model_name,
                                detail=str(item.get("status") or ""),
                            )
                        )
        except error.URLError as exc:
            raise RuntimeError(f"Не удалось скачать модель Ollama: {exc}") from exc

    def pull_model_cli(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None = None,
    ) -> None:
        if not shutil.which("ollama"):
            raise RuntimeError(
                "Команда `ollama` не найдена. Установите Ollama: https://ollama.com/download"
            )
        self._pull_model_cli(model_name, progress, "CLI выбран пользователем")

    def _pull_model_cli(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None,
        fallback_reason: str,
    ) -> None:
        if progress:
            progress(
                SummaryProgress(
                    stage="скачивание модели",
                    completed_units=0,
                    total_units=None,
                    percent=None,
                    label=model_name,
                    detail="REST недоступен, пробую `ollama pull`",
                )
            )
        process = subprocess.Popen(
            ["ollama", "pull", model_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        last_line = ""
        if process.stdout is not None:
            for raw_line in process.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                last_line = line
                if progress:
                    progress(
                        SummaryProgress(
                            stage="скачивание модели",
                            completed_units=0,
                            total_units=None,
                            percent=None,
                            label=model_name,
                            detail=line,
                        )
                    )
        return_code = process.wait()
        if return_code != 0:
            detail = f": {last_line}" if last_line else ""
            raise RuntimeError(
                "Не удалось скачать модель Ollama через REST или `ollama pull`"
                f"{detail}. REST ошибка: {fallback_reason}"
            )

    def generate(
        self,
        model_name: str,
        prompt: str,
        progress: Callable[[SummaryProgress], None] | None = None,
        options: dict[str, object] | None = None,
    ) -> SummaryGenerationResult:
        self.check_available()
        model_name = summary_model_by_name(model_name).ollama_name
        body: dict[str, object] = {
            "model": model_name,
            "prompt": prompt,
            "system": SUMMARY_SYSTEM_PROMPT,
            "stream": True,
        }
        if options:
            body["options"] = options
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = request.Request(
            f"{self.base_url}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        chunks: list[str] = []
        last_update = time.monotonic()
        finish_reason: str | None = None
        generated_tokens: int | None = None
        try:
            with request.urlopen(req, timeout=None) as response:
                for line in response:
                    if not line.strip():
                        continue
                    item = json.loads(line.decode("utf-8"))
                    if "error" in item:
                        raise RuntimeError(str(item["error"]))
                    chunks.append(str(item.get("response") or ""))
                    if progress and time.monotonic() - last_update >= 0.5:
                        progress(
                            SummaryProgress(
                                stage="генерация",
                                completed_units=len("".join(chunks)),
                                total_units=None,
                                percent=None,
                                label=model_name,
                                detail="LLM отвечает потоком",
                            )
                        )
                        last_update = time.monotonic()
                    if item.get("done"):
                        finish_reason = str(
                            item.get("done_reason")
                            or item.get("finish_reason")
                            or "stop"
                        )
                        generated_tokens = _int_or_none(item.get("eval_count"))
                        break
        except error.URLError as exc:
            raise RuntimeError(f"Не удалось получить ответ Ollama: {exc}") from exc
        return SummaryGenerationResult(
            text=_strip_thinking_blocks("".join(chunks)).strip(),
            finish_reason=finish_reason,
            generated_tokens=generated_tokens,
            backend=SUMMARY_BACKEND_OLLAMA,
            model=model_name,
        )


class OpenAICompatibleSummaryService:
    def __init__(
        self,
        profile: SummaryApiProfile,
        timeout: float = 90.0,
    ) -> None:
        self.profile = profile.normalized()
        self.timeout = timeout
        self._cancelled = threading.Event()
        self._response_lock = threading.Lock()
        self._active_response = None

    def summary_model_spec(self, model_name: str | None = None) -> SummaryModelSpec:
        return summary_api_model_spec(self.profile)

    def ensure_model(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None = None,
    ) -> None:
        if not self.profile.api_key:
            provider = summary_api_provider_by_id(self.profile.provider)
            raise RuntimeError(f"Укажите API key для {provider.label} в настройках.")
        if progress:
            progress(
                SummaryProgress(
                    stage="API готов",
                    completed_units=1,
                    total_units=1,
                    percent=100,
                    label=self.profile.display_label,
                    detail="ключ найден",
                )
            )

    def test_connection(self) -> str:
        self.ensure_model(self.profile.storage_model_name)
        result = self._chat_completion(
            "Ответь одним словом: ok",
            max_tokens=16,
            temperature=0.0,
            top_p=1.0,
        )
        text = result.text.strip()
        return text or "ok"

    def generate(
        self,
        model_name: str,
        prompt: str,
        progress: Callable[[SummaryProgress], None] | None = None,
        options: dict[str, object] | None = None,
    ) -> SummaryGenerationResult:
        if self._cancelled.is_set():
            raise RuntimeError("Саммери остановлено.")
        self.ensure_model(model_name)
        if progress:
            progress(
                SummaryProgress(
                    stage="API запрос",
                    completed_units=0,
                    total_units=1,
                    percent=None,
                    label=self.profile.display_label,
                    detail=self.profile.model,
                )
            )
        result = self._chat_completion(
            prompt,
            max_tokens=_summary_max_tokens(options),
            temperature=float((options or {}).get("temperature") or 0.2),
            top_p=float((options or {}).get("top_p") or 0.9),
        )
        if progress:
            progress(
                SummaryProgress(
                    stage="API ответ",
                    completed_units=1,
                    total_units=1,
                    percent=100,
                    label=self.profile.display_label,
                    detail=result.finish_reason or "done",
                )
            )
        return result

    def _chat_completion(
        self,
        prompt: str,
        max_tokens: int,
        temperature: float,
        top_p: float,
    ) -> SummaryGenerationResult:
        body: dict[str, object] = {
            "model": self.profile.model,
            "messages": [
                {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_tokens,
        }
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = request.Request(
            f"{self.profile.base_url.rstrip('/')}/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.profile.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "pretty-listener",
            },
            method="POST",
        )
        try:
            response = request.urlopen(req, timeout=self.timeout)
            with self._response_lock:
                self._active_response = response
            try:
                chunks: list[bytes] = []
                while True:
                    if self._cancelled.is_set():
                        raise RuntimeError("Саммери остановлено.")
                    try:
                        chunk = response.read(64 * 1024)
                    except TypeError:
                        # Small test/custom response adapters sometimes expose
                        # read() without the standard optional size argument.
                        chunk = response.read()
                        if chunk:
                            chunks.append(chunk)
                        break
                    if not chunk:
                        break
                    chunks.append(chunk)
                response_payload = json.loads(b"".join(chunks).decode("utf-8") or "{}")
            finally:
                with self._response_lock:
                    if self._active_response is response:
                        self._active_response = None
                close_response = getattr(response, "close", None)
                if callable(close_response):
                    close_response()
        except error.HTTPError as exc:
            raise RuntimeError(_summary_api_http_error_message(exc)) from exc
        except error.URLError as exc:
            raise RuntimeError(f"API недоступен: {exc}") from exc
        except TimeoutError as exc:
            raise RuntimeError("API недоступен: таймаут запроса.") from exc
        except (OSError, ValueError) as exc:
            if self._cancelled.is_set():
                raise RuntimeError("Саммери остановлено.") from exc
            raise RuntimeError(f"API недоступен: {exc}") from exc
        choices = response_payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise RuntimeError("API вернул ответ без choices.")
        first = choices[0]
        if not isinstance(first, dict):
            raise RuntimeError("API вернул некорректный choice.")
        message = first.get("message")
        content = ""
        if isinstance(message, dict):
            content = str(message.get("content") or "")
        if not content and first.get("text"):
            content = str(first.get("text") or "")
        usage = response_payload.get("usage")
        generated_tokens = None
        if isinstance(usage, dict):
            generated_tokens = _int_or_none(
                usage.get("completion_tokens") or usage.get("output_tokens")
            )
        return SummaryGenerationResult(
            text=_strip_thinking_blocks(content).strip(),
            finish_reason=str(first.get("finish_reason") or "stop"),
            generated_tokens=generated_tokens,
            backend=SUMMARY_BACKEND_API,
            model=self.profile.storage_model_name,
        )

    def close(self) -> None:
        self._cancelled.set()
        with self._response_lock:
            response = self._active_response
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    def reset_cancellation(self) -> None:
        self._cancelled.clear()


class BuiltinGgufSummaryService:
    def __init__(
        self,
        device_mode: str = "auto",
        device_index: int | None = None,
        model_root: str | os.PathLike[str] | None = None,
        local_model_path: str | os.PathLike[str] | None = None,
        download_route: str = "auto",
        download_profile: str = "maximum",
    ) -> None:
        self.device_mode = device_mode
        self.device_index = device_index
        self.model_root = (
            os.fspath(model_root)
            if model_root is not None
            else str(data_dir() / "models" / "llm")
        )
        self.local_model_path = (
            os.fspath(local_model_path).strip()
            if local_model_path is not None and os.fspath(local_model_path).strip()
            else None
        )
        self.download_route = download_route
        self.download_profile = download_profile
        self._ctx = multiprocessing.get_context("spawn")
        self._process: multiprocessing.Process | None = None
        self._command_queue = None
        self._response_queue = None
        self._worker_key: tuple[str, str, int | None] | None = None
        self._model_paths: dict[str, str] = {}
        self._download_service: ModelDownloadService | None = None

    def ensure_model(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None = None,
    ) -> None:
        spec = summary_model_by_name(model_name)
        external_path = self._external_model_path()
        if external_path is not None:
            self._model_paths[spec.name] = str(external_path)
            if progress:
                progress(
                    SummaryProgress(
                        stage="модель готова",
                        completed_units=1,
                        total_units=1,
                        percent=100,
                        label=spec.label,
                        detail=f"Внешний GGUF: {external_path.name}",
                    )
                )
            return
        local_path = self._find_local_model(spec)
        if local_path is not None:
            self._model_paths[spec.name] = str(local_path)
            if progress:
                progress(
                    SummaryProgress(
                        stage="модель готова",
                        completed_units=1,
                        total_units=1,
                        percent=100,
                        label=spec.label,
                        detail=f"GGUF уже скачан: {local_path.name}",
                    )
                )
            return
        downloaded = self._download_model(spec, progress)
        self._model_paths[spec.name] = str(downloaded)

    def generate(
        self,
        model_name: str,
        prompt: str,
        progress: Callable[[SummaryProgress], None] | None = None,
        options: dict[str, object] | None = None,
    ) -> SummaryGenerationResult:
        spec = summary_model_by_name(model_name)
        self.ensure_model(spec.name, progress)
        model_path = self._model_paths[spec.name]
        self._ensure_worker(spec, model_path)
        request_id = uuid.uuid4().hex
        max_tokens = int((options or {}).get("max_tokens") or 1200)
        temperature = float((options or {}).get("temperature") or 0.2)
        top_p = float((options or {}).get("top_p") or 0.9)
        repeat_penalty = float((options or {}).get("repeat_penalty") or 1.15)
        top_k = int((options or {}).get("top_k") or 40)
        stop = (options or {}).get("stop") or ["<|im_end|>", "<|endoftext|>"]
        self._command_queue.put(
            {
                "type": "generate",
                "id": request_id,
                "prompt": prompt,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "top_p": top_p,
                "repeat_penalty": repeat_penalty,
                "top_k": top_k,
                "stop": stop,
            }
        )
        chunks: list[str] = []
        last_emit = 0.0
        while True:
            process = self._process
            if process is not None and not process.is_alive():
                raise RuntimeError("LLM worker завершился до окончания генерации.")
            try:
                event = self._response_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            kind = event.get("type")
            event_id = event.get("id")
            if kind == "progress" and progress:
                progress(
                    SummaryProgress(
                        stage=str(event.get("stage") or "генерация"),
                        completed_units=int(event.get("completed") or 0),
                        total_units=event.get("total"),
                        percent=event.get("percent"),
                        label=spec.label,
                        detail=event.get("detail"),
                    )
                )
                continue
            if event_id not in {None, request_id}:
                continue
            if kind == "error":
                raise RuntimeError(str(event.get("message") or "LLM worker error"))
            if kind == "chunk":
                text = str(event.get("text") or "")
                chunks.append(text)
                if progress and time.monotonic() - last_emit >= 0.5:
                    progress(
                        SummaryProgress(
                            stage="генерация",
                            completed_units=len("".join(chunks)),
                            total_units=None,
                            percent=None,
                            label=spec.label,
                            detail="Встроенная LLM отвечает потоком",
                        )
                    )
                    last_emit = time.monotonic()
                continue
            if kind == "done":
                return SummaryGenerationResult(
                    text=_strip_thinking_blocks("".join(chunks)).strip(),
                    finish_reason=event.get("finish_reason"),
                    generated_tokens=_int_or_none(event.get("generated_tokens")),
                    backend=SUMMARY_BACKEND_BUILTIN_GGUF,
                    model=spec.name,
                )

    def close(self) -> None:
        self.cancel_download()
        process = self._process
        if process is None:
            return
        try:
            if process.is_alive() and self._command_queue is not None:
                self._command_queue.put({"type": "stop"})
                process.join(timeout=3)
        except Exception:
            logger.exception("failed to stop summary worker gracefully")
        if process.is_alive():
            process.terminate()
            process.join(timeout=3)
        self._process = None
        self._command_queue = None
        self._response_queue = None
        self._worker_key = None

    def cancel_download(self) -> None:
        service = self._download_service
        if service is not None:
            service.cancel()

    def _ensure_worker(self, spec: SummaryModelSpec, model_path: str) -> None:
        runtime = _summary_runtime_for_device(self.device_mode, self.device_index)
        key = (model_path, runtime["device_mode"], runtime["device_index"])
        if self._process is not None and self._process.is_alive() and key == self._worker_key:
            return
        self.close()
        self._command_queue = self._ctx.Queue()
        self._response_queue = self._ctx.Queue()
        config = {
            "model_path": model_path,
            "n_ctx": _context_tokens_for_spec(spec),
            "device_mode": runtime["device_mode"],
            "device_index": runtime["device_index"],
            "n_gpu_layers": runtime["n_gpu_layers"],
        }
        self._process = self._ctx.Process(
            target=_llama_worker_main,
            args=(self._command_queue, self._response_queue, config),
            daemon=True,
        )
        self._process.start()
        self._worker_key = key

    def _find_local_model(self, spec: SummaryModelSpec) -> Path | None:
        directory = Path(self.model_root) / spec.slug
        candidates = []
        if directory.exists():
            candidates = [
                path
                for path in directory.glob("*.gguf")
                if path.is_file() and not path.name.endswith(".part")
            ]
        local = _choose_preferred_gguf(candidates)
        if local is not None:
            return local
        return _find_model_in_huggingface_cache(spec)

    def _external_model_path(self) -> Path | None:
        if not self.local_model_path:
            return None
        path = Path(self.local_model_path).expanduser()
        if path.suffix.lower() != ".gguf":
            raise RuntimeError("Выбранный локальный файл AI-модели должен иметь расширение .gguf.")
        if not path.is_file():
            raise RuntimeError(f"Локальный GGUF-файл не найден: {path}")
        return path

    def _download_model(
        self,
        spec: SummaryModelSpec,
        progress: Callable[[SummaryProgress], None] | None,
    ) -> Path:
        normalize_proxy_environment()
        target_dir = Path(self.model_root) / spec.slug
        target_dir.mkdir(parents=True, exist_ok=True)
        token = huggingface_token()
        if spec.manual_download_filename and spec.gguf_repos:
            repo_id = spec.gguf_repos[0]
            filename = spec.manual_download_filename
        else:
            repo_id = spec.gguf_repos[0]
            filename = None

        request_value = ModelDownloadRequest(
            job_id=f"summary-{spec.slug}",
            model_kind=f"summary:{spec.name}",
            repo_id=repo_id,
            destination=str(target_dir),
            filenames=(filename,) if filename else (),
            repo_candidates=spec.gguf_repos,
            filename_regexes=spec.gguf_file_patterns if filename is None else (),
            probe_filename=filename or ".gitattributes",
            route_policy=(
                "direct"
                if huggingface_download_mode() == "direct"
                else self.download_route
            ),
            profile=self.download_profile,
            token=token,
        )

        def report(event: ModelDownloadProgress) -> None:
            if progress is None:
                return
            details = [event.detail] if event.detail else []
            if event.speed_bps:
                details.append(f"{_format_bytes(int(event.speed_bps))}/s")
            if event.eta_seconds is not None:
                details.append(f"осталось ~{_format_duration(event.eta_seconds)}")
            if event.resumed_bytes:
                details.append(f"продолжено с {_format_bytes(event.resumed_bytes)}")
            progress(
                SummaryProgress(
                    stage=(
                        "модель готова"
                        if event.stage in {"downloaded", "cached"}
                        else "скачивание модели"
                    ),
                    completed_units=event.downloaded_bytes or 0,
                    total_units=event.total_bytes,
                    percent=event.percent,
                    label=spec.label,
                    detail=" · ".join(details),
                )
            )

        service = ModelDownloadService()
        self._download_service = service
        result: ModelDownloadResult | None = None
        try:
            service.start(request_value)
            while service.busy:
                for event in service.poll_events():
                    if isinstance(event, ModelDownloadProgress):
                        report(event)
                    elif isinstance(event, ModelDownloadResult):
                        result = event
                    elif isinstance(event, DownloadCancelled):
                        raise event
                    elif isinstance(event, Exception):
                        raise event
                if result is None and service.busy:
                    time.sleep(0.1)
            if result is None:
                for event in service.poll_events():
                    if isinstance(event, ModelDownloadProgress):
                        report(event)
                    elif isinstance(event, ModelDownloadResult):
                        result = event
                    elif isinstance(event, Exception):
                        raise event
            if result is None:
                raise RuntimeError("Download worker завершился без результата")
            return Path(result.path)
        except DownloadCancelled:
            raise RuntimeError("Загрузка AI-модели остановлена; прогресс сохранён.")
        except Exception as exc:
            raise RuntimeError(
                "Не удалось скачать GGUF через Xet или возобновляемый HTTP. "
                "Прогресс сохранён; можно повторить позже или выбрать внешний .gguf."
            ) from exc
        finally:
            service.close()
            if self._download_service is service:
                self._download_service = None

    def _resolve_repo_file(
        self,
        spec: SummaryModelSpec,
        huggingface_hub,
        token: str | None,
    ) -> tuple[str, str]:
        api = huggingface_hub.HfApi(token=token)
        errors: list[str] = []
        for repo_id in spec.gguf_repos:
            try:
                files = api.list_repo_files(repo_id)
            except Exception as exc:
                errors.append(f"{repo_id}: {exc}")
                continue
            matches = [
                filename
                for filename in files
                if _filename_matches_gguf_patterns(filename, spec.gguf_file_patterns)
            ]
            preferred = _choose_preferred_gguf([Path(filename) for filename in matches])
            if preferred is not None:
                return repo_id, str(preferred)
        details = "; ".join(errors) if errors else "нет Q4_K_M GGUF файлов"
        raise RuntimeError(f"Не удалось найти GGUF для {spec.label}: {details}")

    @staticmethod
    def _dry_run_total_bytes(
        huggingface_hub,
        repo_id: str,
        allow_patterns: list[str],
        disabled_tqdm,
        token: str | None,
    ) -> int | None:
        try:
            dry_run = huggingface_hub.snapshot_download(
                repo_id,
                allow_patterns=allow_patterns,
                dry_run=True,
                tqdm_class=disabled_tqdm,
                token=token,
            )
        except Exception:
            return None
        total = sum(
            max(0, int(getattr(item, "file_size", 0) or 0))
            for item in dry_run
            if bool(getattr(item, "will_download", False))
        )
        return total if total > 0 else 0


class DialogSummaryService:
    def __init__(self, backend: object | None = None) -> None:
        self.backend = backend or BuiltinGgufSummaryService()

    def ensure_model(
        self,
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None = None,
    ) -> None:
        self.backend.ensure_model(model_name, progress)  # type: ignore[attr-defined]

    def prepare_summary(
        self,
        utterances: list[Utterance],
        model_name: str,
        progress: Callable[[SummaryProgress], None] | None = None,
        options: dict[str, object] | None = None,
    ) -> str:
        reset_cancellation = getattr(self.backend, "reset_cancellation", None)
        if callable(reset_cancellation):
            reset_cancellation()
        spec = self._model_spec(model_name)
        lines = transcript_lines_for_summary(utterances)
        if not lines:
            raise ValueError("В диалоге нет текста для саммери.")
        if progress:
            progress(
                SummaryProgress(
                    stage="подготовка",
                    completed_units=0,
                    total_units=len(lines),
                    percent=3,
                    label=spec.label,
                    detail=f"{len(lines)} фраз",
                )
        )
        try:
            self.ensure_model(model_name, self._scaled_progress(progress, 3, 10))
            max_tokens = _summary_max_tokens(options)
            chunk_budget = summary_chunk_char_budget(spec, max_tokens=max_tokens)
            chunks = chunk_transcript_lines(lines, chunk_budget)
            transcript_text = "\n".join(lines)
            fact_blocks: list[str] = []
            total = len(chunks)
            for index, chunk in enumerate(chunks, start=1):
                if progress:
                    percent = 10 + math.floor((index - 1) / max(1, total) * 55)
                    progress(
                        SummaryProgress(
                            stage=f"извлечение фактов {index}/{total}",
                            completed_units=index - 1,
                            total_units=total,
                            percent=percent,
                            label=spec.label,
                            detail=f"{len(chunk)} строк",
                        )
                    )
                fact_blocks.append(
                    self.extract_chunk_facts(
                        model_name,
                        "\n".join(chunk),
                        index,
                        total,
                        progress,
                        options,
                    )
                )
                if progress:
                    progress(
                        SummaryProgress(
                            stage=f"извлечение фактов {index}/{total}",
                            completed_units=index,
                            total_units=total,
                            percent=10 + math.floor(index / max(1, total) * 55),
                            label=spec.label,
                            detail=f"готово {index}/{total}",
                        )
                    )
            reduced_facts = self.reduce_facts(
                model_name,
                spec,
                fact_blocks,
                chunk_budget,
                progress,
                options,
            )
            if progress:
                progress(
                    SummaryProgress(
                        stage="оформление",
                        completed_units=1,
                        total_units=1,
                        percent=88,
                        label=spec.label,
                    )
                )
            summary = self.polish_summary(
                model_name,
                reduced_facts,
                transcript_text,
                progress,
                options,
            )
            if progress:
                progress(
                    SummaryProgress(
                        stage="проверка качества",
                        completed_units=1,
                        total_units=1,
                        percent=96,
                        label=spec.label,
                    )
                )
            error = summary_validation_error(
                summary,
                require_sections=True,
                transcript_text=transcript_text,
            )
            if error is not None:
                raise RuntimeError(f"LLM вернула некорректное саммери ({error}).")
            return summary
        finally:
            close = getattr(self.backend, "close", None)
            if callable(close):
                close()

    def _model_spec(self, model_name: str) -> SummaryModelSpec:
        provider = getattr(self.backend, "summary_model_spec", None)
        if callable(provider):
            return provider(model_name)
        return summary_model_by_name(model_name)

    def extract_chunk_facts(
        self,
        model_name: str,
        transcript: str,
        chunk_index: int,
        total_chunks: int,
        progress: Callable[[SummaryProgress], None] | None,
        options: dict[str, object] | None,
    ) -> str:
        return self._generate_checked(
            model_name,
            build_chunk_prompt(transcript, chunk_index, total_chunks),
            progress,
            options=options,
            require_sections=False,
            transcript_text=None,
            stage="extract",
            progress_stage=f"извлечение фактов {chunk_index}/{total_chunks}",
            progress_percent=10 + math.floor((chunk_index - 0.5) / max(1, total_chunks) * 55),
        )

    def reduce_facts(
        self,
        model_name: str,
        spec: SummaryModelSpec,
        fact_blocks: list[str],
        chunk_budget: int,
        progress: Callable[[SummaryProgress], None] | None,
        options: dict[str, object] | None,
    ) -> str:
        reduced_blocks = self._compress_partials_if_needed(
            model_name,
            spec,
            fact_blocks,
            chunk_budget,
            progress,
            options,
        )
        if progress:
            progress(
                SummaryProgress(
                    stage="объединение",
                    completed_units=len(fact_blocks),
                    total_units=max(1, len(fact_blocks)),
                    percent=76,
                    label=spec.label,
                )
            )
        return self._generate_checked(
            model_name,
            build_reduce_prompt(reduced_blocks),
            progress,
            options=options,
            require_sections=False,
            transcript_text=None,
            stage="reduce",
            progress_stage="объединение",
            progress_percent=78,
            fallback_text=compact_fact_blocks(reduced_blocks),
        )

    def polish_summary(
        self,
        model_name: str,
        reduced_facts: str,
        transcript_text: str,
        progress: Callable[[SummaryProgress], None] | None,
        options: dict[str, object] | None,
    ) -> str:
        return self._generate_checked(
            model_name,
            build_polish_prompt(reduced_facts),
            progress,
            options=options,
            require_sections=True,
            transcript_text=transcript_text,
            stage="polish",
            progress_stage="оформление",
            progress_percent=88,
            fallback_text=render_summary_from_facts(reduced_facts),
        )

    def _compress_partials_if_needed(
        self,
        model_name: str,
        spec: SummaryModelSpec,
        partials: list[str],
        chunk_budget: int,
        progress: Callable[[SummaryProgress], None] | None,
        options: dict[str, object] | None,
    ) -> list[str]:
        current = partials
        round_index = 1
        while (
            len("\n\n---\n\n".join(current)) > chunk_budget
            and len(current) > 1
        ):
            groups = chunk_transcript_lines(current, chunk_budget)
            next_partials: list[str] = []
            total = len(groups)
            for index, group in enumerate(groups, start=1):
                if progress:
                    progress(
                        SummaryProgress(
                            stage=f"сжатие {round_index}: {index}/{total}",
                            completed_units=index - 1,
                            total_units=total,
                            percent=66 + math.floor((index - 1) / max(1, total) * 8),
                            label=spec.label,
                        )
                    )
                next_partials.append(
                    self._generate_checked(
                        model_name,
                        build_reduce_prompt(group),
                        progress,
                        options=options,
                        require_sections=False,
                        transcript_text=None,
                        stage=f"compress-{round_index}",
                        progress_stage=f"сжатие {round_index}: {index}/{total}",
                        progress_percent=66 + math.floor(index / max(1, total) * 8),
                        fallback_text=compact_fact_blocks(group),
                    )
                )
            current = next_partials
            round_index += 1
        return current

    def _generate_checked(
        self,
        model_name: str,
        prompt: str,
        progress: Callable[[SummaryProgress], None] | None,
        options: dict[str, object] | None,
        require_sections: bool,
        transcript_text: str | None,
        stage: str,
        progress_stage: str,
        progress_percent: int,
        fallback_text: str | None = None,
    ) -> str:
        raw_result = self.backend.generate(  # type: ignore[attr-defined]
            model_name,
            prompt,
            self._fixed_stage_progress(progress, model_name, progress_stage, progress_percent),
            options=options,
        )
        result = _as_generation_result(raw_result, model=model_name, stage=stage)
        error = summary_validation_error(
            result,
            require_sections=require_sections,
            transcript_text=transcript_text,
        )
        self._log_validation_metrics(result, error, require_sections, transcript_text)
        if error is None:
            return _strip_thinking_blocks(result.text).strip()
        logger.warning("summary validation failed, retrying once: %s", error)
        if progress:
            progress(
                SummaryProgress(
                    stage="повторная генерация",
                    completed_units=0,
                    total_units=1,
                    percent=progress_percent,
                    label=summary_model_by_name(model_name).label,
                    detail=error,
                )
            )
        raw_retry = self.backend.generate(  # type: ignore[attr-defined]
            model_name,
            _retry_summary_prompt(prompt, error),
            self._fixed_stage_progress(progress, model_name, "повторная генерация", progress_percent),
            options=_strict_summary_options(options),
        )
        retry = _as_generation_result(raw_retry, model=model_name, stage=f"{stage}-retry")
        retry_error = summary_validation_error(
            retry,
            require_sections=require_sections,
            transcript_text=transcript_text,
        )
        self._log_validation_metrics(retry, retry_error, require_sections, transcript_text)
        if retry_error is None:
            return _strip_thinking_blocks(retry.text).strip()
        if fallback_text and _can_use_compact_fallback(retry_error):
            logger.warning(
                "summary validation failed after retry; using compact local fallback: %s",
                retry_error,
            )
            return fallback_text
        logger.warning("summary validation failed after retry: %s", retry_error)
        raise RuntimeError(
            "LLM вернула некорректное саммери "
            f"({retry_error}). Попробуйте другую AI-модель или более короткий диалог."
        )

    def _log_validation_metrics(
        self,
        result: SummaryGenerationResult,
        error: str | None,
        require_sections: bool,
        transcript_text: str | None,
    ) -> None:
        weak_terms = weak_grounding_terms(result.text, transcript_text) if transcript_text else []
        logger.info(
            "summary validation stage=%s backend=%s model=%s finish_reason=%s "
            "generated_tokens=%s sections=%s/%s weak_terms=%s error=%s",
            result.stage,
            result.backend,
            result.model,
            result.finish_reason,
            result.generated_tokens,
            _required_heading_count(result.text) if require_sections else "-",
            len(SUMMARY_REQUIRED_HEADINGS) if require_sections else "-",
            weak_terms[:8],
            error,
        )

    def _scaled_progress(
        self,
        progress: Callable[[SummaryProgress], None] | None,
        start_percent: int,
        end_percent: int,
    ) -> Callable[[SummaryProgress], None] | None:
        if progress is None:
            return None

        def emit(inner: SummaryProgress) -> None:
            if inner.percent is None:
                percent = start_percent
            else:
                percent = start_percent + math.floor(
                    inner.progress_percent / 100 * max(0, end_percent - start_percent)
                )
            progress(
                SummaryProgress(
                    stage=inner.stage,
                    completed_units=inner.completed_units,
                    total_units=inner.total_units,
                    percent=max(start_percent, min(end_percent, percent)),
                    label=inner.label,
                    detail=inner.detail,
                )
            )

        return emit

    def _fixed_stage_progress(
        self,
        progress: Callable[[SummaryProgress], None] | None,
        model_name: str,
        stage: str,
        percent: int,
    ) -> Callable[[SummaryProgress], None] | None:
        if progress is None:
            return None
        spec = summary_model_by_name(model_name)
        fixed_percent = max(0, min(99, percent))

        def emit(inner: SummaryProgress) -> None:
            detail = inner.detail or inner.stage
            progress(
                SummaryProgress(
                    stage=stage,
                    completed_units=inner.completed_units,
                    total_units=inner.total_units,
                    percent=fixed_percent,
                    label=spec.label,
                    detail=detail,
                )
            )

        return emit


def ollama_options_for_device(device_mode: str) -> dict[str, object]:
    if device_mode == "cpu":
        return {"num_gpu": 0}
    return {}


def _summary_runtime_for_device(
    device_mode: str,
    device_index: int | None,
) -> dict[str, object]:
    if device_mode == "cpu":
        return {"device_mode": "cpu", "device_index": None, "n_gpu_layers": 0}
    if device_mode == "metal":
        return {"device_mode": "metal", "device_index": None, "n_gpu_layers": -1}
    accelerator = build_capabilities().builtin_summary_accelerator
    if device_mode == "cuda" and accelerator == "cuda":
        index = 0 if device_index is None else device_index
        return {"device_mode": "cuda", "device_index": index, "n_gpu_layers": -1}
    if device_mode == "cuda":
        return {"device_mode": "cpu", "device_index": None, "n_gpu_layers": 0}
    if accelerator == "metal":
        return {"device_mode": "metal", "device_index": None, "n_gpu_layers": -1}
    if accelerator != "cuda":
        return {"device_mode": "cpu", "device_index": None, "n_gpu_layers": 0}
    best_index = _best_cuda_device_index()
    if best_index is None:
        return {"device_mode": "cpu", "device_index": None, "n_gpu_layers": 0}
    return {"device_mode": "cuda", "device_index": best_index, "n_gpu_layers": -1}


def _context_tokens_for_spec(spec: SummaryModelSpec) -> int:
    return max(4096, min(32768, spec.input_budget_chars // 3))


def _filename_matches_gguf_patterns(
    filename: str,
    patterns: tuple[str, ...],
) -> bool:
    path = filename.replace("\\", "/")
    if "/" in path and Path(path).name.startswith("."):
        return False
    if not path.lower().endswith(".gguf"):
        return False
    if "mmproj" in path.lower():
        return False
    return any(re.match(pattern, path) for pattern in patterns)


def _choose_preferred_gguf(paths: Iterable[Path]) -> Path | None:
    candidates = list(paths)
    if not candidates:
        return None

    def score(path: Path) -> tuple[int, int, str]:
        name = path.name.lower()
        split_penalty = 1 if re.search(r"-\d{5}-of-\d{5}", name) else 0
        q4_score = 0 if "q4_k_m" in name or "q4-k-m" in name else 1
        return (split_penalty, q4_score, name)

    return sorted(candidates, key=score)[0]


def _find_model_in_huggingface_cache(spec: SummaryModelSpec) -> Path | None:
    try:
        from huggingface_hub import scan_cache_dir

        cache_info = scan_cache_dir()
    except Exception:
        return None
    repo_ids = set(spec.gguf_repos)
    candidates: list[Path] = []
    for repo in cache_info.repos:
        if getattr(repo, "repo_id", None) not in repo_ids:
            continue
        for revision in getattr(repo, "revisions", ()):
            for cached_file in getattr(revision, "files", ()):
                path = Path(cached_file.file_path)
                if not path.is_file() or path.suffix.lower() != ".gguf":
                    continue
                if spec.manual_download_filename and path.name == spec.manual_download_filename:
                    candidates.append(path)
                    continue
                if _filename_matches_gguf_patterns(path.name, spec.gguf_file_patterns):
                    candidates.append(path)
    return _choose_preferred_gguf(candidates)


def _summary_download_tqdm_class(
    spec: SummaryModelSpec,
    progress: Callable[[SummaryProgress], None] | None,
    planned_total_bytes: int | None,
):
    from tqdm.auto import tqdm as base_tqdm

    state = {"downloaded": 0, "last_emit": 0.0, "last_percent": -1}
    lock = threading.Lock()

    class SummaryDownloadTqdm(base_tqdm):
        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            self._pretty_listener_unit = kwargs.get("unit")
            kwargs["disable"] = True
            super().__init__(*args, **kwargs)

        def update(self, n: int | float | None = 1) -> None:
            increment = int(n or 0)
            result = super().update(n)
            if progress is None or self._pretty_listener_unit != "B" or increment == 0:
                return result
            with lock:
                state["downloaded"] = max(0, state["downloaded"] + increment)
                downloaded = int(state["downloaded"])
                total = planned_total_bytes
                percent = (
                    round(downloaded / total * 100)
                    if total and total > 0
                    else None
                )
                now = time.monotonic()
                should_emit = (
                    percent != state["last_percent"]
                    or now - state["last_emit"] >= 0.5
                    or (total is not None and downloaded >= total)
                )
                if not should_emit:
                    return result
                state["last_emit"] = now
                state["last_percent"] = -1 if percent is None else percent
            progress(
                SummaryProgress(
                    stage="скачивание модели",
                    completed_units=downloaded,
                    total_units=total,
                    percent=percent,
                    label=spec.label,
                    detail=f"{_format_bytes(downloaded)} / {_format_bytes(total) if total else '?'}",
                )
            )
            return result

    return SummaryDownloadTqdm


def _llama_worker_main(command_queue, response_queue, config: dict[str, object]) -> None:  # type: ignore[no-untyped-def]
    try:
        device_index = config.get("device_index")
        if config.get("device_mode") == "cuda" and device_index is not None:
            os.environ["CUDA_VISIBLE_DEVICES"] = str(device_index)
        from llama_cpp import Llama

        model_path = str(config["model_path"])
        n_ctx = int(config.get("n_ctx") or 8192)
        n_gpu_layers = int(config.get("n_gpu_layers") or 0)
        response_queue.put(
            {
                "type": "progress",
                "stage": "загрузка модели",
                "detail": Path(model_path).name,
            }
        )
        try:
            llm = Llama(
                model_path=model_path,
                n_ctx=n_ctx,
                n_gpu_layers=n_gpu_layers,
                verbose=False,
            )
        except Exception as exc:
            if n_gpu_layers == 0:
                raise
            response_queue.put(
                {
                    "type": "progress",
                    "stage": "fallback CPU",
                    "detail": f"CUDA не загрузилась: {exc}",
                }
            )
            llm = Llama(
                model_path=model_path,
                n_ctx=n_ctx,
                n_gpu_layers=0,
                verbose=False,
            )
        response_queue.put(
            {
                "type": "progress",
                "stage": "модель готова",
                "percent": 100,
                "detail": "Встроенная LLM загружена",
            }
        )
        while True:
            command = command_queue.get()
            if command.get("type") == "stop":
                return
            if command.get("type") != "generate":
                continue
            request_id = command.get("id")
            try:
                prompt = str(command.get("prompt") or "")
                max_tokens = int(command.get("max_tokens") or 1200)
                temperature = float(command.get("temperature") or 0.2)
                top_p = float(command.get("top_p") or 0.9)
                repeat_penalty = float(command.get("repeat_penalty") or 1.15)
                top_k = int(command.get("top_k") or 40)
                stop_value = command.get("stop") or ["<|im_end|>", "<|endoftext|>"]
                stop = [str(item) for item in stop_value] if isinstance(stop_value, list) else [str(stop_value)]
                generation_kwargs = {
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "top_p": top_p,
                    "repeat_penalty": repeat_penalty,
                    "top_k": top_k,
                    "stop": stop,
                    "stream": True,
                }
                try:
                    stream = llm.create_chat_completion(
                        messages=[
                            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
                            {"role": "user", "content": prompt},
                        ],
                        **generation_kwargs,
                    )
                except Exception:
                    stream = llm(_raw_instruction_prompt(prompt), **generation_kwargs)
                finish_reason = None
                generated_tokens = None
                for item in stream:
                    choices = item.get("choices") if isinstance(item, dict) else None
                    usage = item.get("usage") if isinstance(item, dict) else None
                    if isinstance(usage, dict):
                        generated_tokens = _int_or_none(
                            usage.get("completion_tokens") or usage.get("eval_count")
                        )
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        finish_reason = str(choice.get("finish_reason"))
                    delta = choice.get("delta")
                    if isinstance(delta, dict):
                        text = delta.get("content") or ""
                    else:
                        message = choice.get("message")
                        if isinstance(message, dict):
                            text = message.get("content") or ""
                        else:
                            text = choice.get("text") or ""
                    if text:
                        response_queue.put(
                            {"type": "chunk", "id": request_id, "text": text}
                        )
                response_queue.put(
                    {
                        "type": "done",
                        "id": request_id,
                        "finish_reason": finish_reason,
                        "generated_tokens": generated_tokens,
                    }
                )
            except Exception as exc:
                response_queue.put(
                    {"type": "error", "id": request_id, "message": str(exc)}
                )
    except Exception as exc:
        response_queue.put({"type": "error", "id": None, "message": str(exc)})


def _selected_cuda_vram_mb(device_mode: str, device_index: int | None) -> int | None:
    if device_mode != "cuda":
        return None
    target = 0 if device_index is None else device_index
    for choice in list_whisper_devices():
        if choice.device_mode == "cuda" and choice.device_index == target:
            vram = _parse_vram_from_label(choice.label)
            if vram is not None:
                return vram
    return None


def _best_cuda_vram_mb() -> int | None:
    values = [
        value
        for choice in list_whisper_devices()
        if choice.device_mode == "cuda"
        for value in [_parse_vram_from_label(choice.label)]
        if value is not None
    ]
    return max(values) if values else None


def _best_cuda_device_index() -> int | None:
    best: tuple[int, int] | None = None
    for choice in list_whisper_devices():
        if choice.device_mode != "cuda" or choice.device_index is None:
            continue
        vram = _parse_vram_from_label(choice.label) or 0
        if best is None or vram > best[1]:
            best = (choice.device_index, vram)
    return None if best is None else best[0]


def _parse_vram_from_label(label: str) -> int | None:
    marker = "GB"
    if marker not in label:
        return None
    before = label.split(marker, 1)[0].split()[-1]
    try:
        return int(float(before.replace(",", ".")) * 1024)
    except ValueError:
        return None


def _format_memory(value_mb: int) -> str:
    if value_mb >= 1024:
        return f"{value_mb / 1024:.1f} GB"
    return f"{value_mb} MB"


def _format_bytes(value: int | None) -> str:
    if value is None:
        return "?"
    if value >= 1024 * 1024 * 1024:
        return f"{value / (1024 * 1024 * 1024):.2f} GB"
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.1f} MB"
    if value >= 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value} B"


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _int_or_none(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _summary_api_http_error_message(exc: error.HTTPError) -> str:
    detail = ""
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        payload = json.loads(raw or "{}")
        if isinstance(payload, dict):
            item = payload.get("error")
            if isinstance(item, dict):
                detail = str(item.get("message") or item.get("type") or "")
            elif item:
                detail = str(item)
        if not detail:
            detail = raw.strip()
    except Exception:
        detail = ""
    suffix = f": {detail}" if detail else ""
    if exc.code in {401, 403}:
        return f"ключ API неверный или нет доступа к модели{suffix}"
    if exc.code == 429:
        return f"лимит API, баланс или частота запросов исчерпаны{suffix}"
    if 500 <= exc.code <= 599:
        return f"API временно недоступен ({exc.code}){suffix}"
    return f"API вернул ошибку HTTP {exc.code}{suffix}"
