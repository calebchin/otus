"""The jobs in an output folder, with each file's pipeline status and review state (D40).

Built only from what jobs already write (the job's ``job.yaml`` from the GUI, the run
manifest, ``status.json``, the ingest artifact, the run log's stage events and review
files), so the GUI stores no state of its own. Never reads transcript text.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ValidationError

from otus.config import Stage
from otus.models import (
    FileStatus,
    ReviewState,
    RunManifest,
    StageStatus,
    TranscriptMode,
    ValidationResult,
)
from otus.runner import parse_modes, stage_range
from otus.stages.deid import deid_mode
from otus.store import ArtifactStore, StoreError


class FileState(StrEnum):
    """Where one file is in its job."""

    PENDING = "pending"
    INCOMPLETE = "incomplete"  # running now, or stopped part-way
    DONE = "done"
    FAILED = "failed"


class FileRow(BaseModel):
    """One input file of a job."""

    file_id: str
    name: str
    """The input path relative to the job's input folder, or the file ID before ingest."""
    state: FileState
    stage: Stage | None = None
    """The failed stage, or the next stage to run for an incomplete file."""
    error_code: str | None = None
    in_flight: Stage | None = None
    """The stage the newest run log shows started and not yet ended for this file: the
    stage running now, if the job is running."""
    review: ReviewState | Literal["not_started"] | None = None
    """None until PHI detection has run."""


class JobRow(BaseModel):
    """One job folder."""

    job_id: str
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    files: list[FileRow] = []
    has_config: bool = False
    """The job has a ``job.yaml`` (it was set up in the GUI), so it can be run from there."""
    problem: str | None = None
    """Set when the job's records cannot be read (e.g. written by another otus version)."""


JOB_CONFIG = "job.yaml"
_NOT_STARTED = datetime.max.replace(tzinfo=UTC)


def list_jobs(output_dir: Path) -> list[JobRow]:
    """Every job under ``output_dir`` with a run manifest or a ``job.yaml``; jobs not
    started yet first, then newest first."""
    if not output_dir.is_dir():
        return []
    rows = [
        _job(path)
        for path in output_dir.iterdir()
        if (path / "manifest.json").is_file() or (path / JOB_CONFIG).is_file()
    ]
    return sorted(rows, key=lambda r: (r.started_at or _NOT_STARTED, r.job_id), reverse=True)


def _job(job_dir: Path) -> JobRow:
    has_config = (job_dir / JOB_CONFIG).is_file()
    if not (job_dir / "manifest.json").is_file():
        return JobRow(job_id=job_dir.name, has_config=has_config)
    try:
        manifest = RunManifest.model_validate_json((job_dir / "manifest.json").read_bytes())
        config = manifest.config
        store = ArtifactStore(job_dir.parent, config.data.input_dir, job_dir.name)
        stages = stage_range(config)
        mode = deid_mode(parse_modes(config))
        in_flight = _in_flight(job_dir / "logs")
        files = [
            _file(store, file_id, config.data.input_dir, stages, mode).model_copy(
                update={"in_flight": in_flight.get(file_id)}
            )
            for file_id in manifest.input_hashes
        ]
    except (StoreError, ValidationError, OSError, ValueError) as exc:
        return JobRow(job_id=job_dir.name, has_config=has_config, problem=type(exc).__name__)
    return JobRow(
        job_id=job_dir.name,
        started_at=manifest.started_at,
        finished_at=manifest.finished_at,
        files=sorted(files, key=lambda f: f.name),
        has_config=has_config,
    )


def _in_flight(log_dir: Path) -> dict[str, Stage]:
    """Per file, a stage the newest run log shows started and not ended. Its events hold
    IDs, stage names and counts only (hard rule 1)."""
    logs = sorted(log_dir.glob("run-*.jsonl"))
    if not logs:
        return {}
    started: dict[str, Stage] = {}
    for line in logs[-1].read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:  # a line still being written
            continue
        if record.get("event") == "stage_start":
            started[record["file_id"]] = Stage(record["stage"])
        elif record.get("event") == "stage_end":
            started.pop(record["file_id"], None)
    return started


def _file(
    store: ArtifactStore,
    file_id: str,
    input_dir: Path,
    stages: list[Stage],
    mode: TranscriptMode,
) -> FileRow:
    name = file_id
    if store.exists(file_id, Stage.INGEST):
        path = Path(store.read(file_id, Stage.INGEST, ValidationResult).path)
        name = (
            path.relative_to(input_dir).as_posix() if path.is_relative_to(input_dir) else path.name
        )
    status = store.read_status(file_id)
    if status is None:
        return FileRow(file_id=file_id, name=name, state=FileState.PENDING)
    review = _review(store, status, mode)
    if status.failed_stage is not None:
        return FileRow(
            file_id=file_id,
            name=name,
            state=FileState.FAILED,
            stage=status.failed_stage,
            error_code=status.error.code if status.error else None,
            review=review,
        )
    todo = [s for s in stages if status.stages[s] is not StageStatus.DONE]
    if not todo:
        return FileRow(file_id=file_id, name=name, state=FileState.DONE, review=review)
    return FileRow(
        file_id=file_id, name=name, state=FileState.INCOMPLETE, stage=todo[0], review=review
    )


def _review(
    store: ArtifactStore, status: FileStatus, mode: TranscriptMode
) -> ReviewState | Literal["not_started"] | None:
    if status.stages[Stage.DETECT_PHI] is not StageStatus.DONE:
        return None
    layer = store.read_review(status.file_id, mode)
    return "not_started" if layer is None else layer.review_state
