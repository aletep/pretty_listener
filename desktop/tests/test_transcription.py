from __future__ import annotations

import os
import queue
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

from pretty_listener.config import (
    MODEL_CHOICES,
    memory_safe_worker_count,
    transcription_worker_count,
)
from pretty_listener.models import (
    AudioBatch,
    SpeakerAssignmentPlan,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)
from pretty_listener.transcription import (
    WhisperRuntime,
    TranscriptionService,
    _load_model,
    _huggingface_resolve_url,
    _transcribe_turns,
    _transcribe_turn,
    _whisper_model_path_has_required_files,
    _write_temp_wav,
    huggingface_download_mode,
    huggingface_endpoint,
    huggingface_token,
    normalize_proxy_environment,
    list_whisper_devices,
    preload_model_job,
    resolve_whisper_runtime,
    transcribe_batch,
    whisper_model_download_request,
)


def fake_transcribe(
    batch: AudioBatch, model_size: str, device: str, compute_type: str
) -> TranscriptionResult:
    return TranscriptionResult(
        source=batch.source,
        started_at=batch.started_at,
        ended_at=batch.ended_at,
        recognized_at=3.0,
        language="en",
        language_probability=1.0,
        text=f"{model_size}/{device}/{compute_type}",
        device_name=batch.device_name,
    )


