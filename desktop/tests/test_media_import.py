from __future__ import annotations

import subprocess
import tempfile
import unittest
import wave
import queue
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from pretty_listener.community_diarization import (
    COMMUNITY_BACKEND,
    CommunityDiarizationResult,
    CommunityDiarizationUnavailable,
    CommunitySegment,
)
from pretty_listener.media_import import (
    MediaFileAnalysis,
    MediaFileTranscription,
    MediaImportService,
    analyze_media_file,
    build_extract_audio_command,
    discover_media_files,
    extract_audio_to_temp_wav,
    missing_media_tools,
    transcribe_media_file,
)
from pretty_listener.models import (
    ProcessingProgress,
    SpeakerActivity,
    SpeakerAssignmentPlan,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)


def fake_import(
    media_path: str,
    relative_path: str,
    timeline_started_at: float,
    timeline_offset_seconds: float,
    model_size: str,
    device: str,
    compute_type: str,
) -> MediaFileTranscription:
    return MediaFileTranscription(
        media_path=media_path,
        relative_path=relative_path,
        duration_seconds=1.0,
        results=[
            TranscriptionResult(
                source="remote",
                started_at=timeline_started_at + timeline_offset_seconds,
                ended_at=timeline_started_at + timeline_offset_seconds + 1.0,
                recognized_at=3.0,
                language="en",
                language_probability=0.9,
                text=f"{model_size}/{device}/{compute_type}",
                device_name=f"media:{relative_path}",
            )
        ],
        warnings=[],
    )


@dataclass(frozen=True)
class FakeSegment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class FakeInfo:
    language: str = "en"
    language_probability: float = 0.8


class FakeModel:
    def transcribe(self, path: str, language=None, vad_filter=True):  # type: ignore[no-untyped-def]
        return (
            [
                FakeSegment(0.1, 0.9, " hello "),
                FakeSegment(1.0, 1.2, "   "),
                FakeSegment(1.2, 1.8, "world"),
            ],
            FakeInfo(),
        )


