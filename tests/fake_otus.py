"""``otus`` with stub backends, for GUI tests that start it as a subprocess (P4-03).

Transcripts hold the sentinel. While the file named by ``FAKE_OTUS_HOLD`` exists, the
diarize stage waits, so a test can cancel a run part-way.
"""

import os
import time
from pathlib import Path

from otus.backends import registry
from otus.backends.registry import BackendKind
from otus.backends.stubs import (
    StubAudioLoader,
    StubDiarizer,
    StubNERDetector,
    StubTranscriber,
)
from otus.cli import app

SENTINEL = "SENTINEL_PHI_7f3a"


class HoldingDiarizer(StubDiarizer):
    def diarize(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        hold = os.environ.get("FAKE_OTUS_HOLD")
        while hold and Path(hold).exists():
            time.sleep(0.05)
        return super().diarize(*args, **kwargs)


registry.register(BackendKind.AUDIO_LOADER, "default", lambda _: StubAudioLoader())
registry.register(BackendKind.DIARIZER, "stub", lambda _: HoldingDiarizer())
registry.register(
    BackendKind.TRANSCRIBER, "stub", lambda _: StubTranscriber(text=f"my aunt {SENTINEL} here")
)
registry.register(BackendKind.NER, "stub", lambda _: StubNERDetector({SENTINEL: "first_name"}))

app(prog_name="otus")