class TranscriptionTest(unittest.TestCase):
    def test_turn_result_uses_whisper_segment_time_bounds(self) -> None:
        class TimedSegment:
            text = " timed "
            start = 0.4
            end = 1.6

        class TimedModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                return [TimedSegment()], FakeInfo()

        result = _transcribe_turn(
            SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=13.0,
                sample_rate=16_000,
                pcm_bytes=b"\0\0" * 48_000,
            ),
            TimedModel(),
        )

        self.assertEqual("timed", result.text)
        self.assertAlmostEqual(10.4, result.started_at)
        self.assertAlmostEqual(11.6, result.ended_at)

    def test_whisper_model_path_requires_core_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            model_dir = Path(temp_dir)
            self.assertFalse(_whisper_model_path_has_required_files(model_dir))

            for filename in ("config.json", "model.bin", "tokenizer.json"):
                (model_dir / filename).write_text("ok", encoding="utf-8")

            self.assertTrue(_whisper_model_path_has_required_files(model_dir))

    def test_service_uses_mocked_worker(self) -> None:
        service = TranscriptionService(
            model_size="small",
            device="cpu",
            compute_type="int8",
            max_workers=1,
            transcribe_fn=fake_transcribe,
        )
        batch = AudioBatch(
            source="self",
            started_at=1.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00" * 960,
            device_name="mic",
        )

        try:
            result = service.submit(batch).result(timeout=3)
        finally:
            service.stop()

        self.assertEqual("small/cpu/int8", result.text)
        self.assertEqual("self", result.source)
        self.assertEqual("mic", result.device_name)

    def test_temp_wav_can_be_removed_after_worker_finishes(self) -> None:
        batch = AudioBatch(
            source="remote",
            started_at=1.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00" * 960,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir) / "segment.wav"
            with mock.patch("tempfile.NamedTemporaryFile") as named_temp:
                handle = mock.Mock()
                handle.name = str(temp_path)
                named_temp.return_value = handle
                path = _write_temp_wav(batch)

            self.assertTrue(path.exists())
            path.unlink(missing_ok=True)
            self.assertFalse(path.exists())

    def test_temp_wav_reads_only_referenced_media_turn(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.wav"
            samples = (
                b"\x01\x00" * 16_000
                + b"\x02\x00" * 16_000
                + b"\x03\x00" * 16_000
            )
            with wave.open(str(source_path), "wb") as source:
                source.setnchannels(1)
                source.setsampwidth(2)
                source.setframerate(16_000)
                source.writeframes(samples)
            turn = SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=11.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path=str(source_path),
                audio_start_seconds=1.0,
                audio_end_seconds=2.0,
            )

            path = _write_temp_wav(turn)
            try:
                with wave.open(str(path), "rb") as segment:
                    extracted = segment.readframes(segment.getnframes())
            finally:
                path.unlink(missing_ok=True)

        self.assertEqual(b"\x02\x00" * 16_000, extracted)

    def test_live_remote_batch_streams_turn_results(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        batch = AudioBatch(
            source="remote",
            started_at=10.0,
            ended_at=12.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00\x00" * 32_000,
            device_name="monitor",
        )

        with (
            mock.patch("pretty_listener.transcription._load_model", return_value=FakeModel()),
            mock.patch("pretty_listener.transcription.SpeakerTurnAnalyzer") as analyzer_cls,
        ):
            analyzer_cls.return_value.analyze.return_value = [
                SpeakerTurn(
                    source="remote",
                    started_at=10.0,
                    ended_at=12.0,
                    sample_rate=16_000,
                    pcm_bytes=b"\x00\x00" * 32_000,
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                    local_cluster_id=1,
                )
            ]

            result = transcribe_batch(
                batch,
                model_size="small",
                device="cpu",
                compute_type="int8",
                job_id="live-1",
                dialog_id=5,
                event_queue=event_queue,
            )

        events: list[object] = []
        while not event_queue.empty():
            events.append(event_queue.get_nowait())

        self.assertEqual(["live text"], [row.text for row in result])
        self.assertTrue(any(isinstance(event, SpeakerAssignmentPlan) for event in events))
        turn_events = [
            event for event in events if isinstance(event, TranscribedTurnResult)
        ]
        self.assertEqual(1, len(turn_events))
        self.assertEqual(5, turn_events[0].dialog_id)
        self.assertEqual("live text", turn_events[0].result.text)

    def test_worker_count_is_memory_safe_by_model(self) -> None:
        self.assertEqual(
            ("tiny", "base", "small", "medium", "turbo", "large"),
            MODEL_CHOICES,
        )
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
        ):
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "medium",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                3,
                memory_safe_worker_count(
                    "small",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "medium",
                    available_memory_mb_value=2 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "turbo",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "large",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "small",
                    available_memory_mb_value=16 * 1024,
                    runtime=WhisperRuntime(device="cuda", compute_type="float16"),
                ),
            )

    def test_worker_count_env_override_is_upper_limit(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"PRETTY_LISTENER_TRANSCRIPTION_WORKERS": "2"},
                clear=True,
            ),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
        ):
            self.assertEqual(
                2,
                memory_safe_worker_count(
                    "small",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "medium",
                    available_memory_mb_value=16 * 1024,
                ),
            )

    def test_worker_count_user_limit_is_upper_limit(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
            mock.patch("pretty_listener.config.available_memory_mb", return_value=16 * 1024),
        ):
            self.assertEqual(2, transcription_worker_count("small", user_limit=2))
            self.assertEqual(8, transcription_worker_count("medium", user_limit=8))

    def test_worker_count_unsafe_env_uses_cpu_based_parallelism(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"PRETTY_LISTENER_ALLOW_UNSAFE_WORKERS": "1"},
                clear=True,
            ),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
        ):
            self.assertEqual(8, transcription_worker_count("medium"))

    def test_socks_proxy_scheme_is_normalized_for_huggingface(self) -> None:
        environ = {
            "ALL_PROXY": "socks://127.0.0.1:12334/",
            "HTTPS_PROXY": "http://127.0.0.1:12334",
        }

        changes = normalize_proxy_environment(environ)

        self.assertEqual("socks5://127.0.0.1:12334/", environ["ALL_PROXY"])
        self.assertEqual("http://127.0.0.1:12334", environ["HTTPS_PROXY"])
        self.assertEqual(
            {
                "ALL_PROXY": (
                    "socks://127.0.0.1:12334/",
                    "socks5://127.0.0.1:12334/",
                )
            },
            changes,
        )

    def test_huggingface_token_uses_supported_env_names(self) -> None:
        self.assertEqual(
            "hf_primary",
            huggingface_token(
                {
                    "HF_TOKEN": " hf_primary ",
                    "HUGGINGFACE_HUB_TOKEN": "hf_secondary",
                }
            ),
        )
        self.assertEqual(
            "hf_secondary",
            huggingface_token({"HUGGINGFACE_HUB_TOKEN": "hf_secondary"}),
        )
        self.assertIsNone(huggingface_token({}))

    def test_huggingface_endpoint_can_use_pretty_listener_override(self) -> None:
        self.assertEqual(
            "https://mirror.example",
            huggingface_endpoint({"PRETTY_LISTENER_HF_ENDPOINT": "https://mirror.example/"}),
        )
        self.assertEqual(
            "https://hf.example",
            huggingface_endpoint(
                {
                    "PRETTY_LISTENER_HF_ENDPOINT": "https://mirror.example/",
                    "HF_ENDPOINT": "https://hf.example/",
                }
            ),
        )

    def test_huggingface_resolve_url_uses_configured_endpoint(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"PRETTY_LISTENER_HF_ENDPOINT": "https://mirror.example"},
            clear=True,
        ):
            url = _huggingface_resolve_url("org/model", "dir/model file.gguf")

        self.assertEqual(
            "https://mirror.example/org/model/resolve/main/dir/model%20file.gguf",
            url,
        )

    def test_huggingface_download_mode_supports_direct_override(self) -> None:
        self.assertEqual(
            "direct",
            huggingface_download_mode({"PRETTY_LISTENER_HF_DOWNLOAD_MODE": "direct"}),
        )
        self.assertEqual(
            "auto",
            huggingface_download_mode({"PRETTY_LISTENER_HF_DOWNLOAD_MODE": "weird"}),
        )

    def test_resolve_runtime_falls_back_to_cpu_when_cuda_unavailable(self) -> None:
        with (
            mock.patch("pretty_listener.transcription._cuda_device_count", return_value=0),
            mock.patch("pretty_listener.transcription._unsupported_gpu_summary", return_value=None),
        ):
            runtime = resolve_whisper_runtime("small")

        self.assertEqual("cpu", runtime.device)
        self.assertEqual("int8", runtime.compute_type)
        self.assertEqual(0, runtime.device_index)
        self.assertEqual("CPU · int8", runtime.label)

    def test_forced_cpu_runtime(self) -> None:
        runtime = resolve_whisper_runtime("large", "cpu")

        self.assertEqual("cpu", runtime.device)
        self.assertEqual("int8", runtime.compute_type)
        self.assertEqual("CPU · int8", runtime.label)

    def test_resolve_runtime_uses_largest_cuda_gpu_and_float16(self) -> None:
        with (
            mock.patch("pretty_listener.transcription._cuda_device_count", return_value=2),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    types.SimpleNamespace(
                        index=0,
                        name="Small GPU",
                        memory_total_mb=8_192,
                    ),
                    types.SimpleNamespace(
                        index=1,
                        name="Big GPU",
                        memory_total_mb=24_576,
                    ),
                ],
            ),
            mock.patch("pretty_listener.transcription._cuda_compute_type", return_value="float16"),
        ):
            runtime = resolve_whisper_runtime("large")

        self.assertEqual("cuda", runtime.device)
        self.assertEqual("float16", runtime.compute_type)
        self.assertEqual(1, runtime.device_index)
        self.assertEqual("CUDA: Big GPU · float16", runtime.label)

    def test_forced_cuda_runtime_uses_selected_gpu(self) -> None:
        with (
            mock.patch("pretty_listener.transcription._cuda_device_count", return_value=2),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    types.SimpleNamespace(
                        index=0,
                        name="Small GPU",
                        memory_total_mb=8_192,
                    ),
                    types.SimpleNamespace(
                        index=1,
                        name="Big GPU",
                        memory_total_mb=24_576,
                    ),
                ],
            ),
            mock.patch("pretty_listener.transcription._cuda_compute_type", return_value="float16"),
        ):
            runtime = resolve_whisper_runtime("small", "cuda", 0)

        self.assertEqual("cuda", runtime.device)
        self.assertEqual(0, runtime.device_index)
        self.assertEqual("CUDA: Small GPU · float16", runtime.label)

    def test_list_whisper_devices_includes_cuda_and_unsupported(self) -> None:
        with (
            mock.patch("pretty_listener.transcription._cuda_device_count", return_value=1),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    types.SimpleNamespace(
                        index=0,
                        name="GPU",
                        memory_total_mb=12_288,
                    )
                ],
            ),
            mock.patch(
                "pretty_listener.transcription._unsupported_gpu_lines",
                return_value=["00:02.0 VGA compatible controller: Intel Graphics"],
            ),
        ):
            devices = list_whisper_devices()

        self.assertEqual(["auto", "cpu", "cuda:0", "unsupported:0"], [item.id for item in devices])
        self.assertFalse(devices[-1].enabled)

    def test_cuda_model_load_failure_falls_back_to_cpu_once(self) -> None:
        import pretty_listener.transcription as transcription

        calls: list[tuple[str, str, str, int]] = []

        class FakeWhisperModel:
            def __init__(
                self,
                model_size: str,
                device: str,
                compute_type: str,
                device_index: int = 0,
            ) -> None:
                calls.append((model_size, device, compute_type, device_index))
                if device == "cuda":
                    raise RuntimeError("cuda unavailable")
                self.device = device

        old_model = transcription._MODEL
        old_key = transcription._MODEL_KEY
        old_fallbacks = dict(transcription._MODEL_FALLBACKS)
        transcription._MODEL = None
        transcription._MODEL_KEY = None
        transcription._MODEL_FALLBACKS.clear()
        fake_module = types.SimpleNamespace(WhisperModel=FakeWhisperModel)
        try:
            with mock.patch.dict(sys.modules, {"faster_whisper": fake_module}):
                first = _load_model("small", "cuda", "float16", 0)
                second = _load_model("small", "cuda", "float16", 0)
        finally:
            transcription._MODEL = old_model
            transcription._MODEL_KEY = old_key
            transcription._MODEL_FALLBACKS.clear()
            transcription._MODEL_FALLBACKS.update(old_fallbacks)

        self.assertEqual("cpu", first.device)
        self.assertIs(first, second)
        self.assertEqual(
            [
                ("small", "cuda", "float16", 0),
                ("small", "cpu", "int8", 0),
            ],
            calls,
        )

    def test_preload_model_job_reports_loaded_runtime(self) -> None:
        import pretty_listener.transcription as transcription

        old_key = transcription._MODEL_KEY
        transcription._MODEL_KEY = None

        def fake_load(
            model_size: str,
            device: str,
            compute_type: str,
            device_index: int = 0,
        ):
            transcription._MODEL_KEY = (
                model_size,
                "cpu",
                "int8",
                0,
            )
            return object()

        try:
            with mock.patch("pretty_listener.transcription._load_model", fake_load):
                runtime = preload_model_job("small", "cuda", "float16", 1)
        finally:
            transcription._MODEL_KEY = old_key

        self.assertEqual("cpu", runtime.device)
        self.assertEqual("int8", runtime.compute_type)
        self.assertEqual("fallback from cuda to CPU during model preload", runtime.reason)

    def test_preload_uses_supplied_local_path_without_downloading(self) -> None:
        events: queue.Queue = queue.Queue()
        with (
            mock.patch("pretty_listener.transcription._MODEL_KEY", None),
            mock.patch("pretty_listener.transcription._download_model_with_progress") as download,
            mock.patch("pretty_listener.transcription._load_model") as load,
        ):
            preload_model_job(
                "small",
                "cpu",
                "int8",
                event_queue=events,
                model_path="/models/whisper-small",
            )

        download.assert_not_called()
        load.assert_called_once_with(
            "small",
            "cpu",
            "int8",
            0,
            model_path="/models/whisper-small",
        )

    def test_whisper_download_request_uses_shared_fast_downloader(self) -> None:
        with mock.patch("pretty_listener.transcription.data_dir", return_value=Path("/data")):
            request_value = whisper_model_download_request(
                "small",
                route_policy="proxy",
                download_profile="stable",
                job_id="job",
                repo_id="Systran/faster-whisper-small",
                token="secret",
            )

        self.assertEqual("proxy", request_value.route_policy)
        self.assertEqual("stable", request_value.profile)
        self.assertEqual("config.json", request_value.probe_filename)
        self.assertIn("model.bin", request_value.required_files)
        self.assertNotIn("secret", repr(request_value.destination))

    def test_multiple_turns_use_parallel_transcription_and_stream_in_order(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        turns = [
            SpeakerTurn(
                source="remote",
                started_at=10.0 + index,
                ended_at=10.8 + index,
                sample_rate=16_000,
                pcm_bytes=b"\x00\x00" * 16_000,
                device_name="monitor",
                speaker_voiceprint=[1.0, 0.0],
                local_cluster_id=1,
            )
            for index in range(3)
        ]
        fake_results = [
            (
                1,
                TranscriptionResult(
                    source="remote",
                    started_at=10.0,
                    ended_at=10.8,
                    recognized_at=20.0,
                    language="ru",
                    language_probability=0.9,
                    text="first",
                    device_name="monitor",
                ),
            ),
            (
                2,
                TranscriptionResult(
                    source="remote",
                    started_at=11.0,
                    ended_at=11.8,
                    recognized_at=21.0,
                    language="ru",
                    language_probability=0.9,
                    text="second",
                    device_name="monitor",
                ),
            ),
            (
                3,
                TranscriptionResult(
                    source="remote",
                    started_at=12.0,
                    ended_at=12.8,
                    recognized_at=22.0,
                    language="ru",
                    language_probability=0.9,
                    text="third",
                    device_name="monitor",
                ),
            ),
        ]

        with mock.patch(
            "pretty_listener.transcription._parallel_transcribe_turns",
            return_value=fake_results,
        ) as parallel:
            results = _transcribe_turns(
                turns,
                model=None,
                model_size="small",
                device="cpu",
                compute_type="int8",
                event_queue=event_queue,
                job_id="job-1",
                dialog_id=7,
            )

        turn_events: list[TranscribedTurnResult] = []
        while not event_queue.empty():
            event = event_queue.get_nowait()
            if isinstance(event, TranscribedTurnResult):
                turn_events.append(event)

        parallel.assert_called_once()
        self.assertEqual(["first", "second", "third"], [result.text for result in results])
        self.assertEqual([1, 2, 3], [event.turn_index for event in turn_events])
        self.assertEqual(["first", "second", "third"], [event.result.text for event in turn_events])

class FakeSegment:
    text = " live text "


class FakeInfo:
    language = "en"
    language_probability = 0.9


class FakeModel:
    def transcribe(self, path: str, language=None, vad_filter=True):  # type: ignore[no-untyped-def]
        return [FakeSegment()], FakeInfo()


if __name__ == "__main__":
    unittest.main()