class MediaImportTest(unittest.TestCase):
    def test_discover_media_files_sorts_supported_files_recursively(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "notes.txt").write_text("skip", encoding="utf-8")
            (root / "call.MP4").write_bytes(b"")
            nested = root / "nested"
            nested.mkdir()
            (nested / "audio.mp3").write_bytes(b"")
            (nested / "image.png").write_bytes(b"")

            files = discover_media_files(root)

        self.assertEqual(["call.MP4", "nested/audio.mp3"], [file.relative_to(root).as_posix() for file in files])

    def test_discover_single_unsupported_file_returns_empty_list(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "notes.txt"
            path.write_text("skip", encoding="utf-8")

            files = discover_media_files(path)

        self.assertEqual([], files)

    def test_missing_media_tools_reports_absent_binaries(self) -> None:
        with mock.patch("pretty_listener.media_import.bundled_tool_path") as tool_path:
            tool_path.side_effect = (
                lambda name: None if name == "ffmpeg" else Path(f"/usr/bin/{name}")
            )

            self.assertEqual(["ffmpeg"], missing_media_tools())

    def test_build_extract_audio_command_targets_first_audio_track(self) -> None:
        with mock.patch(
            "pretty_listener.media_import.bundled_tool_path",
            return_value=Path("/bundle/bin/ffmpeg"),
        ):
            command = build_extract_audio_command(Path("input.mkv"), Path("out.wav"))

        self.assertEqual("/bundle/bin/ffmpeg", command[0])
        self.assertIn("-map", command)
        self.assertIn("0:a:0", command)
        self.assertIn("-vn", command)
        self.assertIn("-ac", command)
        self.assertIn("1", command)
        self.assertEqual("out.wav", command[-1])

    def test_extract_audio_failure_removes_temp_wav(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir) / "failed.wav"
            handle = mock.Mock()
            handle.name = str(temp_path)

            def failed_run(*args, **kwargs):  # type: ignore[no-untyped-def]
                temp_path.write_bytes(b"partial")
                return subprocess.CompletedProcess(args[0], 1, "", "no audio stream")

            with mock.patch("pretty_listener.media_import.tempfile.NamedTemporaryFile") as named_temp:
                named_temp.return_value = handle
                with self.assertRaises(RuntimeError):
                    extract_audio_to_temp_wav(Path("input.mkv"), run_fn=failed_run)

            self.assertFalse(temp_path.exists())

    def test_transcribe_media_file_creates_remote_results_and_cleans_temp_wav(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "audio.wav"
            _write_test_wav(wav_path, seconds=2.0)

            with (
                mock.patch(
                    "pretty_listener.media_import.extract_audio_to_temp_wav",
                    return_value=wav_path,
                ),
                mock.patch("pretty_listener.transcription._load_model", return_value=FakeModel()),
                mock.patch("pretty_listener.media_import.SpeakerTurnAnalyzer") as analyzer_cls,
            ):
                analyzer_cls.return_value.analyze.return_value = [
                    SpeakerTurn(
                        source="remote",
                        started_at=110.0,
                        ended_at=112.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\x00\x00" * 32_000,
                        device_name="media:calls/call.mp4",
                        speaker_voiceprint=[0.7, 0.3],
                        local_cluster_id=1,
                    )
                ]
                result = transcribe_media_file(
                    media_path="/calls/call.mp4",
                    relative_path="calls/call.mp4",
                    timeline_started_at=100.0,
                    timeline_offset_seconds=10.0,
                    model_size="small",
                    device="cpu",
                    compute_type="int8",
                )

            self.assertFalse(wav_path.exists())
            self.assertEqual([], result.warnings)
            self.assertEqual(2.0, result.duration_seconds)
            self.assertEqual(["hello world"], [row.text for row in result.results])
            self.assertEqual(["remote"], [row.source for row in result.results])
            self.assertEqual(["media:calls/call.mp4"], [row.device_name for row in result.results])
            self.assertEqual([110.1], [round(row.started_at, 1) for row in result.results])
            self.assertEqual([111.8], [round(row.ended_at, 1) for row in result.results])
            self.assertEqual([1], [row.local_cluster_id for row in result.results])
            self.assertEqual([[0.7, 0.3]], [row.speaker_voiceprint for row in result.results])

    def test_transcribe_media_file_streams_progress_and_turn_results(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "audio.wav"
            _write_test_wav(wav_path, seconds=2.0)

            with (
                mock.patch(
                    "pretty_listener.media_import.extract_audio_to_temp_wav",
                    return_value=wav_path,
                ),
                mock.patch("pretty_listener.transcription._load_model", return_value=FakeModel()),
                mock.patch("pretty_listener.media_import.SpeakerTurnAnalyzer") as analyzer_cls,
            ):
                analyzer_cls.return_value.analyze.return_value = [
                    SpeakerTurn(
                        source="remote",
                        started_at=10.0,
                        ended_at=12.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\x00\x00" * 32_000,
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                ]

                transcribe_media_file(
                    media_path="/calls/call.mp4",
                    relative_path="call.mp4",
                    timeline_started_at=10.0,
                    timeline_offset_seconds=0.0,
                    model_size="small",
                    device="cpu",
                    compute_type="int8",
                    job_id="job-1",
                    dialog_id=7,
                    file_index=1,
                    event_queue=event_queue,
                )

        events: list[object] = []
        while not event_queue.empty():
            events.append(event_queue.get_nowait())

        self.assertTrue(any(isinstance(event, ProcessingProgress) for event in events))
        self.assertTrue(any(isinstance(event, SpeakerAssignmentPlan) for event in events))
        turn_events = [
            event for event in events if isinstance(event, TranscribedTurnResult)
        ]
        self.assertEqual(1, len(turn_events))
        self.assertEqual("job-1", turn_events[0].job_id)
        self.assertEqual(7, turn_events[0].dialog_id)
        self.assertEqual("hello world", turn_events[0].result.text)

    def test_analyze_media_file_streams_assignment_plan_without_transcribing(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "audio.wav"
            _write_test_wav(wav_path, seconds=2.0)

            with (
                mock.patch(
                    "pretty_listener.media_import.extract_audio_to_temp_wav",
                    return_value=wav_path,
                ),
                mock.patch("pretty_listener.media_import.SpeakerTurnAnalyzer") as analyzer_cls,
            ):
                analyzer_cls.return_value.analyze.return_value = [
                    SpeakerTurn(
                        source="remote",
                        started_at=10.0,
                        ended_at=12.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\x00\x00" * 32_000,
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                ]

                analysis = analyze_media_file(
                    media_path="/calls/call.mp4",
                    relative_path="call.mp4",
                    timeline_started_at=10.0,
                    timeline_offset_seconds=0.0,
                    job_id="job-1",
                    dialog_id=7,
                    file_index=1,
                    event_queue=event_queue,
                    diarization_backend="legacy",
                )

                self.assertTrue(wav_path.exists())
                self.assertEqual(str(wav_path), analysis.temporary_audio_path)
                self.assertEqual(b"", analysis.turns[0].pcm_bytes)
                self.assertEqual(0.0, analysis.turns[0].audio_start_seconds)
                self.assertEqual(2.0, analysis.turns[0].audio_end_seconds)
                Path(analysis.temporary_audio_path or "").unlink(missing_ok=True)

        events: list[object] = []
        while not event_queue.empty():
            events.append(event_queue.get_nowait())

        self.assertEqual(1, len(analysis.turns))
        self.assertTrue(any(isinstance(event, ProcessingProgress) for event in events))
        self.assertTrue(any(isinstance(event, SpeakerAssignmentPlan) for event in events))

    def test_analyze_media_file_uses_community_timelines_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "audio.wav"
            _write_test_wav(wav_path, seconds=2.0)
            community_result = CommunityDiarizationResult(
                regular=(CommunitySegment(0.0, 2.0, "A"),),
                exclusive=(CommunitySegment(0.0, 2.0, "A"),),
                model_revision="community-revision",
            )
            turn = SpeakerTurn(
                source="remote",
                started_at=12.0,
                ended_at=14.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                device_name="media:call.mp3",
                local_cluster_id=1,
                diarization_backend=COMMUNITY_BACKEND,
                diarization_model_revision="community-revision",
            )
            activities = [
                SpeakerActivity(
                    started_at=12.0,
                    ended_at=14.0,
                    local_cluster_id=1,
                    is_exclusive=False,
                    backend=COMMUNITY_BACKEND,
                    model_revision="community-revision",
                ),
                SpeakerActivity(
                    started_at=12.0,
                    ended_at=14.0,
                    local_cluster_id=1,
                    is_exclusive=True,
                    backend=COMMUNITY_BACKEND,
                    model_revision="community-revision",
                ),
            ]

            with (
                mock.patch(
                    "pretty_listener.media_import.extract_audio_to_temp_wav",
                    return_value=wav_path,
                ),
                mock.patch(
                    "pretty_listener.media_import.diarize_with_community",
                    return_value=community_result,
                ) as diarize,
                mock.patch(
                    "pretty_listener.media_import.community_result_to_turns",
                    return_value=([turn], activities),
                ) as convert,
                mock.patch("pretty_listener.media_import.SpeakerTurnAnalyzer") as legacy,
            ):
                analysis = analyze_media_file(
                    media_path="/calls/call.mp3",
                    relative_path="call.mp3",
                    timeline_started_at=10.0,
                    timeline_offset_seconds=2.0,
                    diarization_backend="community",
                )

            self.assertEqual(COMMUNITY_BACKEND, analysis.diarization_backend)
            self.assertEqual("community-revision", analysis.diarization_model_revision)
            self.assertEqual([], analysis.warnings)
            self.assertEqual(activities, analysis.speaker_activities)
            self.assertEqual(str(wav_path), analysis.turns[0].audio_path)
            self.assertEqual(0.0, analysis.turns[0].audio_start_seconds)
            self.assertEqual(2.0, analysis.turns[0].audio_end_seconds)
            diarize.assert_called_once_with(wav_path)
            convert.assert_called_once()
            legacy.assert_not_called()
            Path(analysis.temporary_audio_path or "").unlink(missing_ok=True)

    def test_analyze_media_file_falls_back_to_versioned_legacy_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "audio.wav"
            _write_test_wav(wav_path, seconds=2.0)
            legacy_turn = SpeakerTurn(
                source="remote",
                started_at=5.0,
                ended_at=7.0,
                sample_rate=16_000,
                pcm_bytes=b"\x00\x00" * 32_000,
                device_name="media:call.mp3",
                local_cluster_id=3,
            )

            with (
                mock.patch.dict(
                    "pretty_listener.media_import.os.environ",
                    {"PRETTY_LISTENER_DIARIZATION_STRICT": "0"},
                ),
                mock.patch(
                    "pretty_listener.media_import.extract_audio_to_temp_wav",
                    return_value=wav_path,
                ),
                mock.patch(
                    "pretty_listener.media_import.diarize_with_community",
                    side_effect=CommunityDiarizationUnavailable("runtime missing"),
                ),
                mock.patch("pretty_listener.media_import.SpeakerTurnAnalyzer") as analyzer,
            ):
                analyzer.return_value.analyze.return_value = [legacy_turn]
                analysis = analyze_media_file(
                    media_path="/calls/call.mp3",
                    relative_path="call.mp3",
                    timeline_started_at=5.0,
                    timeline_offset_seconds=0.0,
                    diarization_backend="community",
                )

            self.assertEqual("legacy", analysis.diarization_backend)
            self.assertEqual(
                "speaker-turn-analyzer-v1",
                analysis.diarization_model_revision,
            )
            self.assertIn("runtime missing", "\n".join(analysis.warnings))
            self.assertEqual({False, True}, {row.is_exclusive for row in analysis.speaker_activities})
            self.assertTrue(all(row.backend == "legacy" for row in analysis.speaker_activities))
            analyzer.return_value.analyze.assert_called_once()
            Path(analysis.temporary_audio_path or "").unlink(missing_ok=True)

    def test_strict_community_failure_never_runs_legacy_and_is_marked_failed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "audio.wav"
            _write_test_wav(wav_path, seconds=2.0)

            with (
                mock.patch.dict(
                    "pretty_listener.media_import.os.environ",
                    {"PRETTY_LISTENER_DIARIZATION_STRICT": "1"},
                ),
                mock.patch(
                    "pretty_listener.media_import.extract_audio_to_temp_wav",
                    return_value=wav_path,
                ),
                mock.patch(
                    "pretty_listener.media_import.diarize_with_community",
                    side_effect=CommunityDiarizationUnavailable("runtime missing"),
                ),
                mock.patch("pretty_listener.media_import.SpeakerTurnAnalyzer") as analyzer,
            ):
                analysis = analyze_media_file(
                    media_path="/calls/call.mp3",
                    relative_path="call.mp3",
                    timeline_started_at=5.0,
                    timeline_offset_seconds=0.0,
                    diarization_backend="community",
                )

            self.assertEqual([], analysis.turns)
            self.assertEqual("failed", analysis.diarization_backend)
            self.assertIsNone(analysis.diarization_model_revision)
            self.assertIn("runtime missing", "\n".join(analysis.warnings))
            analyzer.assert_not_called()
            self.assertFalse(wav_path.exists())

    def test_media_import_service_uses_mocked_worker(self) -> None:
        service = MediaImportService(
            model_size="base",
            device="cpu",
            compute_type="int8",
            import_fn=fake_import,
        )
        try:
            future = service.submit(Path("/tmp/call.mp3"), Path("call.mp3"), 1.0, 2.0)
            result = future.result(timeout=3)
        finally:
            service.stop()

        self.assertEqual("base/cpu/int8", result.results[0].text)
        self.assertEqual("media:call.mp3", result.results[0].device_name)
        self.assertEqual(3.0, result.results[0].started_at)

    def test_media_import_service_submits_analysis_job(self) -> None:
        def fake_analysis(
            media_path: str,
            relative_path: str,
            timeline_started_at: float,
            timeline_offset_seconds: float,
            model_size: str,
            device: str,
            compute_type: str,
        ) -> MediaFileTranscription:
            return MediaFileTranscription(
                media_path=media_path,
                relative_path=relative_path,
                duration_seconds=0.0,
                results=[],
                warnings=[],
            )

        service = MediaImportService(import_fn=fake_analysis)
        try:
            with mock.patch(
                "pretty_listener.media_import.analyze_media_file",
                return_value=MediaFileAnalysis(
                    media_path="/tmp/call.mp3",
                    relative_path="call.mp3",
                    duration_seconds=1.0,
                    turns=[],
                    warnings=[],
                    job_id="job-1",
                ),
            ):
                future = service.submit_analysis(
                    Path("/tmp/call.mp3"),
                    Path("call.mp3"),
                    1.0,
                    0.0,
                    dialog_id=2,
                    job_id="job-1",
                    file_index=1,
                )
                result = future.result(timeout=3)
        finally:
            service.stop()

        self.assertEqual("call.mp3", result.relative_path)


def _write_test_wav(path: Path, seconds: float) -> None:
    sample_rate = 16_000
    frame_count = int(sample_rate * seconds)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * frame_count)


if __name__ == "__main__":
    unittest.main()
