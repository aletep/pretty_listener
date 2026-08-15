from __future__ import annotations

import json
import math
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from pretty_listener.media_import import (
    AudioExtractionPlan,
    AudioStreamInfo,
    analyze_media_file,
    analyze_channel_independence_from_pcm,
    build_extract_audio_command,
    extract_planned_audio_to_temp_wavs,
    plan_audio_extractions,
    probe_media_audio_streams,
    probe_stereo_channel_independence,
)


class MediaAudioProbeTest(unittest.TestCase):
    def test_probe_parses_multiple_audio_streams_and_optional_metadata(self) -> None:
        payload = {
            "streams": [
                {
                    "index": 1,
                    "codec_name": "aac",
                    "channels": 2,
                    "channel_layout": "stereo",
                    "disposition": {"default": 1},
                    "tags": {
                        "language": "rus",
                        "title": "Participants",
                    },
                },
                {
                    "index": 4,
                    "codec_name": "opus",
                    "channels": 1,
                    "channel_layout": "mono",
                    "disposition": {"default": 0},
                    "tags": {"title": "System audio"},
                },
            ]
        }

        def successful_run(command, **kwargs):  # type: ignore[no-untyped-def]
            self.assertIn("-select_streams", command)
            self.assertEqual("a", command[command.index("-select_streams") + 1])
            self.assertIn("json", command)
            self.assertFalse(kwargs["check"])
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(payload),
                stderr="",
            )

        with mock.patch(
            "pretty_listener.media_import.bundled_tool_path",
            return_value=Path("/bundle/bin/ffprobe"),
        ):
            streams = probe_media_audio_streams(
                Path("meeting.mp4"),
                run_fn=successful_run,
            )

        self.assertEqual(2, len(streams))
        self.assertEqual(
            AudioStreamInfo(
                stream_index=1,
                audio_ordinal=0,
                codec_name="aac",
                channels=2,
                channel_layout="stereo",
                language="rus",
                title="Participants",
                is_default=True,
            ),
            streams[0],
        )
        self.assertEqual(4, streams[1].stream_index)
        self.assertEqual(1, streams[1].audio_ordinal)
        self.assertEqual("opus", streams[1].codec_name)
        self.assertEqual(1, streams[1].channels)
        self.assertIsNone(streams[1].language)
        self.assertEqual("System audio", streams[1].title)
        self.assertFalse(streams[1].is_default)

    def test_probe_tolerates_missing_optional_ffprobe_fields(self) -> None:
        completed = subprocess.CompletedProcess(
            ["ffprobe"],
            0,
            stdout=json.dumps({"streams": [{"index": 7, "channels": 1}]}),
            stderr="",
        )

        streams = probe_media_audio_streams(
            Path("recording.mka"),
            run_fn=lambda *args, **kwargs: completed,
        )

        self.assertEqual(1, len(streams))
        self.assertEqual(7, streams[0].stream_index)
        self.assertEqual(0, streams[0].audio_ordinal)
        self.assertEqual(1, streams[0].channels)
        self.assertIsNone(streams[0].codec_name)
        self.assertIsNone(streams[0].channel_layout)
        self.assertIsNone(streams[0].language)
        self.assertIsNone(streams[0].title)
        self.assertFalse(streams[0].is_default)

    def test_probe_failure_or_malformed_json_returns_no_streams(self) -> None:
        cases = (
            subprocess.CompletedProcess(["ffprobe"], 1, stdout="", stderr="bad"),
            subprocess.CompletedProcess(["ffprobe"], 0, stdout="not json", stderr=""),
            subprocess.CompletedProcess(["ffprobe"], 0, stdout="{}", stderr=""),
            subprocess.CompletedProcess(
                ["ffprobe"],
                0,
                stdout=json.dumps({"streams": "invalid"}),
                stderr="",
            ),
        )

        for completed in cases:
            with self.subTest(returncode=completed.returncode, stdout=completed.stdout):
                self.assertEqual(
                    [],
                    probe_media_audio_streams(
                        Path("recording.mp4"),
                        run_fn=lambda *args, _result=completed, **kwargs: _result,
                    ),
                )

    def test_probe_parses_string_default_disposition_without_truthiness_bug(self) -> None:
        completed = subprocess.CompletedProcess(
            ["ffprobe"],
            0,
            stdout=json.dumps(
                {
                    "streams": [
                        {
                            "index": 1,
                            "channels": 1,
                            "disposition": {"default": "0"},
                        },
                        {
                            "index": 2,
                            "channels": 1,
                            "disposition": {"default": "1"},
                        },
                    ]
                }
            ),
            stderr="",
        )

        streams = probe_media_audio_streams(
            Path("recording.mp4"),
            run_fn=lambda *args, **kwargs: completed,
        )

        self.assertEqual([False, True], [stream.is_default for stream in streams])

    def test_probe_runner_exception_is_a_safe_no_streams_result(self) -> None:
        def failed_run(*args, **kwargs):  # type: ignore[no-untyped-def]
            raise OSError("ffprobe unavailable")

        self.assertEqual(
            [],
            probe_media_audio_streams(Path("recording.mp4"), run_fn=failed_run),
        )


