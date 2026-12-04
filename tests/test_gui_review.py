"""P4-04: the review view's GUI layer, from unreviewed to signed off on a stub job."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import SENTINEL, StubJob
from test_review import TYPES, _run

from otus.backends import registry
from otus.config import Stage
from otus.gui.api import GuiApi
from otus.models import Transcript
from otus.stages.deid import render_reviewed_clean
from otus.store import ArtifactStore, canonical_text


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    yield


def _api(tmp_path: Path) -> GuiApi:
    site = tmp_path / "site.yaml"
    site.write_text(yaml.safe_dump({"output_dir": str(tmp_path / "out")}))
    return GuiApi(site, tmp_path / "gui.yaml")


def _ok(reply: dict[str, Any]) -> dict[str, Any]:
    assert "error" not in reply, reply["error"]
    return reply


def _ids(view: dict[str, Any], **match: Any) -> list[str]:
    return [s["id"] for s in view["spans"] if all(s[k] == v for k, v in match.items())]


def test_review_from_unreviewed_to_signed_off(
    stub_job: StubJob,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, store, file_id = _run(stub_job)
    api = _api(tmp_path)
    job = str(store.job_dir)
    assert api.jobs()["jobs"][0]["files"][0]["review"] == "not_started"

    view = _ok(api.review(job, file_id))
    transcript = store.read(file_id, Stage.ASSIGN_SPEAKERS, Transcript, "verbatim")
    text = canonical_text(transcript)
    assert view["state"] == "unreviewed" and not view["stale"]
    assert "\n".join(line["text"] for line in view["lines"]) == text
    assert all(text[line["start"] :].startswith(line["text"]) for line in view["lines"])
    assert "PERSON" in view["entity_types"]
    act = lambda **a: api.review_action(job, file_id, a)  # noqa: E731

    # Every PERSON by tag, then undo one and approve it again; LOCATION rejected.
    person = _ids(view, entity_type="PERSON")
    view = _ok(act(kind="tag", tag=view["spans"][0]["tag"], status="approved"))
    view = _ok(act(kind="decide", spans=person[:1], status="proposed"))
    assert view["state"] == "in_progress"
    assert "every span must be decided" in act(kind="sign_off")["error"]
    view = _ok(act(kind="decide", spans=person[:1], status="approved"))
    view = _ok(act(kind="decide", spans=_ids(view, entity_type="LOCATION"), status="rejected"))
    assert view["state"] == "complete"

    # Selecting text no span covers adds a manual span; over a live span it retypes.
    aunt = text.index("aunt")
    view = _ok(act(kind="add", start=aunt, end=aunt + 4, entity_type="PERSON"))
    (manual,) = _ids(view, manual=True)
    view = _ok(act(kind="retype", span=manual, entity_type="LOCATION"))
    span = next(s for s in view["spans"] if s["id"] == manual)
    assert span["entity_type"] == "LOCATION" and span["status"] == "manual" and span["redacts"]
    view = _ok(act(kind="add", start=aunt + 1, end=aunt + 3, entity_type="PERSON"))
    assert _ids(view, manual=True) == [manual]  # the overlapping span was retyped instead
    assert next(s for s in view["spans"] if s["id"] == manual)["entity_type"] == "PERSON"

    view = _ok(act(kind="sign_off"))
    assert view["state"] == "signed_off"
    assert "reopen it" in act(kind="decide", spans=person, status="rejected")["error"]
    folder = Path(_ok(api.export_folder(job, file_id))["path"])
    layer = store.read_review(file_id, transcript.mode)
    assert layer is not None
    assert (folder / "verbatim.reviewed.clean.txt").read_text() == render_reviewed_clean(
        transcript, layer, config.deid.entity_types, config.deid.redaction_threshold
    )
    assert api.jobs()["jobs"][0]["files"][0]["review"] == "signed_off"

    # Reopen, change a decision and sign off again: the export follows.
    assert _ok(act(kind="reopen"))["state"] == "in_progress"
    assert "not signed off" in api.export_folder(job, file_id)["error"]
    _ok(act(kind="decide", spans=_ids(view, entity_type="LOCATION"), status="approved"))
    _ok(act(kind="sign_off"))
    layer = store.read_review(file_id, transcript.mode)
    assert layer is not None
    clean = (folder / "verbatim.reviewed.clean.txt").read_text()
    assert clean == render_reviewed_clean(
        transcript, layer, config.deid.entity_types, config.deid.redaction_threshold
    )
    assert SENTINEL not in clean and "Millbrook" not in clean

    # The page gets the text; logs, console output and audit events never do.
    out = capsys.readouterr()
    logs = "".join(p.read_text() for p in (store.job_dir / "logs").iterdir())
    for record in (logs, caplog.text, out.out, out.err, layer.model_dump_json(include={"audit"})):
        assert SENTINEL not in record


def test_stale_review_starts_over_only_when_asked(stub_job: StubJob, tmp_path: Path) -> None:
    _, store, file_id = _run(stub_job)
    api, job = _api(tmp_path), str(store.job_dir)
    view = _ok(api.review(job, file_id))
    _ok(
        api.review_action(
            job, file_id, {"kind": "decide", "spans": _ids(view)[:1], "status": "rejected"}
        )
    )
    _run(stub_job, [e for e in TYPES if e.name != "LOCATION"])  # detect_phi reruns
    view = _ok(api.review(job, file_id))
    assert view["stale"] and view["state"] == "in_progress"  # kept until the reviewer agrees
    view = _ok(api.review_action(job, file_id, {"kind": "restart"}))
    assert not view["stale"] and view["state"] == "unreviewed"
    assert len(list(store.file_dir(file_id).glob("review.verbatim.*.json"))) == 1


def test_review_refuses_unknown_jobs_files_and_actions(stub_job: StubJob, tmp_path: Path) -> None:
    _, store, file_id = _run(stub_job)
    api, job = _api(tmp_path), str(store.job_dir)
    assert (
        "known output folder" in api.review(str(tmp_path / "elsewhere" / "job"), file_id)["error"]
    )
    assert "not in job" in api.review(job, "nope")["error"]
    assert "unknown review action" in api.review_action(job, file_id, {"kind": "x"})["error"]
    assert (
        "unknown entity type"
        in api.review_action(
            job, file_id, {"kind": "add", "start": 0, "end": 2, "entity_type": "NOPE"}
        )["error"]
    )
    other = ArtifactStore(tmp_path / "out", tmp_path / "in", "fresh").job_dir
    other.mkdir()
    assert "has not run" in api.review(str(other), file_id)["error"]
