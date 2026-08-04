from __future__ import annotations

import io
import json
import unittest
import tempfile
import sys
import types
from pathlib import Path
from unittest import mock
from urllib import error

from pretty_listener import summary as summary_module
from pretty_listener.model_download import ModelDownloadProgress, ModelDownloadResult
from pretty_listener.models import Utterance
from pretty_listener.runtime import BuildCapabilities
from pretty_listener.summary import (
    BuiltinGgufSummaryService,
    DEFAULT_SUMMARY_MODEL,
    DialogSummaryService,
    OpenAICompatibleSummaryService,
    SUMMARY_BACKEND_API,
    OllamaService,
    SUMMARY_BACKEND_BUILTIN_GGUF,
    SummaryApiProfile,
    SummaryGenerationResult,
    SummaryProgress,
    build_reduce_prompt,
    build_polish_prompt,
    compact_fact_blocks,
    chunk_transcript_lines,
    estimate_summary_hardware,
    recommend_summary_model,
    resolve_summary_backend,
    render_summary_from_facts,
    summary_chunk_char_budget,
    summary_validation_error,
    summary_model_manual_download_url,
    summary_model_ollama_tag,
    summary_model_by_name,
    summary_model_specs,
    transcript_lines_for_summary,
    weak_grounding_terms,
)

STRUCTURED_SUMMARY = (
    "## Кратко\n"
    "Диалог о рабочих задачах.\n\n"
    "## Основные темы\n"
    "Обсуждали обработку данных.\n\n"
    "## Решения\n"
    "Решили проверить текущий подход.\n\n"
    "## Задачи\n"
    "Подготовить следующие шаги.\n\n"
    "## Открытые вопросы\n"
    "нет данных\n\n"
    "## Риски/важные замечания\n"
    "нет данных"
)


class FakeOllama:
    def __init__(self, has_model: bool = True) -> None:
        self._has_model = has_model
        self.pulled: list[str] = []
        self.prompts: list[str] = []

    def has_model(self, model_name: str) -> bool:
        return self._has_model or model_name in self.pulled

    def ensure_model(self, model_name: str, progress=None) -> None:  # type: ignore[no-untyped-def]
        if not self.has_model(model_name):
            self.pull_model(model_name, progress)

    def pull_model(self, model_name: str, progress=None) -> None:  # type: ignore[no-untyped-def]
        self.pulled.append(model_name)

    def generate(self, model_name: str, prompt: str, progress=None, options=None) -> str:  # type: ignore[no-untyped-def]
        self.prompts.append(prompt)
        if "Формат ответа строго" in prompt:
            return STRUCTURED_SUMMARY
        return "Промежуточное саммери: обсуждали задачи, решения и риски."


class SequenceSummaryBackend(FakeOllama):
    def __init__(self, responses: list[str | SummaryGenerationResult]) -> None:
        super().__init__()
        self.responses = responses

    def generate(self, model_name: str, prompt: str, progress=None, options=None) -> str | SummaryGenerationResult:  # type: ignore[no-untyped-def]
        self.prompts.append(prompt)
        if self.responses:
            return self.responses.pop(0)
        return STRUCTURED_SUMMARY


class NoisyProgressBackend(FakeOllama):
    def ensure_model(self, model_name: str, progress=None) -> None:  # type: ignore[no-untyped-def]
        if progress:
            progress(
                SummaryProgress(
                    stage="модель готова",
                    completed_units=1,
                    total_units=1,
                    percent=100,
                    label=model_name,
                )
            )

    def generate(self, model_name: str, prompt: str, progress=None, options=None):  # type: ignore[no-untyped-def]
        self.prompts.append(prompt)
        if progress:
            progress(
                SummaryProgress(
                    stage="генерация",
                    completed_units=12,
                    total_units=None,
                    percent=None,
                    label=model_name,
                    detail="streaming",
                )
            )
        if "Формат ответа строго" in prompt:
            return SummaryGenerationResult(
                text=STRUCTURED_SUMMARY,
                finish_reason="stop",
            )
        return SummaryGenerationResult(
            text="topics: [рабочие задачи]\ndecisions: []\ntasks: []\nquestions: []\nrisks: []",
            finish_reason="stop",
        )


