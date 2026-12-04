"""Human review of proposed redactions (P4-00; decisions D29 to D36 in docs/tasks/phase4.md).

A review is a copy of a file's ``detect_phi`` redaction layer kept beside it as
``review.<mode>.json``, so stage reruns never touch it. Actions are pure functions that
return a new layer with the change and its audit events; ``save_review`` writes it.
Nothing here logs, and errors name only span IDs, entity types and states, never text.
"""

from __future__ import annotations

import getpass
from collections.abc import Sequence
from datetime import UTC, datetime

from otus.config import DeidConfig, EntityType, Stage
from otus.models import (
    AuditAction,
    AuditEvent,
    DetectorSource,
    RedactionLayer,
    RedactionSpan,
    ReviewState,
    SpanStatus,
    Transcript,
    TranscriptMode,
)
from otus.stages.deid import normalise_surface, render_reviewed_clean
from otus.store import ArtifactStore, hash_file

_ACTIONS = {
    SpanStatus.APPROVED: AuditAction.APPROVED,
    SpanStatus.REJECTED: AuditAction.REJECTED,
    SpanStatus.PROPOSED: AuditAction.PROPOSED,
}


class ReviewError(Exception):
    """A review action that is not allowed in the layer's current state."""


def current_reviewer() -> str:
    """The reviewer's name: the OS login name (D36)."""
    return getpass.getuser()


# --- opening and saving ---------------------------------------------------------------


def open_review(
    store: ArtifactStore, file_id: str, mode: TranscriptMode
) -> tuple[RedactionLayer, bool]:
    """The file's review layer and whether it is stale (D29).

    On first open the review is created from the ``detect_phi`` layer and saved. It is
    stale when that layer has changed since (a rerun with different results).
    """
    source = store.artifact_path(file_id, Stage.DETECT_PHI, mode.value)
    if not source.is_file():
        raise ReviewError(f"PHI detection has not run for file {file_id} ({mode.value})")
    current = hash_file(source)
    layer = store.read_review(file_id, mode)
    if layer is None:
        layer = store.read(file_id, Stage.DETECT_PHI, RedactionLayer, mode.value)
        layer = layer.model_copy(update={"source_hash": current})
        store.write_review(layer)
        return layer, False
    return layer, layer.source_hash != current


