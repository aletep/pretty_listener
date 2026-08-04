from __future__ import annotations

from dataclasses import dataclass, field

from .models import Source, Utterance


def alignment_for_source(source: Source) -> str:
    return "right" if source == "self" else "left"


@dataclass
class ChatTranscript:
    utterances: list[Utterance] = field(default_factory=list)

    def load(self, utterances: list[Utterance]) -> None:
        self.utterances = sorted(utterances, key=lambda item: (item.started_at, item.id))

    def append(self, utterance: Utterance) -> None:
        self.utterances.append(utterance)
        self.utterances.sort(key=lambda item: (item.started_at, item.id))

    def alignment_for(self, utterance: Utterance) -> str:
        return alignment_for_source(utterance.source)

