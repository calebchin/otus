"""What the GUI page can ask Python for. Plain Python, so it is tested without Qt; the
Qt bridge in ``otus.gui.app`` only passes JSON to and from these methods.

Answers carry settings, paths, IDs, statuses and model labels only, except the review
view's answers, which carry the transcript's text for the page to show; none of these
answers is ever logged (hard rule 1).
"""

from __future__ import annotations

import copy
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from otus.config import (
    PROVISIONAL_ENTITY_TYPES,
    ConfigError,
    EntityType,
    JobConfig,
    Stage,
    StagesConfig,
    TranscriptionConfig,
    read_config_file,
    validate_config,
)
from otus.gui.runs import JOB_CONFIG, RunError, Runner, cache_env, console_tail
from otus.gui.settings import (
    GuiSettings,
    SettingsError,
    load_settings,
    read_raw,
    remember_output_dir,
    save_user_settings,
)
from otus.jobs import list_jobs
from otus.models import (
    DetectorSource,
    RedactionLayer,
    ReviewState,
    RunManifest,
    SpanStatus,
    Transcript,
    TranscriptMode,
)
from otus.review import (
    ReviewError,
    add_manual,
    current_reviewer,
    decide,
    decide_tag,
    export_folder,
    open_review,
    reopen,
    restart_review,
    retype,
    save_review,
    sign_off,
)
from otus.runner import parse_modes
from otus.stages.deid import deid_mode, lines_of, redacts_reviewed
from otus.store import ArtifactStore, StoreError, atomic_writer, canonical_text

FORM_KEYS = (
    ("data", "input_dir"),
    ("data", "files"),
    ("data", "output_dir"),
    ("stages", "start"),
    ("stages", "end"),
    ("transcription", "modes"),
    ("deid", "entity_types"),
)
"""Config fields the new-job form sets (D41); the Advanced YAML holds everything else."""


Action = Callable[[Path, dict[str, str]], None]
"""Something done to a job folder, with the machine's cache variables (D44)."""


