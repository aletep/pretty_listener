from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pretty_listener.community_diarization import (
    COMMUNITY_BACKEND,
    CommunityDiarizationResult,
    CommunityDiarizationUnavailable,
    CommunityRuntime,
    CommunitySegment,
    _CommunityWorkerClient,
    _result_from_payload,
    community_result_to_turns,
    resolve_community_runtime,
)
from pretty_listener.config import SAMPLE_RATE


class CommunityDiarizationPayloadTest(unittest.TestCase):
    def test_payload_is_sorted_sanitized_and_keeps_worker_metadata(self) -> None:
        result = _result_from_payload(
            {
                "regular": [
                    {"start": 2.0, "end": 3.0, "speaker": "B"},
                    {"start": 0.0, "end": 1.5, "speaker": "A"},
                    {"start": -1.0, "end": 1.0, "speaker": "bad-negative"},
                    {"start": 4.0, "end": 4.0, "speaker": "bad-empty"},
                    {"start": "nan", "end": 5.0, "speaker": "bad-nan"},
                    "not-a-segment",
                ],
                "exclusive": [
                    {"start": 1.5, "end": 3.0, "speaker": "B"},
                    {"start": 0.0, "end": 1.5, "speaker": "A"},
                ],
                "speaker_embeddings": {
                    "A": [0.1, 0.2],
                    "bad": [1.0, float("nan")],
                    "wrong-type": "1,2",
                },
                "model_revision": "worker-revision",
            },
            "pinned-revision",
        )

        self.assertEqual(
            (
                CommunitySegment(0.0, 1.5, "A"),
                CommunitySegment(2.0, 3.0, "B"),
            ),
            result.regular,
        )
        self.assertEqual(
            (
                CommunitySegment(0.0, 1.5, "A"),
                CommunitySegment(1.5, 3.0, "B"),
            ),
            result.exclusive,
        )
        self.assertEqual({"A": (0.1, 0.2)}, result.speaker_embeddings)
        self.assertEqual("worker-revision", result.model_revision)

    def test_empty_timelines_are_a_valid_silence_result(self) -> None:
        result = _result_from_payload(
            {"ok": True, "regular": [], "exclusive": []},
            "pinned-revision",
        )

        self.assertEqual((), result.regular)
        self.assertEqual((), result.exclusive)
        self.assertEqual("pinned-revision", result.model_revision)

    def test_regular_timeline_without_exclusive_timeline_is_rejected(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "no exclusive"):
            _result_from_payload(
                {
                    "regular": [
                        {"start": 0.0, "end": 1.0, "speaker": "A"}
                    ],
                    "exclusive": [],
                },
                "pinned-revision",
            )