class MediaAudioExtractionCommandTest(unittest.TestCase):
    def test_legacy_command_still_targets_first_audio_stream_and_downmixes(self) -> None:
        with mock.patch(
            "pretty_listener.media_import.bundled_tool_path",
            return_value=Path("/bundle/bin/ffmpeg"),
        ):
            command = build_extract_audio_command(
                Path("input.mp4"),
                Path("output.wav"),
            )

        self.assertEqual("/bundle/bin/ffmpeg", command[0])
        self.assertEqual("0:a:0", command[command.index("-map") + 1])
        self.assertEqual("1", command[command.index("-ac") + 1])
        self.assertEqual("16000", command[command.index("-ar") + 1])
        self.assertEqual("s16", command[command.index("-sample_fmt") + 1])

    def test_command_can_target_audio_ordinal_without_absolute_stream_index(self) -> None:
        command = build_extract_audio_command(
            Path("input.mkv"),
            Path("output.wav"),
            audio_ordinal=2,
        )

        self.assertEqual("0:a:2", command[command.index("-map") + 1])

    def test_command_prefers_absolute_ffprobe_index_and_extracts_one_channel(self) -> None:
        command = build_extract_audio_command(
            Path("input.mp4"),
            Path("right.wav"),
            stream_index=4,
            audio_ordinal=1,
            channel_index=1,
        )

        self.assertEqual("0:4", command[command.index("-map") + 1])
        filter_flags = [flag for flag in ("-af", "-filter:a") if flag in command]
        self.assertEqual(1, len(filter_flags))
        audio_filter = command[command.index(filter_flags[0]) + 1]
        self.assertIn("pan=mono", audio_filter)
        self.assertIn("c0=c1", audio_filter)
        self.assertEqual("1", command[command.index("-ac") + 1])

    def test_negative_selectors_are_rejected_before_running_ffmpeg(self) -> None:
        with self.assertRaises(ValueError):
            build_extract_audio_command(
                Path("input.mp4"),
                Path("output.wav"),
                audio_ordinal=-1,
            )
        with self.assertRaises(ValueError):
            build_extract_audio_command(
                Path("input.mp4"),
                Path("output.wav"),
                stream_index=-1,
            )
        with self.assertRaises(ValueError):
            build_extract_audio_command(
                Path("input.mp4"),
                Path("output.wav"),
                channel_index=-1,
            )