def split_config(raw: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """A raw job config as the form's fields and the Advanced YAML (everything else)."""
    rest = copy.deepcopy(raw)
    form: dict[str, Any] = {}
    for section, key in FORM_KEYS:
        part = rest.get(section)
        if isinstance(part, dict) and key in part:
            form[key] = part.pop(key)
            if not part:
                del rest[section]
    return form, yaml.safe_dump(rest, sort_keys=False) if rest else ""


def join_config(form: dict[str, Any], advanced: str) -> dict[str, Any]:
    """The Advanced YAML with the form's fields set on it. Raises ``ConfigError``."""
    try:
        raw = yaml.safe_load(advanced) if advanced.strip() else {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ConfigError([f"Advanced: invalid YAML{where}"]) from None
    if not isinstance(raw, dict):
        raise ConfigError(["Advanced: must be a YAML mapping"])
    for section, key in FORM_KEYS:
        if form.get(key) is None:
            continue
        part = raw.setdefault(section, {})
        if not isinstance(part, dict):
            raise ConfigError([f"Advanced: {section} must be a section"])
        part[key] = form[key]
    return raw


@dataclass(frozen=True)
class _Review:
    """What review actions on one file need: its job's store, the run's config and the
    transcript under review."""

    store: ArtifactStore
    file_id: str
    mode: TranscriptMode
    config: JobConfig
    transcript: Transcript


def _inputs(picked: dict[str, Any]) -> tuple[str, list[str] | None]:
    """``input_dir`` and ``files`` for a picked folder, or for picked files (D39: their
    common folder, and the files themselves)."""
    if picked.get("folder"):
        return str(picked["folder"]), None
    files = [str(p) for p in picked.get("files") or []]
    if not files:
        raise ConfigError(["inputs: choose a folder or files"])
    return os.path.commonpath([str(Path(f).parent) for f in files]), files


class GuiApi:
    """The page's view of settings and jobs, and the actions on jobs."""

    def __init__(self, site: Path, user: Path, runner: Runner | None = None) -> None:
        self.site = site
        self.user = user
        self.runner = runner or Runner()

    # --- settings ----------------------------------------------------------------------

    def settings(self) -> dict[str, Any]:
        """Both files' raw values (for the settings form) and the effective settings."""
        answer: dict[str, Any] = {"site_path": str(self.site), "user_path": str(self.user)}
        try:
            answer["site"] = read_raw(self.site)
            answer["user"] = read_raw(self.user)
            answer["effective"] = load_settings(self.site, self.user).model_dump(mode="json")
        except SettingsError as exc:
            answer["error"] = str(exc)
        return answer

    def save_settings(self, user_raw: dict[str, Any]) -> dict[str, Any]:
        """Save the user's settings; on a problem, nothing is written. The remembered
        output folders are not on the settings page and are kept as they are."""
        try:
            kept = read_raw(self.user).get("output_dirs")
            if kept:
                user_raw = {**user_raw, "output_dirs": kept}
            effective = save_user_settings(self.user, self.site, user_raw)
        except SettingsError as exc:
            return {"error": str(exc)}
        return {"effective": effective.model_dump(mode="json")}

    # --- jobs list ---------------------------------------------------------------------

    def jobs(self) -> dict[str, Any]:
        """The jobs in the default and every remembered output folder, with run and
        model-check state; jobs not started yet first, then newest first."""
        try:
            settings = load_settings(self.site, self.user)
        except SettingsError as exc:
            return {"error": str(exc), "output_dirs": [], "jobs": []}
        folders = _folders(settings)
        jobs = []
        for folder in folders:
            for job in list_jobs(folder):
                row = job.model_dump(mode="json")
                job_dir = folder / job.job_id
                row |= {"job_dir": str(job_dir), "output_dir": str(folder)}
                row["running"] = self.runner.running(job_dir)
                check = self.runner.model_check(job_dir)
                row["models"] = check and {"state": check.state, "lines": check.lines}
                code = self.runner.exit_code(job_dir)
                row["exit_code"] = code
                row["console"] = console_tail(job_dir) if code not in (None, 0, 1) else []
                jobs.append(row)
        jobs.sort(key=lambda r: (r["started_at"] or "~", r["job_id"]), reverse=True)
        return {"output_dirs": [str(f) for f in folders], "jobs": jobs}

    # --- new job and editing (D41, D43) ------------------------------------------------

    def job_draft(self, job: str | None = None) -> dict[str, Any]:
        """Form values for a new job (from the base config, in the default output
        folder), or for an existing job's ``job.yaml`` when its folder ``job`` is given."""
        try:
            settings = load_settings(self.site, self.user)
            if job is None:
                raw = self._base_config(settings)
            else:
                raw = read_config_file(self._job_dir(settings, job) / JOB_CONFIG)
        except (SettingsError, ConfigError, RunError) as exc:
            return {"error": str(exc)}
        form, advanced = split_config(raw)
        output_dir = form.get("output_dir") if job else settings.output_dir
        return {
            "job": job,
            "job_id": Path(job).name if job else None,
            "output_dir": None if output_dir is None else str(output_dir),
            "modes": form.get("modes", TranscriptionConfig().modes),
            "start": form.get("start", StagesConfig().start.value),
            "end": form.get("end", StagesConfig().end.value),
            "all_stages": [s.value for s in Stage],
            "all_modes": [m.value for m in TranscriptMode],
            "entity_types": form.get("entity_types", []),
            "advanced": advanced,
            "input_dir": form.get("input_dir"),
            "files": form.get("files"),
        }

    def save_job(self, form: dict[str, Any]) -> dict[str, Any]:
        """Create a job (no ``edit``) in the form's output folder, or change an existing
        one's config (``edit`` is its folder; its inputs, output folder and ID stay). The
        config is validated first; on a problem nothing is written and nothing starts.
        A new job's output folder is remembered, so the jobs list finds it."""
        try:
            settings = load_settings(self.site, self.user)
            fields = {k: form.get(k) for k in ("start", "end", "modes", "entity_types")}
            if form.get("edit"):
                job_dir = self._job_dir(settings, str(form["edit"]))
                if self.runner.running(job_dir):
                    raise RunError("this job is running; cancel it or wait before editing")
                old = read_config_file(job_dir / JOB_CONFIG).get("data", {})
                fields |= {k: old.get(k) for k in ("input_dir", "files")}
                job_id, output_dir = job_dir.name, job_dir.parent
            else:
                job_id = str(form.get("job_id") or "")
                output_dir = _output_dir(form.get("output_dir"))
                input_dir, files = _inputs(form.get("inputs") or {})
                fields |= {"input_dir": input_dir, "files": files}
            fields["output_dir"] = str(output_dir)
            raw = join_config(fields, str(form.get("advanced") or ""))
            config = validate_config(raw)
            # Checks the job ID is a safe folder name and the output is not inside the
            # inputs.
            job_dir = ArtifactStore(output_dir, config.data.input_dir, job_id).job_dir
            if not form.get("edit") and job_dir.exists():
                raise RunError(f"a job called {job_id} already exists there; choose another ID")
            if output_dir not in _folders(settings):
                remember_output_dir(self.user, self.site, output_dir)
        except (SettingsError, ConfigError, RunError, StoreError) as exc:
            return {"error": str(exc)}
        with atomic_writer(job_dir / JOB_CONFIG) as f:
            yaml.safe_dump(raw, f, sort_keys=False)
        self.runner.forget_check(job_dir)
        return {"job": str(job_dir)}

    # --- models and runs (D28, D42) ----------------------------------------------------
    # ``job`` is the job's folder, as the jobs list gives it.

    def check_models(self, job: str) -> dict[str, Any]:
        """Start ``otus models check`` for the job on this machine."""
        return self._act(job, lambda d, env: self.runner.check_models(d, env))

    def download_models(self, job: str) -> dict[str, Any]:
        """Start ``otus models download`` for the job on this machine, then check."""
        return self._act(job, lambda d, env: self.runner.download_models(d, env))

    def run(self, job: str, rerun_deid: bool = False) -> dict[str, Any]:
        """Start (or resume) the job; with ``rerun_deid``, from PHI detection only."""
        start = Stage.DETECT_PHI.value if rerun_deid else None
        return self._act(job, lambda d, env: self.runner.start(d, d.name, env, from_stage=start))

    def cancel(self, job: str) -> dict[str, Any]:
        """Stop the job's run, keeping what it finished."""
        return self._act(job, lambda d, _env: self.runner.cancel(d))

    def finished(self) -> list[dict[str, Any]]:
        """Runs started by this window that ended since the last call (for a desktop
        notification)."""
        return [{"job_id": d.name, "exit_code": code} for d, code in self.runner.finished()]

    # --- review (P4-04; D29 to D36) ----------------------------------------------------
    # ``job`` is the job's folder; ``file_id`` one of its files. Each action is saved
    # at once, so reopening the window restores the review.

    def review(self, job: str, file_id: str) -> dict[str, Any]:
        """Open a file's review (created from its PHI detection on first open)."""
        try:
            r = self._review(job, file_id)
            return self._review_view(r, *open_review(r.store, file_id, r.mode))
        except _REVIEW_ERRORS as exc:
            return {"error": _message(exc)}

    def review_action(self, job: str, file_id: str, action: dict[str, Any]) -> dict[str, Any]:
        """Apply one review action, save it and return the updated review. ``action``
        is ``{"kind": ...}`` with: ``decide`` (``spans``, ``status``: approved, rejected
        or proposed to undo), ``tag`` (``tag``, ``status``), ``add`` (``start``, ``end``,
        ``entity_type``), ``retype`` (``span``, ``entity_type``), ``sign_off``,
        ``reopen`` or ``restart`` (start a stale review over, keeping the old one)."""
        try:
            r = self._review(job, file_id)
            layer = open_review(r.store, file_id, r.mode)[0]
            now, me = datetime.now(UTC), current_reviewer()
            types = r.config.deid.entity_types
            kind = action.get("kind")
            if kind == "decide":
                layer = decide(layer, action["spans"], SpanStatus(action["status"]), me, now)
            elif kind == "tag":
                layer = decide_tag(layer, action["tag"], SpanStatus(action["status"]), me, now)
            elif kind == "add":
                text = canonical_text(r.transcript)
                start, end, entity_type = action["start"], action["end"], action["entity_type"]
                layer = _tag_text(layer, text, start, end, entity_type, types, me, now)
            elif kind == "retype":
                text = canonical_text(r.transcript)
                layer = retype(layer, text, action["span"], action["entity_type"], types, me, now)
            elif kind == "sign_off":
                layer = sign_off(layer, me, now)
            elif kind == "reopen":
                layer = reopen(layer, me, now)
            elif kind == "restart":
                layer = restart_review(r.store, file_id, r.mode, now)
            else:
                raise ReviewError(f"unknown review action {kind}")
            save_review(r.store, layer, r.config.deid)
            return self._review_view(r, *open_review(r.store, file_id, r.mode))
        except _REVIEW_ERRORS as exc:
            return {"error": _message(exc)}

    def export_folder(self, job: str, file_id: str) -> dict[str, Any]:
        """The folder holding a signed-off review's exports, to open it."""
        try:
            r = self._review(job, file_id)
            layer = r.store.read_review(file_id, r.mode)
            if layer is None or layer.review_state is not ReviewState.SIGNED_OFF:
                raise ReviewError("the review is not signed off")
            return {"path": str(r.store.transcripts_dir / export_folder(r.store, file_id, r.mode))}
        except _REVIEW_ERRORS as exc:
            return {"error": _message(exc)}

    def _review(self, job: str, file_id: str) -> _Review:
        settings = load_settings(self.site, self.user)
        job_dir = self._job_dir(settings, job, marker="manifest.json")
        # The run's own config: its entity types made the spans under review.
        manifest = RunManifest.model_validate_json((job_dir / "manifest.json").read_bytes())
        config = manifest.config
        if file_id not in manifest.input_hashes:
            raise ReviewError(f"file {file_id} is not in job {job_dir.name}")
        store = ArtifactStore(job_dir.parent, config.data.input_dir, job_dir.name)
        mode = deid_mode(parse_modes(config))
        transcript = store.read(file_id, Stage.ASSIGN_SPEAKERS, Transcript, mode.value)
        return _Review(store, file_id, mode, config, transcript)

    @staticmethod
    def _review_view(r: _Review, layer: RedactionLayer, stale: bool) -> dict[str, Any]:
        types = r.config.deid.entity_types
        by_name = {e.name: e for e in types}
        threshold = r.config.deid.redaction_threshold
        return {
            "file_id": r.file_id,
            "mode": r.mode.value,
            "state": layer.review_state.value,
            "stale": stale,
            "entity_types": [e.name for e in types],
            "lines": [
                {"start": line.start, "text": line.text, "speaker": line.speaker}
                for line in lines_of(r.transcript)
            ],
            "spans": [
                {
                    "id": s.id,
                    "start": s.start,
                    "end": s.end,
                    "entity_type": s.entity_type,
                    "tag": s.tag,
                    "confidence": s.confidence,
                    "status": s.status.value,
                    "manual": DetectorSource.MANUAL in s.sources,
                    "flagged": s.flagged_edge_case,
                    "redacts": redacts_reviewed(s, by_name, threshold),
                }
                for s in layer.spans
            ],
        }

    def _act(self, job: str, action: Action) -> dict[str, Any]:
        try:
            settings = load_settings(self.site, self.user)
            job_dir = self._job_dir(settings, job)
            action(job_dir, cache_env(settings.local.cache_dir))
        except (SettingsError, RunError) as exc:
            return {"error": str(exc)}
        return {}

    @staticmethod
    def _job_dir(settings: GuiSettings, job: str, marker: str = JOB_CONFIG) -> Path:
        """A job folder from the page, checked: directly inside a known output folder,
        and set up in the GUI (or, with ``marker`` the manifest, run at least once)."""
        job_dir = Path(job)
        if not job_dir.is_absolute() or job_dir.parent not in _folders(settings):
            raise RunError("not a job in a known output folder")
        if not (job_dir / marker).is_file():
            if marker == JOB_CONFIG:
                raise RunError(f"job {job_dir.name} was not set up in the GUI (it has no {marker})")
            raise RunError(f"job {job_dir.name} has not run yet")
        return job_dir

    @staticmethod
    def _base_config(settings: GuiSettings) -> dict[str, Any]:
        """The site's base job config; without one, the provisional entity types (D10)
        with every other field at its default."""
        if settings.base_config is not None:
            return read_config_file(settings.base_config)
        return {
            "deid": {"entity_types": [e.model_dump(mode="json") for e in PROVISIONAL_ENTITY_TYPES]}
        }


_REVIEW_ERRORS = (SettingsError, RunError, ReviewError, StoreError, ValidationError, OSError)


def _message(exc: Exception) -> str:
    """An error for the page. Pydantic and OS errors can quote values, so they are named
    by type only (hard rule 1)."""
    if isinstance(exc, ValidationError | OSError):
        return f"cannot read the job's files ({type(exc).__name__})"
    return str(exc)


def _tag_text(
    layer: RedactionLayer,
    text: str,
    start: int,
    end: int,
    entity_type: str,
    entity_types: Sequence[EntityType],
    actor: str,
    now: datetime,
) -> RedactionLayer:
    """Tag selected text: a new manual span, or, where the selection overlaps live spans,
    those spans approved with the chosen type (D33, as in the mockup)."""
    hits = [
        s
        for s in layer.spans
        if s.status is not SpanStatus.REJECTED and s.start < end and start < s.end
    ]
    if not hits:
        return add_manual(layer, text, start, end, entity_type, entity_types, actor, now)
    for span in hits:
        if span.entity_type != entity_type:
            layer = retype(layer, text, span.id, entity_type, entity_types, actor, now)
        elif DetectorSource.MANUAL not in span.sources:
            layer = decide(layer, [span.id], SpanStatus.APPROVED, actor, now)
    return layer


def _folders(settings: GuiSettings) -> list[Path]:
    """The output folders the jobs list shows: the default, then the remembered ones."""
    folders = [] if settings.output_dir is None else [settings.output_dir]
    return folders + [f for f in settings.output_dirs if f not in folders]


def _output_dir(value: Any) -> Path:
    path = Path(os.path.expanduser(str(value or "")))
    if not value or not path.is_absolute():
        raise RunError("output folder: choose a folder (an absolute path)")
    return Path(os.path.normpath(path))