class CommunityDiarizationConverterTest(unittest.TestCase):
    def test_converter_preserves_overlap_and_authoritative_exclusive_boundaries(
        self,
    ) -> None:
        result = CommunityDiarizationResult(
            regular=(
                CommunitySegment(0.0, 2.0, "A"),
                CommunitySegment(1.0, 3.0, "B"),
                CommunitySegment(3.5, 5.5, "B"),
            ),
            exclusive=(
                CommunitySegment(1.5, 4.0, "B"),
                CommunitySegment(0.0, 1.5, "A"),
            ),
            model_revision="revision-1",
        )
        pcm_bytes = b"\x00\x00" * (SAMPLE_RATE * 5)
        profiles = {
            "A": ([1.0, 0.0], [0.0, 1.0], 2, 2.0),
            "B": (None, None, 0, 0.0),
        }

        with mock.patch(
            "pretty_listener.community_diarization._speaker_profiles",
            return_value=profiles,
        ) as profile_builder:
            turns, activities = community_result_to_turns(
                result,
                pcm_bytes=pcm_bytes,
                timeline_origin=100.0,
                device_name="media:call.wav",
            )

        self.assertEqual(
            [(100.0, 101.5, 1), (101.5, 104.0, 2)],
            [
                (turn.started_at, turn.ended_at, turn.local_cluster_id)
                for turn in turns
            ],
        )
        self.assertTrue(all(turn.diarization_backend == COMMUNITY_BACKEND for turn in turns))
        self.assertTrue(all(turn.diarization_model_revision == "revision-1" for turn in turns))
        self.assertEqual([True, False], [turn.is_confident_voiceprint for turn in turns])
        self.assertEqual([2, 0], [turn.voiceprint_window_count for turn in turns])
        self.assertEqual(
            [(100.0, 102.0, 1), (101.0, 103.0, 2), (103.5, 105.0, 2)],
            [
                (row.started_at, row.ended_at, row.local_cluster_id)
                for row in activities
                if not row.is_exclusive
            ],
        )
        self.assertEqual(
            [(100.0, 101.5, 1), (101.5, 104.0, 2)],
            [
                (row.started_at, row.ended_at, row.local_cluster_id)
                for row in activities
                if row.is_exclusive
            ],
        )
        clean_regions = profile_builder.call_args.args[1]
        self.assertEqual([(0.0, 1.0)], clean_regions["A"])
        self.assertEqual([(2.0, 3.0), (3.5, 5.0)], clean_regions["B"])

    def test_vectorless_speakers_keep_local_cluster_identity(self) -> None:
        result = CommunityDiarizationResult(
            regular=(CommunitySegment(0.0, 1.0, "speaker"),),
            exclusive=(CommunitySegment(0.0, 1.0, "speaker"),),
        )
        with mock.patch(
            "pretty_listener.community_diarization._speaker_profiles",
            return_value={"speaker": (None, None, 0, 1.0)},
        ):
            turns, activities = community_result_to_turns(
                result,
                pcm_bytes=b"\x00\x00" * SAMPLE_RATE,
                timeline_origin=7.0,
                device_name="media:silent.wav",
            )

        self.assertEqual(1, turns[0].local_cluster_id)
        self.assertIsNone(turns[0].speaker_voiceprint)
        self.assertIsNone(turns[0].clustering_voiceprint)
        self.assertEqual({1}, {row.local_cluster_id for row in activities})


class CommunityRuntimeTest(unittest.TestCase):
    def test_missing_managed_runtime_has_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                mock.patch.dict(
                    "pretty_listener.community_diarization.os.environ",
                    {},
                    clear=True,
                ),
                mock.patch(
                    "pretty_listener.community_diarization.community_install_root",
                    return_value=Path(temp_dir) / "missing-install",
                ),
                mock.patch(
                    "pretty_listener.community_diarization.importlib.util.find_spec",
                    return_value=None,
                ),
            ):
                with self.assertRaisesRegex(
                    CommunityDiarizationUnavailable,
                    "--install-community-diarization",
                ):
                    resolve_community_runtime()

    def test_client_sends_resolved_audio_path_and_parses_matching_response(
        self,
    ) -> None:
        runtime = CommunityRuntime(
            python=Path("/runtime/python"),
            model_path=Path("/models/community"),
            worker_script=Path("/app/community_worker.py"),
            revision="revision-1",
        )
        client = _CommunityWorkerClient(runtime)
        stdin = io.StringIO()
        client._process = SimpleNamespace(stdin=stdin)  # type: ignore[assignment]
        payload = {
            "request_id": 1,
            "ok": True,
            "regular": [{"start": 0.0, "end": 1.0, "speaker": "A"}],
            "exclusive": [{"start": 0.0, "end": 1.0, "speaker": "A"}],
        }
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            mock.patch.object(client, "_ensure_started"),
            mock.patch.object(client, "_read_payload", return_value=payload),
        ):
            audio_path = Path(temp_dir) / "audio.wav"
            result = client.diarize(audio_path)

        request = json.loads(stdin.getvalue())
        self.assertEqual(1, request["request_id"])
        self.assertEqual(str(audio_path.resolve()), request["audio_path"])
        self.assertEqual("revision-1", result.model_revision)

    def test_out_of_order_worker_response_invalidates_client(self) -> None:
        runtime = CommunityRuntime(
            python=Path("/runtime/python"),
            model_path=Path("/models/community"),
            worker_script=Path("/app/community_worker.py"),
        )
        client = _CommunityWorkerClient(runtime)
        client._process = SimpleNamespace(stdin=io.StringIO())  # type: ignore[assignment]
        with (
            mock.patch.object(client, "_ensure_started"),
            mock.patch.object(
                client,
                "_read_payload",
                return_value={"request_id": 999, "ok": True},
            ),
            mock.patch.object(client, "close") as close,
        ):
            with self.assertRaisesRegex(
                CommunityDiarizationUnavailable,
                "out-of-order",
            ):
                client.diarize(Path("audio.wav"))

        close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
