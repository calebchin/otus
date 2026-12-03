"""P4-00: review actions, the review file, reviewed rendering and exports."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import SENTINEL, StubJob

from otus.backends import registry
from otus.backends.registry import BackendKind
from otus.backends.stubs import StubAudioLoader, StubNERDetector, StubTranscriber
from otus.config import PROVISIONAL_ENTITY_TYPES, JobConfig, Stage, load_config
from otus.models import (
    AuditAction,
    DetectorSource,
    RedactionLayer,
    RedactionSpan,
    ReviewState,
    Segment,
    SpanStatus,
    Transcript,
    TranscriptMode,
    TranscriptRef,
    Word,
)
from otus.review import (
    ReviewError,
    add_manual,
    decide,
    decide_tag,
    open_review,
    reopen,
    restart_review,
    retype,
    save_review,
    sign_off,
)
from otus.runner import run_job
from otus.stages.deid import render_clean, render_reviewed_clean
from otus.store import ArtifactStore, canonical_text

TYPES = list(PROVISIONAL_ENTITY_TYPES)
NOW = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
ME = "rev1"


def _transcript(*lines: str) -> Transcript:
    segments, t = [], 0.0
    for text in lines:
        words = []
        for token in text.split(" "):
            words.append(Word(text=token, start=t, end=t + 0.2, speaker="SPEAKER_01"))
            t += 0.3
        segments.append(
            Segment(
                speaker="SPEAKER_01",
                start=words[0].start,
                end=words[-1].end,
                text=text,
                words=words,
            )
        )
        t += 1.0
    return Transcript(file_id="f1", mode=TranscriptMode.VERBATIM, segments=segments)


TRANSCRIPT = _transcript("Maria lived in Millbrook.", "Maria met Ruiz at Lakeview.")
TEXT = canonical_text(TRANSCRIPT)


def _span(span_id: str, surface: str, entity_type: str, tag: str, nth: int = 0) -> RedactionSpan:
    start = [m.start() for m in re.finditer(surface, TEXT)][nth]
    return RedactionSpan(
        id=span_id,
        start=start,
        end=start + len(surface),
        entity_type=entity_type,
        tag=tag,
        confidence=0.9,
        sources=[DetectorSource.NER, DetectorSource.LLM],
    )


def _layer() -> RedactionLayer:
    return RedactionLayer(
        transcript=TranscriptRef(file_id="f1", mode=TranscriptMode.VERBATIM),
        spans=[
            _span("s1", "Maria", "PERSON", "[PERSON_1]"),
            _span("s2", "Millbrook", "LOCATION", "[LOCATION_1]"),
            _span("s3", "Maria", "PERSON", "[PERSON_1]", nth=1),
            _span("s4", "Ruiz", "PERSON", "[PERSON_2]"),
        ],
    )


def _statuses(layer: RedactionLayer) -> dict[str, SpanStatus]:
    return {s.id: s.status for s in layer.spans}


# --- actions -------------------------------------------------------------------------------


def test_decide_changes_only_targeted_spans_and_audits_each() -> None:
    layer = decide(_layer(), ["s1", "s2"], SpanStatus.APPROVED, ME, NOW)
    assert _statuses(layer) == {
        "s1": SpanStatus.APPROVED,
        "s2": SpanStatus.APPROVED,
        "s3": SpanStatus.PROPOSED,
        "s4": SpanStatus.PROPOSED,
    }
    assert [(e.span_id, e.action, e.before, e.after) for e in layer.audit] == [
        ("s1", AuditAction.APPROVED, SpanStatus.PROPOSED, SpanStatus.APPROVED),
        ("s2", AuditAction.APPROVED, SpanStatus.PROPOSED, SpanStatus.APPROVED),
    ]
    assert all(e.actor == ME and e.timestamp == NOW for e in layer.audit)
    assert layer.spans[0].reviewer == ME and layer.spans[0].timestamp == NOW
    assert decide(layer, ["s1"], SpanStatus.APPROVED, ME, NOW).audit == layer.audit  # no-op


def test_review_state_follows_decisions() -> None:
    layer = _layer()
    assert layer.review_state is ReviewState.UNREVIEWED
    layer = decide(layer, ["s1"], SpanStatus.REJECTED, ME, NOW)
    assert layer.review_state is ReviewState.IN_PROGRESS
    layer = decide(layer, ["s2", "s3", "s4"], SpanStatus.APPROVED, ME, NOW)
    assert layer.review_state is ReviewState.COMPLETE
    layer = decide(layer, ["s4"], SpanStatus.PROPOSED, ME, NOW)  # undo
    assert layer.review_state is ReviewState.IN_PROGRESS
    assert layer.audit[-1].action is AuditAction.PROPOSED


def test_decide_tag_covers_every_occurrence_of_a_name() -> None:
    layer = decide_tag(_layer(), "[PERSON_1]", SpanStatus.REJECTED, ME, NOW)
    assert _statuses(layer)["s1"] is _statuses(layer)["s3"] is SpanStatus.REJECTED
    assert _statuses(layer)["s4"] is SpanStatus.PROPOSED
    assert len(layer.audit) == 2
    with pytest.raises(ReviewError):
        decide_tag(layer, "[PERSON_9]", SpanStatus.REJECTED, ME, NOW)


def test_unknown_span_ids_are_refused() -> None:
    with pytest.raises(ReviewError, match="unknown span ids: nope"):
        decide(_layer(), ["nope"], SpanStatus.APPROVED, ME, NOW)


def test_manual_span_reuses_a_same_surface_tag_and_is_refused_on_overlap() -> None:
    start = TEXT.index("Ruiz")
    layer = decide(_layer(), ["s4"], SpanStatus.REJECTED, ME, NOW)
    with pytest.raises(ReviewError, match="overlaps span s1"):
        add_manual(layer, TEXT, 0, 3, "PERSON", TYPES, ME, NOW)
    # s4 is rejected, so "Ruiz" can be added by hand; the live PERSON tags are taken.
    layer = add_manual(layer, TEXT, start, start + 4, "PERSON", TYPES, ME, NOW)
    manual = next(s for s in layer.spans if s.id == "manual-0001")
    assert manual.status is SpanStatus.MANUAL and manual.sources == [DetectorSource.MANUAL]
    assert manual.confidence == 1.0 and manual.tag == "[PERSON_3]"
    lake = TEXT.index("Lakeview")
    layer = add_manual(layer, TEXT, lake, lake + 8, "LOCATION", TYPES, ME, NOW)
    assert layer.spans[-1].tag == "[LOCATION_2]"
    # A second "Millbrook"-like surface of an existing type reuses its tag.
    other = RedactionLayer(transcript=layer.transcript)
    other = add_manual(other, TEXT, 0, 5, "PERSON", TYPES, ME, NOW)
    second = TEXT.index("Maria", 1)
    other = add_manual(other, TEXT, second, second + 5, "PERSON", TYPES, ME, NOW)
    assert [s.tag for s in other.spans] == ["[PERSON_1]", "[PERSON_1]"]
    assert other.audit[-1].action is AuditAction.ADDED and other.audit[-1].type_after == "PERSON"


@pytest.mark.parametrize(
    ("start", "end", "entity_type", "message"),
    [
        (5, 5, "PERSON", "inside"),
        (0, 999, "PERSON", "inside"),
        (5, 6, "PERSON", "inside"),
        (0, 5, "NOPE", "unknown entity type"),
    ],
)
def test_bad_manual_spans_are_refused(start: int, end: int, entity_type: str, message: str) -> None:
    empty = RedactionLayer(transcript=_layer().transcript)
    with pytest.raises(ReviewError, match=message):
        add_manual(empty, TEXT, start, end, entity_type, TYPES, ME, NOW)


def test_manual_spans_can_only_be_removed() -> None:
    layer = add_manual(_layer(), TEXT, TEXT.index("Lakeview"), TEXT.index("Lakeview") + 8,
                       "LOCATION", TYPES, ME, NOW)  # fmt: skip
    with pytest.raises(ReviewError, match="can only be removed"):
        decide(layer, ["manual-0001"], SpanStatus.APPROVED, ME, NOW)
    layer = decide(layer, ["manual-0001"], SpanStatus.REJECTED, ME, NOW)
    assert _statuses(layer)["manual-0001"] is SpanStatus.REJECTED
    with pytest.raises(ReviewError):
        decide(layer, ["manual-0001"], SpanStatus.PROPOSED, ME, NOW)


def test_retype_changes_type_and_tag_and_approves() -> None:
    layer = retype(_layer(), TEXT, "s2", "ORGANIZATION", TYPES, ME, NOW)
    span = next(s for s in layer.spans if s.id == "s2")
    assert (span.entity_type, span.tag, span.status) == (
        "ORGANIZATION",
        "[ORGANIZATION_1]",
        SpanStatus.APPROVED,
    )
    event = layer.audit[-1]
    assert (event.action, event.type_before, event.type_after) == (
        AuditAction.RETYPED,
        "LOCATION",
        "ORGANIZATION",
    )
    # Retyping one "Maria" to PERSON keeps its tag: the other occurrence still holds it.
    assert next(s for s in retype(layer, TEXT, "s3", "PERSON", TYPES, ME, NOW).spans
                if s.id == "s3").tag == "[PERSON_1]"  # fmt: skip
    with pytest.raises(ReviewError, match="unknown entity type"):
        retype(layer, TEXT, "s2", "NOPE", TYPES, ME, NOW)


def test_sign_off_needs_every_span_decided_and_freezes_until_reopened() -> None:
    layer = decide(_layer(), ["s1", "s2", "s3"], SpanStatus.APPROVED, ME, NOW)
    with pytest.raises(ReviewError, match="decided before sign-off"):
        sign_off(layer, ME, NOW)
    layer = sign_off(decide(layer, ["s4"], SpanStatus.REJECTED, ME, NOW), ME, NOW)
    assert layer.review_state is ReviewState.SIGNED_OFF
    assert layer.audit[-1].action is AuditAction.SIGNED_OFF and layer.audit[-1].span_id is None
    start = TEXT.index("Lakeview")
    for action in (
        lambda: decide(layer, ["s1"], SpanStatus.REJECTED, ME, NOW),
        lambda: decide_tag(layer, "[PERSON_1]", SpanStatus.REJECTED, ME, NOW),
        lambda: add_manual(layer, TEXT, start, start + 8, "LOCATION", TYPES, ME, NOW),
        lambda: retype(layer, TEXT, "s2", "ORGANIZATION", TYPES, ME, NOW),
        lambda: sign_off(layer, ME, NOW),
    ):
        with pytest.raises(ReviewError, match="signed off"):
            action()
    layer = reopen(layer, ME, NOW)
    assert layer.review_state is ReviewState.IN_PROGRESS
    assert layer.audit[-1].action is AuditAction.REOPENED
    with pytest.raises(ReviewError):
        reopen(layer, ME, NOW)
    assert decide(layer, ["s1"], SpanStatus.REJECTED, ME, NOW).review_state is (
        ReviewState.COMPLETE
    )


# --- rendering -----------------------------------------------------------------------------


def test_reviewed_clean_follows_decisions() -> None:
    layer = _layer()
    low = layer.spans[3].model_copy(update={"confidence": 0.2})
    layer = layer.model_copy(update={"spans": [*layer.spans[:3], low]})
    # Undecided spans follow the unreviewed rule.
    assert render_reviewed_clean(TRANSCRIPT, layer, TYPES, 0.5) == render_clean(
        TRANSCRIPT, layer, TYPES, 0.5
    )
    layer = decide(layer, ["s1"], SpanStatus.REJECTED, ME, NOW)
    layer = decide(layer, ["s4"], SpanStatus.APPROVED, ME, NOW)  # below threshold
    start = TEXT.index("Lakeview")
    layer = add_manual(layer, TEXT, start, start + 8, "LOCATION", TYPES, ME, NOW)
    clean = render_reviewed_clean(TRANSCRIPT, layer, TYPES, 0.5)
    assert clean.splitlines()[0].endswith(" Maria lived in [LOCATION_1].")
    assert clean.splitlines()[1].endswith(" [PERSON_1] met [PERSON_2] at [LOCATION_2].")


def test_approved_flagged_edge_cases_are_redacted() -> None:
    span = _span("d1", "Millbrook", "DATE", "[DATE_1]").model_copy(
        update={"flagged_edge_case": True}
    )
    layer = RedactionLayer(transcript=_layer().transcript, spans=[span])
    assert "Millbrook" in render_reviewed_clean(TRANSCRIPT, layer, TYPES, 0.5)
    layer = decide(layer, ["d1"], SpanStatus.APPROVED, ME, NOW)
    assert "Millbrook" not in render_reviewed_clean(TRANSCRIPT, layer, TYPES, 0.5)


def test_version_1_layers_load() -> None:
    data = _layer().model_dump(mode="json")
    data["schema_version"] = 1
    del data["source_hash"]
    assert RedactionLayer.model_validate(data).schema_version == 2


# --- the review file, through a real job ----------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    yield


class _FinderLLM:
    """Reports ``SENTINEL`` as PERSON and ``Millbrook`` as LOCATION wherever they occur."""

    model_version = "finder"

    def __init__(self) -> None:
        from otus.models import LLMUsage

        self.usage = LLMUsage()

    def generate(self, prompt: str, response_model: Any, file_id: str, system: Any = None) -> Any:
        if "never report entities from CONTEXT lines." not in prompt:
            return response_model.model_validate({"changes": []})
        body = prompt.split("never report entities from CONTEXT lines.", 1)[1]
        found = [
            {"line": int(m.group(1)), "text": surface, "entity_type": entity_type}
            for m in re.finditer(r"^\[(\d+)\] \S+: (.*)$", body, re.M)
            for surface, entity_type in ((SENTINEL, "PERSON"), ("Millbrook", "LOCATION"))
            if surface in m.group(2)
        ]
        return response_model.model_validate({"entities": found})

    def close(self) -> None:
        pass


def _run(stub_job: StubJob, types: list[Any] = TYPES) -> tuple[JobConfig, ArtifactStore, str]:
    registry.register(BackendKind.LLM, "finder", lambda _: _FinderLLM())
    registry.register(BackendKind.AUDIO_LOADER, "default", lambda _: StubAudioLoader())
    text = f"my aunt {SENTINEL} lived in Millbrook"
    registry.register(BackendKind.TRANSCRIBER, "stub", lambda _: StubTranscriber(text=text))
    registry.register(BackendKind.NER, "stub", lambda _: StubNERDetector({SENTINEL: "first_name"}))
    config = load_config(
        stub_job(
            {"sub/a.wav": b"fake audio"},
            diarization={"llm_correction": False},
            deid={
                "llm_model": "finder",
                "entity_types": [e.model_dump(mode="json") for e in types],
            },
        )
    )
    summary = run_job(config, "job")
    assert len(summary.done) == 1, summary
    return (
        config,
        ArtifactStore(config.data.output_dir, config.data.input_dir, "job"),
        summary.done[0],
    )


def _logs(store: ArtifactStore) -> str:
    return "".join(p.read_text() for p in (store.job_dir / "logs").iterdir())


def test_review_from_open_to_signed_off_export(
    stub_job: StubJob, caplog: pytest.LogCaptureFixture
) -> None:
    config, store, file_id = _run(stub_job)
    mode = TranscriptMode.VERBATIM
    layer, stale = open_review(store, file_id, mode)
    assert not stale and layer.source_hash and store.review_path(file_id, mode).is_file()
    assert open_review(store, file_id, mode) == (layer, False)
    transcript = store.read(file_id, Stage.ASSIGN_SPEAKERS, Transcript, mode.value)
    text = canonical_text(transcript)
    by_type = {t: [s.id for s in layer.spans if s.entity_type == t] for t in ("PERSON", "LOCATION")}
    assert by_type["PERSON"] and by_type["LOCATION"]
    layer = decide(layer, by_type["PERSON"], SpanStatus.APPROVED, ME, NOW)
    layer = decide(layer, by_type["LOCATION"], SpanStatus.REJECTED, ME, NOW)
    layer = sign_off(layer, ME, NOW)
    save_review(store, layer, config.deid)
    folder = next(store.transcripts_dir.rglob("verbatim.redactions.json")).parent
    assert folder.parent.name == "sub"
    clean = (folder / "verbatim.reviewed.clean.txt").read_text()
    assert clean == render_reviewed_clean(
        transcript, layer, config.deid.entity_types, config.deid.redaction_threshold
    )
    assert SENTINEL not in clean and "Millbrook" in clean and SENTINEL in text
    exported = RedactionLayer.model_validate_json((folder / "verbatim.review.json").read_text())
    assert exported == layer == store.read_review(file_id, mode)
    # Original transcript and stage outputs are unchanged by the review.
    assert store.read(file_id, Stage.ASSIGN_SPEAKERS, Transcript, mode.value) == transcript
    stage = store.read(file_id, Stage.DETECT_PHI, RedactionLayer, mode.value)
    assert all(s.status is SpanStatus.PROPOSED for s in stage.spans)
    for record in (_logs(store), caplog.text, layer.model_dump_json(exclude={"spans"})):
        assert SENTINEL not in record


def test_detect_phi_rerun_leaves_review_and_marks_it_stale(stub_job: StubJob) -> None:
    _, store, file_id = _run(stub_job)
    mode = TranscriptMode.VERBATIM
    layer, _ = open_review(store, file_id, mode)
    layer = decide(layer, [layer.spans[0].id], SpanStatus.REJECTED, ME, NOW)
    store.write_review(layer)
    before = store.review_path(file_id, mode).read_bytes()
    _run(stub_job, [e for e in TYPES if e.name != "LOCATION"])  # changed config: reruns
    assert store.review_path(file_id, mode).read_bytes() == before
    assert open_review(store, file_id, mode) == (layer, True)
    fresh = restart_review(store, file_id, mode, NOW)
    assert not fresh.audit and open_review(store, file_id, mode) == (fresh, False)
    archived = store.file_dir(file_id) / "review.verbatim.20261203T100000Z.json"
    assert archived.read_bytes() == before


def test_review_needs_detect_phi(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "out", tmp_path / "in", "job")
    with pytest.raises(ReviewError, match="has not run"):
        open_review(store, "f1", TranscriptMode.VERBATIM)