class FakeModelDownloadService:
    requests = []

    def __init__(self) -> None:
        self.busy = False
        self._events = []

    def start(self, request_value) -> None:  # type: ignore[no-untyped-def]
        type(self).requests.append(request_value)
        filename = (
            request_value.filenames[0]
            if request_value.filenames
            else "model-Q4_K_M.gguf"
        )
        target = Path(request_value.destination) / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fake")
        self._events = [
            ModelDownloadProgress(
                job_id=request_value.job_id,
                model_kind=request_value.model_kind,
                stage="downloading",
                downloaded_bytes=4,
                total_bytes=8,
                engine="http",
                route="direct",
            ),
            ModelDownloadResult(
                job_id=request_value.job_id,
                path=str(target),
                route="direct",
                engine="http",
                resumed=False,
            ),
        ]
        self.busy = True

    def poll_events(self):  # type: ignore[no-untyped-def]
        events, self._events = self._events, []
        self.busy = False
        return events

    def cancel(self) -> None:
        self.busy = False

    def close(self) -> None:
        self.busy = False


class SummaryTest(unittest.TestCase):
    def test_model_catalog_is_ordered_and_default_exists(self) -> None:
        specs = summary_model_specs()

        self.assertEqual(
            [
                "3.8B",
                "4B",
                "4B",
                "7B",
                "8B",
                "8B",
                "8B",
                "12B",
                "14B",
            ],
            [spec.parameters for spec in specs],
        )
        self.assertEqual(DEFAULT_SUMMARY_MODEL, summary_model_by_name(None).name)

    def test_summary_model_urls_and_ollama_tags_are_exposed(self) -> None:
        self.assertEqual(
            "https://huggingface.co/Qwen/Qwen3-4B-GGUF",
            summary_model_manual_download_url(DEFAULT_SUMMARY_MODEL),
        )
        self.assertEqual(
            "https://huggingface.co/unsloth/gemma-3-4b-it-GGUF/resolve/main/"
            "gemma-3-4b-it-IQ4_NL.gguf?download=true",
            summary_model_manual_download_url("gemma3:4b-it-q4_K_M"),
        )
        self.assertEqual(
            DEFAULT_SUMMARY_MODEL,
            summary_model_ollama_tag(DEFAULT_SUMMARY_MODEL),
        )

    def test_ollama_pull_can_prefer_cli(self) -> None:
        service = OllamaService()
        with (
            mock.patch.object(service, "_pull_model_rest") as rest,
            mock.patch.object(service, "pull_model_cli") as cli,
        ):
            service.pull_model("qwen3:4b", prefer_cli=True)

        rest.assert_not_called()
        cli.assert_called_once_with("qwen3:4b", None)

    def test_transcript_lines_use_chat_speaker_names(self) -> None:
        lines = transcript_lines_for_summary(
            [
                _utterance("self", "hello\nworld", 1.0),
                _utterance("remote", "да", 2.0, speaker="Алексей"),
                _utterance("remote", "без имени", 3.0),
            ]
        )

        self.assertIn(" / Я / hello world", lines[0])
        self.assertIn(" / Алексей / да", lines[1])
        self.assertIn(" / Собеседник / без имени", lines[2])

    def test_short_dialog_uses_fact_reduce_polish_pipeline(self) -> None:
        fake = FakeOllama()
        service = DialogSummaryService(fake)  # type: ignore[arg-type]

        result = service.prepare_summary(
            [_utterance("self", "короткий диалог", 1.0)],
            DEFAULT_SUMMARY_MODEL,
        )

        self.assertEqual(STRUCTURED_SUMMARY, result)
        self.assertEqual(3, len(fake.prompts))
        self.assertIn("Извлеки только явно подтверждённые факты", fake.prompts[0])
        self.assertIn("Ниже извлечённые факты", fake.prompts[1])
        self.assertIn("Ниже проверенные факты", fake.prompts[2])

    def test_long_dialog_uses_map_reduce(self) -> None:
        fake = FakeOllama()
        service = DialogSummaryService(fake)  # type: ignore[arg-type]
        lines = [f"{index} / Я / {'x' * 2000}" for index in range(40)]
        chunks = chunk_transcript_lines(lines, max_chars=4000)

        result = service.prepare_summary(
            [_utterance("self", "x" * 2000, float(index)) for index in range(40)],
            DEFAULT_SUMMARY_MODEL,
        )

        self.assertGreater(len(chunks), 1)
        self.assertEqual(STRUCTURED_SUMMARY, result)
        self.assertIn("Ниже проверенные факты", fake.prompts[-1])
        self.assertTrue(any("Ниже извлечённые факты" in prompt for prompt in fake.prompts))
        self.assertGreater(len(fake.prompts), 1)
        self.assertEqual(build_reduce_prompt(["a", "b"]).count("---"), 1)

    def test_chunk_budget_is_context_safe_and_splits_long_lines(self) -> None:
        spec = summary_model_by_name(DEFAULT_SUMMARY_MODEL)
        budget = summary_chunk_char_budget(spec, max_tokens=1400)
        chunks = chunk_transcript_lines(["x" * (budget * 2 + 200)], budget)

        self.assertLess(budget, spec.input_budget_chars)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(line) <= budget for chunk in chunks for line in chunk))

    def test_prepare_summary_keeps_prompts_under_safe_budget(self) -> None:
        fake = FakeOllama()
        service = DialogSummaryService(fake)  # type: ignore[arg-type]
        spec = summary_model_by_name(DEFAULT_SUMMARY_MODEL)
        budget = summary_chunk_char_budget(spec, max_tokens=1400)

        service.prepare_summary(
            [_utterance("self", "русский текст " * 800, float(index)) for index in range(12)],
            DEFAULT_SUMMARY_MODEL,
            options={"max_tokens": 1400},
        )

        transcript_prompt_limit = budget + 2_500
        self.assertTrue(
            all(len(prompt) <= transcript_prompt_limit for prompt in fake.prompts),
            max(len(prompt) for prompt in fake.prompts),
        )

    def test_missing_model_is_pulled_before_generate(self) -> None:
        fake = FakeOllama(has_model=False)
        service = DialogSummaryService(fake)  # type: ignore[arg-type]

        service.prepare_summary([_utterance("self", "text", 1.0)], DEFAULT_SUMMARY_MODEL)

        self.assertEqual([DEFAULT_SUMMARY_MODEL], fake.pulled)

    def test_summary_progress_is_determinate_across_pipeline(self) -> None:
        fake = NoisyProgressBackend()
        service = DialogSummaryService(fake)  # type: ignore[arg-type]
        progress_events: list[SummaryProgress] = []

        service.prepare_summary(
            [_utterance("self", "рабочий текст " * 80, float(index)) for index in range(4)],
            DEFAULT_SUMMARY_MODEL,
            progress=progress_events.append,
            options={"max_tokens": 1400},
        )

        self.assertTrue(progress_events)
        self.assertTrue(all(event.percent is not None for event in progress_events))
        self.assertLessEqual(max(event.progress_percent for event in progress_events), 96)
        self.assertIn("извлечение фактов", {event.stage.split()[0] + " " + event.stage.split()[1] for event in progress_events if len(event.stage.split()) >= 2})
        self.assertIn("оформление", {event.stage for event in progress_events})

    def test_summary_validation_rejects_repetition_loop(self) -> None:
        loop = "я могу посмотреть, " * 80

        self.assertIsNotNone(summary_validation_error(loop, require_sections=True))
        self.assertIsNone(summary_validation_error(STRUCTURED_SUMMARY, require_sections=True))

    def test_prepare_summary_retries_invalid_generation(self) -> None:
        fake = SequenceSummaryBackend(
            [
                "topics: [рабочие задачи]",
                "topics: [рабочие задачи]",
                "я могу посмотреть, " * 80,
                STRUCTURED_SUMMARY,
            ]
        )
        service = DialogSummaryService(fake)  # type: ignore[arg-type]

        result = service.prepare_summary(
            [_utterance("self", "короткий диалог", 1.0)],
            DEFAULT_SUMMARY_MODEL,
        )

        self.assertEqual(STRUCTURED_SUMMARY, result)
        self.assertEqual(4, len(fake.prompts))
        self.assertIn("Предыдущий ответ был отклонён", fake.prompts[-1])

    def test_prepare_summary_rejects_invalid_retry(self) -> None:
        fake = SequenceSummaryBackend(
            [
                "topics: [рабочие задачи]",
                "topics: [рабочие задачи]",
                "я могу посмотреть, " * 80,
                "снова повтор " * 80,
            ]
        )
        service = DialogSummaryService(fake)  # type: ignore[arg-type]

        with self.assertRaisesRegex(RuntimeError, "некорректное саммери"):
            service.prepare_summary(
                [_utterance("self", "короткий диалог", 1.0)],
                DEFAULT_SUMMARY_MODEL,
            )

    def test_reduce_truncation_uses_compact_local_fallback(self) -> None:
        fake = SequenceSummaryBackend(
            [
                "topics: [инциденты, статусы]\ndecisions: [проверить интеграцию]\ntasks: [исправить статусы]\nquestions: []\nrisks: []",
                SummaryGenerationResult(text="очень длинный reduce", finish_reason="length"),
                SummaryGenerationResult(text="снова слишком длинный reduce", finish_reason="length"),
                STRUCTURED_SUMMARY,
            ]
        )
        service = DialogSummaryService(fake)  # type: ignore[arg-type]

        result = service.prepare_summary(
            [_utterance("remote", "обсуждали статусы инцидентов", 1.0)],
            DEFAULT_SUMMARY_MODEL,
        )

        self.assertEqual(STRUCTURED_SUMMARY, result)
        self.assertEqual(4, len(fake.prompts))
        self.assertIn("topics: [инциденты; статусы]", fake.prompts[-1])

    def test_polish_truncation_uses_deterministic_markdown_fallback(self) -> None:
        fake = SequenceSummaryBackend(
            [
                "topics: [инциденты, статусы]\ndecisions: [проверить интеграцию]\ntasks: [исправить статусы]\nquestions: [как синхронизировать статусы]\nrisks: [ошибки в статусах]",
                "topics: [инциденты; статусы]\ndecisions: [проверить интеграцию]\ntasks: [исправить статусы]\nquestions: [как синхронизировать статусы]\nrisks: [ошибки в статусах]",
                SummaryGenerationResult(text=_truncated_structured_summary(), finish_reason="stop"),
                SummaryGenerationResult(text=_truncated_structured_summary(), finish_reason="stop"),
            ]
        )
        service = DialogSummaryService(fake)  # type: ignore[arg-type]

        result = service.prepare_summary(
            [_utterance("remote", "обсуждали статусы инцидентов", 1.0)],
            DEFAULT_SUMMARY_MODEL,
        )

        self.assertIn("## Риски/важные замечания", result)
        self.assertIn("- ошибки в статусах.", result)
        self.assertIsNone(summary_validation_error(result, require_sections=True))

    def test_compact_fact_blocks_limits_and_deduplicates_items(self) -> None:
        compact = compact_fact_blocks(
            [
                "topics: [инциденты, статусы, инциденты]\n"
                "decisions:\n"
                "- проверить интеграцию\n"
                "- проверить интеграцию\n"
                "tasks: [исправить статусы; обновить таблицы]",
            ]
        )

        self.assertIn("topics: [инциденты; статусы]", compact)
        self.assertIn("decisions: [проверить интеграцию]", compact)
        self.assertIn("tasks: [исправить статусы; обновить таблицы]", compact)

    def test_render_summary_from_facts_creates_all_sections(self) -> None:
        rendered = render_summary_from_facts(
            "topics: [инциденты; статусы]\n"
            "decisions: [проверить интеграцию]\n"
            "tasks: [исправить статусы]\n"
            "questions: []\n"
            "risks: []"
        )

        self.assertIsNone(summary_validation_error(rendered, require_sections=True))
        self.assertIn("## Открытые вопросы\nнет данных", rendered)

    def test_summary_validation_requires_all_sections(self) -> None:
        missing_risks = STRUCTURED_SUMMARY.replace(
            "\n## Риски/важные замечания\nнет данных",
            "",
        )

        error = summary_validation_error(missing_risks, require_sections=True)

        self.assertIsNotNone(error)
        self.assertIn("риски/важные замечания", error or "")

    def test_summary_validation_rejects_truncated_finish_reason(self) -> None:
        result = SummaryGenerationResult(
            text=STRUCTURED_SUMMARY,
            finish_reason="length",
        )

        self.assertIn(
            "лимиту токенов",
            summary_validation_error(result, require_sections=True) or "",
        )

    def test_summary_validation_rejects_truncated_text_tail(self) -> None:
        truncated = STRUCTURED_SUMMARY.replace(
            "## Риски/важные замечания\nнет данных",
            "## Риски/важные замечания\n- Нужно проверить новый договор",
        )

        self.assertEqual(
            "ответ оборвался",
            summary_validation_error(truncated, require_sections=True),
        )

    def test_weak_grounding_terms_detect_repeated_unconfirmed_terms(self) -> None:
        weak = weak_grounding_terms(
            build_polish_prompt("Altask Altask интеграция интеграция"),
            "В диалоге Altask упомянут один раз.",
        )

        self.assertIn("altask", weak)

    def test_hardware_warning_for_14b_on_small_gpu(self) -> None:
        capabilities = BuildCapabilities(
            platform="linux",
            architecture="x86_64",
            audio_backend="PulseAudio",
            builtin_summary_accelerator="cuda",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
        )
        with (
            mock.patch.object(summary_module, "build_capabilities", return_value=capabilities),
            mock.patch("pretty_listener.summary._selected_cuda_vram_mb", return_value=8_192),
        ):
            estimate = estimate_summary_hardware(
                "qwen3:14b-q4_K_M",
                "cuda",
                0,
            )

        self.assertIsNotNone(estimate.warning)

    def test_builtin_summary_runtime_respects_packaged_capabilities(self) -> None:
        cpu_build = BuildCapabilities(
            platform="windows",
            architecture="x86_64",
            audio_backend="WASAPI",
            builtin_summary_accelerator="cpu",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
        )
        metal_build = BuildCapabilities(
            platform="macos",
            architecture="arm64",
            audio_backend="CoreAudio + ScreenCaptureKit",
            builtin_summary_accelerator="metal",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
        )

        with mock.patch.object(
            summary_module, "build_capabilities", return_value=cpu_build
        ):
            self.assertEqual(
                "cpu",
                summary_module._summary_runtime_for_device("auto", None)[
                    "device_mode"
                ],
            )
            self.assertEqual(
                "cpu",
                summary_module._summary_runtime_for_device("cuda", 0)[
                    "device_mode"
                ],
            )

        with mock.patch.object(
            summary_module, "build_capabilities", return_value=metal_build
        ):
            self.assertEqual(
                "metal",
                summary_module._summary_runtime_for_device("auto", None)[
                    "device_mode"
                ],
            )

    def test_auto_recommendation_uses_strongest_safe_gpu_tier(self) -> None:
        with mock.patch("pretty_listener.summary._best_cuda_vram_mb", return_value=16_384):
            recommended = recommend_summary_model("auto")

        self.assertEqual("qwen3:14b-q4_K_M", recommended.spec.name)

        with mock.patch("pretty_listener.summary._best_cuda_vram_mb", return_value=8_192):
            recommended = recommend_summary_model("auto")

        self.assertEqual("qwen3:8b-q4_K_M", recommended.spec.name)

    def test_auto_backend_resolves_to_builtin_gguf(self) -> None:
        self.assertEqual(SUMMARY_BACKEND_BUILTIN_GGUF, resolve_summary_backend("auto"))
        self.assertEqual(
            SUMMARY_BACKEND_BUILTIN_GGUF,
            resolve_summary_backend(SUMMARY_BACKEND_BUILTIN_GGUF),
        )
        self.assertEqual(SUMMARY_BACKEND_API, resolve_summary_backend("api"))

    def test_openai_compatible_backend_sends_chat_completion_request(self) -> None:
        profile = SummaryApiProfile(
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model="deepseek-chat",
            api_key="secret",
        )
        captured = {}

        class FakeResponse:
            def __enter__(self):  # type: ignore[no-untyped-def]
                return self

            def __exit__(self, *args):  # type: ignore[no-untyped-def]
                return False

            def read(self) -> bytes:
                return json.dumps(
                    {
                        "choices": [
                            {
                                "message": {"content": "Готовое саммери"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"completion_tokens": 12},
                    }
                ).encode("utf-8")

        def fake_urlopen(req, timeout=None):  # type: ignore[no-untyped-def]
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["headers"] = dict(req.header_items())
            return FakeResponse()

        with mock.patch("pretty_listener.summary.request.urlopen", fake_urlopen):
            result = OpenAICompatibleSummaryService(profile).generate(
                "ignored",
                "2026-06-07 12:00:00 / Алексей / Привет",
                options={"temperature": 0.1, "top_p": 0.8, "max_tokens": 512},
            )

        self.assertEqual("https://api.deepseek.com/chat/completions", captured["url"])
        self.assertEqual("deepseek-chat", captured["body"]["model"])
        self.assertEqual(512, captured["body"]["max_tokens"])
        self.assertEqual("Bearer secret", captured["headers"]["Authorization"])
        self.assertIn("2026-06-07", captured["body"]["messages"][1]["content"])
        self.assertEqual("Готовое саммери", result.text)
        self.assertEqual("stop", result.finish_reason)
        self.assertEqual(12, result.generated_tokens)

    def test_openai_compatible_backend_maps_auth_and_rate_errors(self) -> None:
        profile = SummaryApiProfile(api_key="bad")

        def auth_error(req, timeout=None):  # type: ignore[no-untyped-def]
            raise error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(b'{"error":{"message":"bad key"}}'),
            )

        with mock.patch("pretty_listener.summary.request.urlopen", auth_error):
            with self.assertRaisesRegex(RuntimeError, "ключ API неверный"):
                OpenAICompatibleSummaryService(profile).generate("ignored", "prompt")

        def rate_error(req, timeout=None):  # type: ignore[no-untyped-def]
            raise error.HTTPError(
                req.full_url,
                429,
                "Too Many Requests",
                {},
                io.BytesIO(b'{"error":{"message":"rate limit"}}'),
            )

        with mock.patch("pretty_listener.summary.request.urlopen", rate_error):
            with self.assertRaisesRegex(RuntimeError, "лимит API"):
                OpenAICompatibleSummaryService(profile).generate("ignored", "prompt")

    def test_openai_compatible_backend_stop_is_latched_until_next_job(self) -> None:
        profile = SummaryApiProfile(api_key="secret")
        service = OpenAICompatibleSummaryService(profile)

        service.close()

        with self.assertRaisesRegex(RuntimeError, "остановлено"):
            service.generate("ignored", "prompt")
        service.reset_cancellation()
        self.assertFalse(service._cancelled.is_set())

    def test_builtin_backend_uses_existing_local_gguf_without_download(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            spec = summary_model_by_name(DEFAULT_SUMMARY_MODEL)
            model_dir = Path(temp_dir) / spec.slug
            model_dir.mkdir(parents=True)
            local_model = model_dir / "qwen3-4b-q4_k_m.gguf"
            local_model.write_bytes(b"fake")
            service = BuiltinGgufSummaryService(model_root=temp_dir)

            with mock.patch.object(service, "_download_model") as download:
                service.ensure_model(DEFAULT_SUMMARY_MODEL)

            download.assert_not_called()
            self.assertEqual(str(local_model), service._model_paths[DEFAULT_SUMMARY_MODEL])

    def test_builtin_backend_uses_external_gguf_without_copying(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            external_model = Path(temp_dir) / "external-qwen.gguf"
            external_model.write_bytes(b"fake")
            cache_root = Path(temp_dir) / "cache"
            service = BuiltinGgufSummaryService(
                model_root=cache_root,
                local_model_path=external_model,
            )

            with mock.patch.object(service, "_download_model") as download:
                service.ensure_model(DEFAULT_SUMMARY_MODEL)

            download.assert_not_called()
            self.assertEqual(
                str(external_model),
                service._model_paths[DEFAULT_SUMMARY_MODEL],
            )
            self.assertFalse(cache_root.exists())

    def test_builtin_backend_reuses_global_huggingface_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            spec = summary_model_by_name(DEFAULT_SUMMARY_MODEL)
            cached_model = Path(temp_dir) / "cached-Q4_K_M.gguf"
            cached_model.write_bytes(b"fake")
            cache_info = types.SimpleNamespace(
                repos=[
                    types.SimpleNamespace(
                        repo_id=spec.gguf_repos[0],
                        revisions=[
                            types.SimpleNamespace(
                                files=[types.SimpleNamespace(file_path=cached_model)]
                            )
                        ],
                    )
                ]
            )
            service = BuiltinGgufSummaryService(
                model_root=Path(temp_dir) / "application-cache"
            )

            with mock.patch("huggingface_hub.scan_cache_dir", return_value=cache_info):
                found = service._find_local_model(spec)  # type: ignore[attr-defined]

            self.assertEqual(cached_model, found)

    def test_builtin_backend_uses_shared_downloader_after_repo_resolution(self) -> None:
        class FakeHuggingFaceHub:
            class HfApi:
                def __init__(self, token=None) -> None:  # type: ignore[no-untyped-def]
                    self.token = token

                def list_repo_files(self, repo_id):  # type: ignore[no-untyped-def]
                    return ["model-Q4_K_M.gguf"]

        with tempfile.TemporaryDirectory() as temp_dir:
            service = BuiltinGgufSummaryService(model_root=temp_dir)
            spec = summary_model_by_name(DEFAULT_SUMMARY_MODEL)
            FakeModelDownloadService.requests = []
            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": FakeHuggingFaceHub}),
                mock.patch(
                    "pretty_listener.summary.ModelDownloadService",
                    FakeModelDownloadService,
                ),
            ):
                path = service._download_model(spec, progress=None)  # type: ignore[attr-defined]

            self.assertEqual(Path(temp_dir) / spec.slug / "model-Q4_K_M.gguf", path)
            self.assertTrue(path.exists())
            self.assertEqual(spec.gguf_repos[0], FakeModelDownloadService.requests[0].repo_id)

    def test_builtin_backend_uses_manual_filename_directly_without_hub_api(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service = BuiltinGgufSummaryService(model_root=temp_dir)
            spec = summary_model_by_name("gemma3:4b-it-q4_K_M")
            events = []
            FakeModelDownloadService.requests = []
            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": None}),
                mock.patch(
                    "pretty_listener.summary.ModelDownloadService",
                    FakeModelDownloadService,
                ),
            ):
                path = service._download_model(spec, progress=events.append)  # type: ignore[attr-defined]

            self.assertEqual(
                ("unsloth/gemma-3-4b-it-GGUF",),
                tuple(request.repo_id for request in FakeModelDownloadService.requests),
            )
            self.assertEqual(
                ("gemma-3-4b-it-IQ4_NL.gguf",),
                FakeModelDownloadService.requests[0].filenames,
            )
            self.assertEqual(Path(temp_dir) / spec.slug / "gemma-3-4b-it-IQ4_NL.gguf", path)
            self.assertTrue(path.exists())
            self.assertTrue(any(event.percent == 50 for event in events))

    def test_builtin_backend_passes_huggingface_token_to_api(self) -> None:
        class FakeHuggingFaceHub:
            tokens: list[str | None] = []

            class HfApi:
                def __init__(self, token=None) -> None:  # type: ignore[no-untyped-def]
                    FakeHuggingFaceHub.tokens.append(token)

                def list_repo_files(self, repo_id):  # type: ignore[no-untyped-def]
                    return ["model-Q4_K_M.gguf"]

        service = BuiltinGgufSummaryService()
        spec = summary_model_by_name(DEFAULT_SUMMARY_MODEL)

        repo_id, filename = service._resolve_repo_file(  # type: ignore[attr-defined]
            spec,
            FakeHuggingFaceHub,
            "hf_secret",
        )

        self.assertEqual(spec.gguf_repos[0], repo_id)
        self.assertEqual("model-Q4_K_M.gguf", filename)
        self.assertEqual(["hf_secret"], FakeHuggingFaceHub.tokens)


def _utterance(
    source: str,
    text: str,
    started_at: float,
    speaker: str | None = None,
) -> Utterance:
    return Utterance(
        id=int(started_at),
        source=source,  # type: ignore[arg-type]
        started_at=started_at,
        ended_at=started_at + 1,
        recognized_at=started_at + 2,
        language="ru",
        language_probability=0.9,
        text=text,
        duration_ms=1000,
        dialog_id=1,
        speaker_display_name=speaker,
    )


def _truncated_structured_summary() -> str:
    return (
        "## Кратко\n"
        "Диалог о рабочих задачах.\n\n"
        "## Основные темы\n"
        "- Обсуждали инциденты.\n\n"
        "## Решения\n"
        "- Проверить интеграцию.\n\n"
        "## Задачи\n"
        "- Исправить статусы.\n\n"
        "## Открытые вопросы\n"
        "- Как синхронизировать статусы.\n\n"
        "## Риски/важные замечания\n"
        "- Нужно проверить новый договор"
    )


if __name__ == "__main__":
    unittest.main()