class AtomicAudioExtractionFallbackTest(unittest.TestCase):
    def test_successful_multi_source_plan_returns_every_extracted_wav(self) -> None:
        calls: list[list[str]] = []

        def successful_run(command, **kwargs):  # type: ignore[no-untyped-def]
            calls.append(command)
            Path(command[-1]).write_bytes(b"RIFF-success")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        plans = [
            AudioExtractionPlan(
                stream_index=1,
                audio_ordinal=0,
                channel_index=0,
                label="left",
                reason="independent_stereo",
            ),
            AudioExtractionPlan(
                stream_index=1,
                audio_ordinal=0,
                channel_index=1,
                label="right",
                reason="independent_stereo",
            ),
        ]

        paths = extract_planned_audio_to_temp_wavs(
            Path("meeting.mp4"),
            plans,
            run_fn=successful_run,
        )
        try:
            self.assertEqual(2, len(paths))
            self.assertTrue(all(path.is_file() for path in paths))
            self.assertEqual(["0:1", "0:1"], [_mapped_source(call) for call in calls])
            self.assertIn("c0=c0", calls[0][calls[0].index("-af") + 1])
            self.assertIn("c0=c1", calls[1][calls[1].index("-af") + 1])
        finally:
            for path in paths:
                path.unlink(missing_ok=True)

    def test_one_failed_candidate_discards_all_candidates_and_retries_legacy(self) -> None:
        calls: list[list[str]] = []
        output_paths: list[Path] = []

        def fail_second_candidate(command, **kwargs):  # type: ignore[no-untyped-def]
            calls.append(command)
            output = Path(command[-1])
            output_paths.append(output)
            output.write_bytes(b"partial")
            if len(calls) == 2:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    stdout="",
                    stderr="selected channel failed",
                )
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        plans = [
            AudioExtractionPlan(1, 0, 0, "left", "independent_stereo"),
            AudioExtractionPlan(1, 0, 1, "right", "independent_stereo"),
        ]

        paths = extract_planned_audio_to_temp_wavs(
            Path("meeting.mp4"),
            plans,
            run_fn=fail_second_candidate,
        )
        try:
            self.assertEqual(3, len(calls))
            self.assertEqual(["0:1", "0:1", "0:a:0"], [_mapped_source(call) for call in calls])
            self.assertEqual(1, len(paths))
            self.assertEqual(output_paths[2], paths[0])
            self.assertTrue(paths[0].exists())
            self.assertFalse(output_paths[0].exists())
            self.assertFalse(output_paths[1].exists())
            self.assertNotIn("-af", calls[2])
        finally:
            for path in output_paths:
                path.unlink(missing_ok=True)

    def test_empty_plan_uses_legacy_first_audio_mix_once(self) -> None:
        calls: list[list[str]] = []

        def successful_run(command, **kwargs):  # type: ignore[no-untyped-def]
            calls.append(command)
            Path(command[-1]).write_bytes(b"RIFF-legacy")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        paths = extract_planned_audio_to_temp_wavs(
            Path("meeting.mp4"),
            [],
            run_fn=successful_run,
        )
        try:
            self.assertEqual(1, len(calls))
            self.assertEqual("0:a:0", _mapped_source(calls[0]))
            self.assertEqual(1, len(paths))
        finally:
            for path in paths:
                path.unlink(missing_ok=True)

    def test_failed_legacy_retry_propagates_and_leaves_no_temp_files(self) -> None:
        output_paths: list[Path] = []

        def always_fail(command, **kwargs):  # type: ignore[no-untyped-def]
            output = Path(command[-1])
            output_paths.append(output)
            output.write_bytes(b"partial")
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="bad")

        with self.assertRaisesRegex(RuntimeError, "bad"):
            extract_planned_audio_to_temp_wavs(
                Path("meeting.mp4"),
                [AudioExtractionPlan(1, 0, 0, "left", "independent_stereo")],
                run_fn=always_fail,
            )

        self.assertEqual(2, len(output_paths))
        self.assertTrue(all(not path.exists() for path in output_paths))

    def test_media_analysis_passes_selected_stream_and_channel_to_extractor(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "selected.wav"
            _write_mono_wav(wav_path)
            plan = AudioExtractionPlan(
                stream_index=4,
                audio_ordinal=1,
                channel_index=0,
                label="Participants / left",
                reason="independent_stereo",
            )
            with (
                mock.patch(
                    "pretty_listener.media_import.extract_audio_to_temp_wav",
                    return_value=wav_path,
                ) as extract,
                mock.patch(
                    "pretty_listener.media_import.SpeakerTurnAnalyzer"
                ) as analyzer,
            ):
                analyzer.return_value.analyze.return_value = []
                analysis = analyze_media_file(
                    media_path="/calls/meeting.mp4",
                    relative_path="meeting.mp4",
                    timeline_started_at=10.0,
                    timeline_offset_seconds=0.0,
                    diarization_backend="legacy",
                    audio_plan=plan,
                )

            extract.assert_called_once_with(
                Path("/calls/meeting.mp4"),
                stream_index=4,
                audio_ordinal=1,
                channel_index=0,
            )
            self.assertEqual([], analysis.warnings)
            self.assertFalse(wav_path.exists())

    def test_media_analysis_selected_source_failure_is_fail_closed(self) -> None:
        plan = AudioExtractionPlan(
            stream_index=4,
            audio_ordinal=1,
            channel_index=1,
            label="Participants / right",
            reason="independent_stereo",
        )
        with (
            mock.patch(
                "pretty_listener.media_import.extract_audio_to_temp_wav",
                side_effect=RuntimeError("channel decode failed"),
            ) as extract,
            mock.patch(
                "pretty_listener.media_import.SpeakerTurnAnalyzer"
            ) as analyzer,
        ):
            analysis = analyze_media_file(
                media_path="/calls/meeting.mp4",
                relative_path="meeting.mp4",
                timeline_started_at=10.0,
                timeline_offset_seconds=0.0,
                diarization_backend="legacy",
                audio_plan=plan,
            )

        extract.assert_called_once_with(
            Path("/calls/meeting.mp4"),
            stream_index=4,
            audio_ordinal=1,
            channel_index=1,
        )
        analyzer.assert_not_called()
        self.assertEqual([], analysis.turns)
        self.assertEqual("failed", analysis.diarization_backend)
        warning = "\n".join(analysis.warnings)
        self.assertIn("channel decode failed", warning)


class ChannelIndependenceTest(unittest.TestCase):
    def test_stereo_probe_extracts_bounded_raw_sample_by_absolute_index(self) -> None:
        sample_rate = 8_000
        frames: list[tuple[int, int]] = []
        for index in range(sample_rate):
            sample = int(
                10_000 * math.sin(2.0 * math.pi * 211.0 * index / sample_rate)
            )
            frames.append((sample, 0) if index < sample_rate // 2 else (0, sample))
        pcm = _pack_stereo_frames(frames)
        calls: list[list[str]] = []

        def successful_run(command, **kwargs):  # type: ignore[no-untyped-def]
            calls.append(command)
            self.assertNotIn("text", kwargs)
            return subprocess.CompletedProcess(command, 0, stdout=pcm, stderr=b"")

        stream = _stream(
            stream_index=5,
            audio_ordinal=1,
            channels=2,
            channel_layout="stereo",
        )

        self.assertTrue(
            probe_stereo_channel_independence(
                Path("meeting.mp4"),
                stream,
                run_fn=successful_run,
                sample_seconds=12.0,
                sample_rate=sample_rate,
            )
        )
        self.assertEqual(1, len(calls))
        command = calls[0]
        self.assertEqual("0:5", _mapped_source(command))
        self.assertEqual("12.000", command[command.index("-t") + 1])
        self.assertEqual("2", command[command.index("-ac") + 1])
        self.assertEqual("8000", command[command.index("-ar") + 1])
        self.assertEqual("s16le", command[command.index("-f") + 1])
        self.assertEqual("pipe:1", command[-1])

    def test_stereo_probe_failure_is_conservative(self) -> None:
        stereo = _stream(
            stream_index=1,
            audio_ordinal=0,
            channels=2,
            channel_layout="stereo",
        )
        failed = subprocess.CompletedProcess(
            ["ffmpeg"],
            1,
            stdout=b"",
            stderr=b"decode error",
        )

        self.assertFalse(
            probe_stereo_channel_independence(
                Path("meeting.mp4"),
                stereo,
                run_fn=lambda *args, **kwargs: failed,
            )
        )

    def test_non_stereo_stream_is_never_probed_or_split(self) -> None:
        mono = _stream(stream_index=1, audio_ordinal=0, channels=1)
        runner = mock.Mock(side_effect=AssertionError("must not run ffmpeg"))

        self.assertFalse(
            probe_stereo_channel_independence(
                Path("meeting.mp4"),
                mono,
                run_fn=runner,
            )
        )
        runner.assert_not_called()

    def test_identical_stereo_channels_are_not_independent(self) -> None:
        pcm = _stereo_sine_pcm(220.0, 220.0)

        self.assertFalse(analyze_channel_independence_from_pcm(pcm))

    def test_near_identical_gain_scaled_channels_are_not_independent(self) -> None:
        sample_rate = 16_000
        frames: list[tuple[int, int]] = []
        for index in range(sample_rate):
            left = int(10_000 * math.sin(2.0 * math.pi * 223.0 * index / sample_rate))
            # Encoding and microphone gain differences must not turn a duplicated
            # stereo mix into two purported speakers.
            right = int(left * 0.91) + ((index % 7) - 3)
            frames.append((left, right))

        self.assertFalse(
            analyze_channel_independence_from_pcm(_pack_stereo_frames(frames))
        )

    def test_clearly_distinct_stereo_channels_are_independent(self) -> None:
        # The conservative policy is looking for hard-panned speech, not merely
        # two different frequencies in an ordinary stereo ambience mix.
        sample_rate = 16_000
        frames: list[tuple[int, int]] = []
        for index in range(sample_rate):
            sample = int(
                10_000 * math.sin(2.0 * math.pi * 211.0 * index / sample_rate)
            )
            frames.append((sample, 0) if index < sample_rate // 2 else (0, sample))

        self.assertTrue(
            analyze_channel_independence_from_pcm(_pack_stereo_frames(frames))
        )

    def test_silence_is_not_treated_as_an_independent_channel(self) -> None:
        sample_rate = 16_000
        frames = [
            (
                int(9_000 * math.sin(2.0 * math.pi * 220.0 * index / sample_rate)),
                0,
            )
            for index in range(sample_rate)
        ]

        self.assertFalse(
            analyze_channel_independence_from_pcm(_pack_stereo_frames(frames))
        )

    def test_invalid_or_too_short_pcm_is_not_independent(self) -> None:
        self.assertFalse(analyze_channel_independence_from_pcm(b""))
        self.assertFalse(analyze_channel_independence_from_pcm(b"\x00\x00\x00"))


class AudioExtractionPlanningTest(unittest.TestCase):
    def test_single_mono_stream_produces_one_unsplit_plan(self) -> None:
        stream = _stream(stream_index=2, audio_ordinal=0, channels=1, is_default=True)

        plans = plan_audio_extractions([stream])

        self.assertEqual(1, len(plans))
        self.assertEqual(2, plans[0].stream_index)
        self.assertEqual(0, plans[0].audio_ordinal)
        self.assertIsNone(plans[0].channel_index)

    def test_default_policy_uses_only_default_stream_from_multiple_tracks(self) -> None:
        streams = [
            _stream(stream_index=1, audio_ordinal=0, channels=1),
            _stream(
                stream_index=3,
                audio_ordinal=1,
                channels=1,
                is_default=True,
                title="Meeting microphones",
            ),
            _stream(stream_index=5, audio_ordinal=2, channels=1),
        ]

        plans = plan_audio_extractions(streams)

        self.assertEqual(1, len(plans))
        self.assertEqual(3, plans[0].stream_index)
        self.assertEqual(1, plans[0].audio_ordinal)

    def test_first_audio_ordinal_is_used_when_no_stream_is_default(self) -> None:
        streams = [
            _stream(stream_index=2, audio_ordinal=0, channels=1),
            _stream(stream_index=6, audio_ordinal=1, channels=1),
        ]

        plans = plan_audio_extractions(streams)

        self.assertEqual([(2, 0)], [(plan.stream_index, plan.audio_ordinal) for plan in plans])

    def test_include_all_streams_preserves_each_mono_track(self) -> None:
        streams = [
            _stream(stream_index=1, audio_ordinal=0, channels=1, is_default=True),
            _stream(stream_index=4, audio_ordinal=1, channels=1, title="Guest mic"),
        ]

        plans = plan_audio_extractions(streams, include_all_streams=True)

        self.assertEqual(
            [(1, 0, None), (4, 1, None)],
            [
                (plan.stream_index, plan.audio_ordinal, plan.channel_index)
                for plan in plans
            ],
        )

    def test_independent_stereo_stream_is_split_into_left_and_right(self) -> None:
        stereo = _stream(
            stream_index=1,
            audio_ordinal=0,
            channels=2,
            is_default=True,
            channel_layout="stereo",
        )
        probes: list[AudioStreamInfo] = []

        def independent(stream: AudioStreamInfo) -> bool:
            probes.append(stream)
            return True

        plans = plan_audio_extractions([stereo], stereo_probe_fn=independent)

        self.assertEqual([stereo], probes)
        self.assertEqual([0, 1], [plan.channel_index for plan in plans])
        self.assertEqual([1, 1], [plan.stream_index for plan in plans])

    def test_duplicate_stereo_stream_remains_one_downmixed_source(self) -> None:
        stereo = _stream(
            stream_index=1,
            audio_ordinal=0,
            channels=2,
            is_default=True,
            channel_layout="stereo",
        )

        plans = plan_audio_extractions(
            [stereo],
            stereo_probe_fn=lambda stream: False,
        )

        self.assertEqual(1, len(plans))
        self.assertIsNone(plans[0].channel_index)

    def test_stereo_is_not_split_when_independence_was_not_measured(self) -> None:
        stereo = _stream(
            stream_index=1,
            audio_ordinal=0,
            channels=2,
            is_default=True,
            channel_layout="stereo",
        )

        plans = plan_audio_extractions([stereo])

        self.assertEqual(1, len(plans))
        self.assertIsNone(plans[0].channel_index)

    def test_empty_probe_result_produces_explicit_legacy_fallback_plan(self) -> None:
        plans = plan_audio_extractions([])

        self.assertEqual(1, len(plans))
        self.assertIsNone(plans[0].stream_index)
        self.assertEqual(0, plans[0].audio_ordinal)
        self.assertIsNone(plans[0].channel_index)

    def test_plan_fields_are_stable_enough_for_extraction_and_diagnostics(self) -> None:
        plan = AudioExtractionPlan(
            stream_index=3,
            audio_ordinal=1,
            channel_index=0,
            label="Participants / left",
            reason="independent stereo channel",
        )

        self.assertEqual(3, plan.stream_index)
        self.assertEqual(1, plan.audio_ordinal)
        self.assertEqual(0, plan.channel_index)
        self.assertIn("left", plan.label.lower())
        self.assertTrue(plan.reason)


def _stream(
    *,
    stream_index: int,
    audio_ordinal: int,
    channels: int,
    channel_layout: str | None = None,
    title: str | None = None,
    is_default: bool = False,
) -> AudioStreamInfo:
    return AudioStreamInfo(
        stream_index=stream_index,
        audio_ordinal=audio_ordinal,
        codec_name="aac",
        channels=channels,
        channel_layout=channel_layout,
        language=None,
        title=title,
        is_default=is_default,
    )


def _stereo_sine_pcm(
    left_frequency: float,
    right_frequency: float,
    *,
    sample_rate: int = 16_000,
    seconds: float = 1.0,
) -> bytes:
    frames = [
        (
            int(10_000 * math.sin(2.0 * math.pi * left_frequency * index / sample_rate)),
            int(10_000 * math.sin(2.0 * math.pi * right_frequency * index / sample_rate)),
        )
        for index in range(int(sample_rate * seconds))
    ]
    return _pack_stereo_frames(frames)


def _pack_stereo_frames(frames: list[tuple[int, int]]) -> bytes:
    return b"".join(struct.pack("<hh", left, right) for left, right in frames)


def _write_mono_wav(path: Path, *, sample_rate: int = 16_000) -> None:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * sample_rate)


def _mapped_source(command: list[str]) -> str:
    return command[command.index("-map") + 1]


if __name__ == "__main__":
    unittest.main()
