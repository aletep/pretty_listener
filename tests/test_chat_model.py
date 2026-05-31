from __future__ import annotations

import unittest

from pretty_listener.chat_model import ChatTranscript, alignment_for_source
from pretty_listener.models import Utterance


class ChatModelTest(unittest.TestCase):
    def test_alignment_matches_source(self) -> None:
        self.assertEqual("right", alignment_for_source("self"))
        self.assertEqual("left", alignment_for_source("remote"))

    def test_append_orders_without_blocking_ui_dependencies(self) -> None:
        transcript = ChatTranscript()
        transcript.append(
            Utterance(2, "self", 2.0, 3.0, 4.0, "en", 0.9, "second", 1000)
        )
        transcript.append(
            Utterance(1, "remote", 1.0, 2.0, 3.0, "ru", 0.8, "first", 1000)
        )

        self.assertEqual(["first", "second"], [item.text for item in transcript.utterances])
        self.assertEqual("left", transcript.alignment_for(transcript.utterances[0]))
        self.assertEqual("right", transcript.alignment_for(transcript.utterances[1]))


if __name__ == "__main__":
    unittest.main()