def restart_review(
    store: ArtifactStore, file_id: str, mode: TranscriptMode, now: datetime
) -> RedactionLayer:
    """Keep the old review as ``review.<mode>.<timestamp>.json`` and start a new one from
    the current ``detect_phi`` layer. For a stale review, after the reviewer agrees."""
    store.archive_review(file_id, mode, now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ"))
    return open_review(store, file_id, mode)[0]


def save_review(store: ArtifactStore, layer: RedactionLayer, deid: DeidConfig) -> None:
    """Write the review layer; once signed off, also write the reviewed exports
    ``<mode>.reviewed.clean.txt`` and ``<mode>.review.json`` beside the job's other
    exports for the file."""
    store.write_review(layer)
    if layer.review_state is not ReviewState.SIGNED_OFF:
        return
    ref = layer.transcript
    folder = export_folder(store, ref.file_id, ref.mode)
    transcript = store.read(ref.file_id, Stage.ASSIGN_SPEAKERS, Transcript, ref.mode.value)
    clean = render_reviewed_clean(transcript, layer, deid.entity_types, deid.redaction_threshold)
    store.write_export(folder, f"{ref.mode.value}.reviewed.clean.txt", clean)
    store.write_export(folder, f"{ref.mode.value}.review.json", layer.model_dump_json(indent=2))


def export_folder(store: ArtifactStore, file_id: str, mode: TranscriptMode) -> str:
    """The file's export folder, relative to the transcripts folder, found by its
    redaction export and file ID suffix."""
    found = [
        p.parent
        for p in store.transcripts_dir.rglob(f"{mode.value}.redactions.json")
        if p.parent.name.endswith(f"-{file_id[:8]}")
    ]
    if len(found) != 1:
        raise ReviewError(f"expected one export folder for file {file_id}, found {len(found)}")
    return found[0].relative_to(store.transcripts_dir).as_posix()


# --- actions ------------------------------------------------------------------------------


def decide(
    layer: RedactionLayer,
    span_ids: Sequence[str],
    status: SpanStatus,
    actor: str,
    now: datetime,
) -> RedactionLayer:
    """Approve, reject or undo (back to proposed) detector spans. A manual span can only
    be rejected, which removes it (D33). Spans already in ``status`` are left alone."""
    if status not in _ACTIONS:
        raise ReviewError(f"cannot set a span to {status.value}")
    by_id = _by_id(layer, span_ids)
    changes: dict[str, tuple[RedactionSpan, str | None]] = {}
    for span_id, span in by_id.items():
        if span.status is status:
            continue
        if DetectorSource.MANUAL in span.sources and status is not SpanStatus.REJECTED:
            raise ReviewError(f"manual span {span_id} can only be removed")
        changes[span_id] = (span.model_copy(update=_stamp(status, actor, now)), None)
    return _apply(layer, changes, actor, now)


def decide_tag(
    layer: RedactionLayer, tag: str, status: SpanStatus, actor: str, now: datetime
) -> RedactionLayer:
    """``decide`` for every detector span carrying ``tag``, i.e. every occurrence of the
    same name (D35). Manual spans are left to the reviewer."""
    ids = [s.id for s in layer.spans if s.tag == tag and DetectorSource.MANUAL not in s.sources]
    if not ids:
        raise ReviewError(f"no detector span has tag {tag}")
    return decide(layer, ids, status, actor, now)


def add_manual(
    layer: RedactionLayer,
    text: str,
    start: int,
    end: int,
    entity_type: str,
    entity_types: Sequence[EntityType],
    actor: str,
    now: datetime,
) -> RedactionLayer:
    """Add a redaction the detectors missed (D33). ``text`` is the transcript's
    canonical text, which ``start`` and ``end`` index."""
    _check_open(layer)
    if not 0 <= start < end <= len(text) or not text[start:end].strip():
        raise ReviewError("manual span must cover text inside the transcript")
    for span in layer.spans:
        if span.status is not SpanStatus.REJECTED and span.start < end and start < span.end:
            raise ReviewError(f"manual span overlaps span {span.id}")
    n = 1 + sum(DetectorSource.MANUAL in s.sources for s in layer.spans)
    span = RedactionSpan(
        id=f"manual-{n:04d}",
        start=start,
        end=end,
        entity_type=entity_type,
        tag=_tag_for(layer, text, start, end, entity_type, entity_types),
        confidence=1.0,
        sources=[DetectorSource.MANUAL],
        status=SpanStatus.MANUAL,
        reviewer=actor,
        timestamp=now,
    )
    event = AuditEvent(
        span_id=span.id,
        action=AuditAction.ADDED,
        actor=actor,
        timestamp=now,
        after=SpanStatus.MANUAL,
        type_after=entity_type,
    )
    spans = sorted([*layer.spans, span], key=lambda s: (s.start, s.id))
    return _with_state(layer.model_copy(update={"spans": spans, "audit": [*layer.audit, event]}))


def retype(
    layer: RedactionLayer,
    text: str,
    span_id: str,
    entity_type: str,
    entity_types: Sequence[EntityType],
    actor: str,
    now: datetime,
) -> RedactionLayer:
    """Change one span's entity type and approve it (D34); its tag is reassigned as for
    manual spans. ``text`` is the transcript's canonical text."""
    span = _by_id(layer, [span_id])[span_id]
    if span.status is SpanStatus.REJECTED and DetectorSource.MANUAL in span.sources:
        raise ReviewError(f"removed manual span {span_id} cannot be retyped")
    tag = _tag_for(layer, text, span.start, span.end, entity_type, entity_types, skip=span_id)
    status = SpanStatus.MANUAL if span.status is SpanStatus.MANUAL else SpanStatus.APPROVED
    update = {"entity_type": entity_type, "tag": tag, **_stamp(status, actor, now)}
    return _apply(layer, {span_id: (span.model_copy(update=update), span.entity_type)}, actor, now)


def sign_off(layer: RedactionLayer, actor: str, now: datetime) -> RedactionLayer:
    """Sign the review off; allowed once no span is still proposed (D31)."""
    _check_open(layer)
    if any(s.status is SpanStatus.PROPOSED for s in layer.spans):
        raise ReviewError("every span must be decided before sign-off")
    return _transcript_event(layer, AuditAction.SIGNED_OFF, ReviewState.SIGNED_OFF, actor, now)


def reopen(layer: RedactionLayer, actor: str, now: datetime) -> RedactionLayer:
    """Reopen a signed-off review for changes; it returns to in progress (D31)."""
    if layer.review_state is not ReviewState.SIGNED_OFF:
        raise ReviewError("only a signed-off review can be reopened")
    return _transcript_event(layer, AuditAction.REOPENED, ReviewState.IN_PROGRESS, actor, now)


# --- internals ------------------------------------------------------------------------------


def _check_open(layer: RedactionLayer) -> None:
    if layer.review_state is ReviewState.SIGNED_OFF:
        raise ReviewError("the review is signed off; reopen it to make changes")


def _by_id(layer: RedactionLayer, span_ids: Sequence[str]) -> dict[str, RedactionSpan]:
    _check_open(layer)
    spans = {s.id: s for s in layer.spans}
    missing = [i for i in span_ids if i not in spans]
    if missing:
        raise ReviewError(f"unknown span ids: {', '.join(missing)}")
    return {i: spans[i] for i in span_ids}


def _stamp(status: SpanStatus, actor: str, now: datetime) -> dict[str, object]:
    return {"status": status, "reviewer": actor, "timestamp": now}


def _tag_for(
    layer: RedactionLayer,
    text: str,
    start: int,
    end: int,
    entity_type: str,
    entity_types: Sequence[EntityType],
    skip: str | None = None,
) -> str:
    """The tag of a live span with the same type and surface, else the next index."""
    entity = next((e for e in entity_types if e.name == entity_type), None)
    if entity is None:
        raise ReviewError(f"unknown entity type {entity_type}")
    surface = normalise_surface(text[start:end])
    same_type = [
        s
        for s in layer.spans
        if s.entity_type == entity_type and s.id != skip and s.status is not SpanStatus.REJECTED
    ]
    for span in same_type:
        if normalise_surface(text[span.start : span.end]) == surface:
            return span.tag
    used = {s.tag for s in layer.spans if s.entity_type == entity_type and s.id != skip}
    n = 1
    while entity.tag.format(n=n) in used:
        n += 1
    return entity.tag.format(n=n)


def _apply(
    layer: RedactionLayer,
    changes: dict[str, tuple[RedactionSpan, str | None]],
    actor: str,
    now: datetime,
) -> RedactionLayer:
    """Replace changed spans and record one audit event each. The second item of each
    change is the type before a retype, else None."""
    old = {s.id: s for s in layer.spans}
    events = [
        AuditEvent(
            span_id=span_id,
            action=AuditAction.RETYPED if type_before is not None else _ACTIONS[new.status],
            actor=actor,
            timestamp=now,
            before=old[span_id].status,
            after=new.status,
            type_before=type_before,
            type_after=new.entity_type if type_before is not None else None,
        )
        for span_id, (new, type_before) in changes.items()
    ]
    spans = [changes[s.id][0] if s.id in changes else s for s in layer.spans]
    return _with_state(layer.model_copy(update={"spans": spans, "audit": [*layer.audit, *events]}))


def _with_state(layer: RedactionLayer) -> RedactionLayer:
    """Unreviewed until the first decision, complete once nothing is proposed (D31)."""
    if not layer.audit:
        state = ReviewState.UNREVIEWED
    elif any(s.status is SpanStatus.PROPOSED for s in layer.spans):
        state = ReviewState.IN_PROGRESS
    else:
        state = ReviewState.COMPLETE
    return layer.model_copy(update={"review_state": state})


def _transcript_event(
    layer: RedactionLayer, action: AuditAction, state: ReviewState, actor: str, now: datetime
) -> RedactionLayer:
    event = AuditEvent(action=action, actor=actor, timestamp=now)
    return layer.model_copy(update={"review_state": state, "audit": [*layer.audit, event]})
