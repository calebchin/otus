"""P4-03: new jobs, model check and download, running, cancelling and resuming from the
GUI layer (stub backends, ``otus`` started as a real subprocess)."""

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import SENTINEL

from otus.config import PROVISIONAL_ENTITY_TYPES
from otus.gui.api import GuiApi, join_config, split_config
from otus.gui.runs import CONSOLE_LOG, PID_FILE, Runner, cache_env

FAKE_OTUS = [sys.executable, str(Path(__file__).parent / "fake_otus.py")]
PERSON = {"name": "PERSON", "tag": "[PERSON_{n}]", "ner_labels": ["first_name"]}
BASE = {
    "diarization": {"model": "stub", "llm_correction": False},
    "transcription": {"model": "stub", "modes": ["verbatim", "intended"]},
    "deid": {"ner_model": "stub", "llm_model": "stub", "entity_types": [PERSON]},
}


def _write(path: Path, raw: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw))
    return path


def _api(tmp_path: Path, base: dict[str, Any] | None = BASE, **site: Any) -> GuiApi:
    settings: dict[str, Any] = {
        "output_dir": str(tmp_path / "out"),
        "local": {"cache_dir": str(tmp_path / "cache")},
        **site,
    }
    if base is not None:
        settings["base_config"] = str(_write(tmp_path / "base.yaml", base))
    return GuiApi(
        _write(tmp_path / "site.yaml", settings), tmp_path / "gui.yaml", Runner(FAKE_OTUS)
    )


def _inputs(tmp_path: Path) -> list[str]:
    folder = tmp_path / "in"
    folder.mkdir(exist_ok=True)
    for name in ("a.wav", "b.wav", "skip.wav"):
        (folder / name).write_bytes(name.encode())
    return [str(folder / "a.wav"), str(folder / "b.wav")]


def _form(api: GuiApi, files: list[str], job_id: str = "j1", **changes: Any) -> dict[str, Any]:
    draft = api.job_draft()
    return {
        "job_id": job_id,
        "output_dir": draft["output_dir"],
        "inputs": {"files": files},
        "start": draft["start"],
        "end": draft["end"],
        "modes": draft["modes"],
        "entity_types": draft["entity_types"],
        "advanced": draft["advanced"],
        **changes,
    }


def _wait(predicate: Callable[[], Any], timeout: float = 60) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.1)
    raise AssertionError("timed out")


def _job(api: GuiApi, job_id: str = "j1") -> dict[str, Any]:
    return next(j for j in api.jobs()["jobs"] if j["job_id"] == job_id)


def _dir(api: GuiApi, job_id: str = "j1") -> str:
    """The job's folder: how the page names a job."""
    return str(_job(api, job_id)["job_dir"])


def _models(api: GuiApi, job_id: str = "j1") -> str:
    return _wait(
        lambda: (
            (m := _job(api, job_id)["models"])
            and m["state"] not in ("checking", "downloading")
            and m["state"]
        )
    )


# --- the form and the config ------------------------------------------------------------------


def test_form_fields_split_from_and_join_onto_the_advanced_yaml() -> None:
    raw = {
        **BASE,
        "data": {"input_dir": "/in", "audio_extensions": [".wav"]},
        "stages": {"end": "transcribe", "resume": True},
    }
    form, advanced = split_config(raw)
    assert form == {
        "input_dir": "/in",
        "end": "transcribe",
        "modes": ["verbatim", "intended"],
        "entity_types": [PERSON],
    }
    rest = yaml.safe_load(advanced)
    assert rest["data"] == {"audio_extensions": [".wav"]} and "entity_types" not in rest["deid"]
    assert rest["stages"] == {"resume": True}
    assert join_config(form, advanced) == raw
    with pytest.raises(Exception, match="Advanced: invalid YAML at line 1"):
        join_config({}, "a: [")
    with pytest.raises(Exception, match="Advanced: must be a YAML mapping"):
        join_config({}, "- a")


def test_draft_without_a_base_config_uses_the_provisional_entity_types(tmp_path: Path) -> None:
    draft = _api(tmp_path, base=None).job_draft()
    assert [e["name"] for e in draft["entity_types"]] == [e.name for e in PROVISIONAL_ENTITY_TYPES]
    assert draft["modes"] == ["verbatim", "intended"] and draft["advanced"] == ""


def test_new_job_from_picked_files_writes_its_config(tmp_path: Path) -> None:
    api = _api(tmp_path)
    files = _inputs(tmp_path)
    draft = api.job_draft()
    assert (draft["start"], draft["end"]) == ("ingest", "detect_phi")
    assert draft["all_stages"][0] == "ingest" and draft["all_stages"][-1] == "detect_phi"
    reply = api.save_job(_form(api, files, modes=["intended"], end="transcribe"))
    assert reply == {"job": str(tmp_path / "out" / "j1")}
    raw = yaml.safe_load((tmp_path / "out" / "j1" / "job.yaml").read_text())
    assert raw["data"] == {
        "input_dir": str(tmp_path / "in"),
        "files": files,
        "output_dir": str(tmp_path / "out"),
    }
    assert raw["transcription"] == {"model": "stub", "modes": ["intended"]}
    assert raw["stages"] == {"start": "ingest", "end": "transcribe"}
    [job] = api.jobs()["jobs"]
    assert (job["job_id"], job["has_config"], job["started_at"], job["running"]) == (
        "j1", True, None, False
    )  # fmt: skip
    # The ID is taken now; a folder job is fine under another ID.
    assert "already exists" in api.save_job(_form(api, files))["error"]
    folder = _form(api, [], job_id="j2", inputs={"folder": str(tmp_path / "in")})
    assert api.save_job(folder) == {"job": str(tmp_path / "out" / "j2")}
    assert "files" not in yaml.safe_load((tmp_path / "out" / "j2" / "job.yaml").read_text())["data"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"entity_types": [{**PERSON, "action": "erase"}]}, "deid.entity_types.0.action"),
        ({"advanced": "compute: {device: gpu9}"}, "compute.device"),
        ({"advanced": "surprise: 1"}, "surprise"),
        ({"start": "detect_phi", "end": "diarize"}, "comes after end stage"),
        ({"end": "summarize"}, "stages.end"),
        ({"job_id": "../escape"}, "job_id"),
        ({"inputs": {}}, "choose a folder or files"),
    ],
)
def test_invalid_job_is_refused_with_its_message_and_nothing_written(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    api = _api(tmp_path)
    reply = api.save_job(_form(api, _inputs(tmp_path), **changes))
    assert message in reply["error"]
    assert not (tmp_path / "out").exists()


def test_output_inside_inputs_is_refused(tmp_path: Path) -> None:
    api = _api(tmp_path, output_dir=str(tmp_path / "in" / "out"))
    assert "inside input_dir" in api.save_job(_form(api, _inputs(tmp_path)))["error"]
    for bad in ("", "relative/out"):
        reply = api.save_job(_form(api, _inputs(tmp_path), output_dir=bad))
        assert "output folder" in reply["error"]


def test_each_job_chooses_its_output_folder_and_the_list_finds_it(tmp_path: Path) -> None:
    api = _api(tmp_path)
    files = _inputs(tmp_path)
    assert api.job_draft()["output_dir"] == str(tmp_path / "out")  # the default
    other = tmp_path / "project-b"
    assert api.save_job(_form(api, files, output_dir=str(other))) == {"job": str(other / "j1")}
    # The same ID in the default folder is a different job.
    assert api.save_job(_form(api, files)) == {"job": str(tmp_path / "out" / "j1")}
    user = yaml.safe_load((tmp_path / "gui.yaml").read_text())
    assert user == {"output_dirs": [str(other)]}  # remembered once; the default is not
    api.save_job(_form(api, files, job_id="j2", output_dir=str(other)))
    assert yaml.safe_load((tmp_path / "gui.yaml").read_text()) == user
    listing = api.jobs()
    assert listing["output_dirs"] == [str(tmp_path / "out"), str(other)]
    assert sorted(j["job_dir"] for j in listing["jobs"]) == sorted(
        [str(other / "j1"), str(other / "j2"), str(tmp_path / "out" / "j1")]
    )
    draft = api.job_draft(str(other / "j1"))
    assert (draft["job_id"], draft["output_dir"]) == ("j1", str(other))
    # Saving the settings page keeps the remembered folders.
    api.save_settings({"base_config": str(tmp_path / "base.yaml")})
    assert yaml.safe_load((tmp_path / "gui.yaml").read_text())["output_dirs"] == [str(other)]
    # A folder that is not directly inside a known output folder is not a job.
    assert "known output folder" in api.check_models(str(tmp_path / "in"))["error"]


# --- models and runs ---------------------------------------------------------------------------


def test_run_is_refused_until_the_model_check_passes(tmp_path: Path) -> None:
    api = _api(tmp_path)
    advanced = yaml.safe_dump({"transcription": {"model": "no-such-model"}})
    api.save_job(_form(api, _inputs(tmp_path), advanced=advanced))
    assert "check the models" in api.run(_dir(api))["error"]
    assert api.check_models(_dir(api)) == {}
    assert _models(api) == "missing"
    assert any("no transcriber backend named" in line for line in _job(api)["models"]["lines"])
    assert "check the models" in api.run(_dir(api))["error"]
    assert not (tmp_path / "out" / "j1" / PID_FILE).exists()


def test_a_check_is_only_valid_for_the_cache_settings_it_ran_with(tmp_path: Path) -> None:
    api = _api(tmp_path)
    api.save_job(_form(api, _inputs(tmp_path)))
    api.check_models(_dir(api))
    assert _models(api) == "ready"
    api.save_settings({"local": {"cache_dir": str(tmp_path / "other-cache")}})
    assert "check the models" in api.run(_dir(api))["error"]
    assert cache_env(tmp_path / "c") == {
        "HF_HUB_CACHE": str(tmp_path / "c" / "huggingface"),
        "CRISPERWHISPER_CACHE": str(tmp_path / "c" / "crisperwhisper"),
        "OTUS_CACHE": str(tmp_path / "c" / "otus"),
    }


def test_run_cancel_resume_and_rerun_deid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    hold = tmp_path / "hold"
    hold.touch()
    monkeypatch.setenv("FAKE_OTUS_HOLD", str(hold))
    api = _api(tmp_path)
    job_dir = tmp_path / "out" / "j1"
    api.save_job(_form(api, _inputs(tmp_path)))
    api.check_models(_dir(api))
    assert _models(api) == "ready"

    # Run; progress per file and stage while it runs.
    assert api.run(_dir(api)) == {}
    assert "already running" in api.run(_dir(api))["error"]
    job = _wait(lambda: (j := _job(api)) and any(f["in_flight"] for f in j["files"]) and j)
    assert job["running"] and (job_dir / PID_FILE).is_file()
    assert {f["name"] for f in job["files"]} == {"a.wav", "b.wav"}
    assert [f["in_flight"] for f in job["files"]].count("diarize") == 1
    assert "running" in api.save_job({"edit": str(job_dir)})["error"]

    # Cancel: Ctrl-C to the run, which keeps what it finished.
    assert api.cancel(_dir(api)) == {}
    assert _wait(lambda: api.finished()) == [{"job_id": "j1", "exit_code": 130}]
    job = _job(api)
    assert (job["running"], job["exit_code"]) == (False, 130)
    assert {f["state"] for f in job["files"]} == {"incomplete"}
    assert not (job_dir / PID_FILE).exists()
    assert "not running" in api.cancel(_dir(api))["error"]

    # Run again: resumes, skipping the stages already done.
    hold.unlink()
    assert api.run(_dir(api)) == {}
    _wait(lambda: not _job(api)["running"])
    job = _job(api)
    assert job["exit_code"] == 0 and job["finished_at"] is not None
    assert {(f["state"], f["review"]) for f in job["files"]} == {("done", "not_started")}
    assert ("load_audio", "skipped") in _stage_ends(job_dir)

    # Edit the entity types and rerun deidentification only.
    draft = api.job_draft(str(job_dir))
    person = {**draft["entity_types"][0], "description": "Names of people."}
    edit = {"edit": str(job_dir), "modes": draft["modes"], "entity_types": [person],
            "advanced": draft["advanced"]}  # fmt: skip
    assert api.save_job(edit) == {"job": str(job_dir)}
    assert yaml.safe_load((job_dir / "job.yaml").read_text())["data"]["files"]  # inputs kept
    assert "check the models" in api.run(_dir(api), rerun_deid=True)["error"]  # config changed
    api.check_models(_dir(api))
    assert _models(api) == "ready"
    assert api.run(_dir(api), rerun_deid=True) == {}
    _wait(lambda: not _job(api)["running"])
    assert _job(api)["exit_code"] == 0
    assert set(_stage_ends(job_dir)) == {("detect_phi", "done")}

    shown = json.dumps(api.jobs()) + (job_dir / CONSOLE_LOG).read_text()
    assert SENTINEL not in shown and SENTINEL not in caplog.text


def _stage_ends(job_dir: Path) -> list[tuple[str, str]]:
    """(stage, status) of each stage_end in the newest run log."""
    log = sorted((job_dir / "logs").glob("run-*.jsonl"))[-1]
    events = [json.loads(line) for line in log.read_text().splitlines()]
    return [(e["stage"], e["status"]) for e in events if e["event"] == "stage_end"]


def test_a_setup_error_is_shown_from_the_console(tmp_path: Path) -> None:
    api = _api(tmp_path)
    files = _inputs(tmp_path)
    api.save_job(_form(api, files))
    api.check_models(_dir(api))
    assert _models(api) == "ready"
    Path(files[0]).unlink()  # a listed file is gone when the run starts
    api.run(_dir(api))
    _wait(lambda: not _job(api)["running"])
    job = _job(api)
    assert job["exit_code"] == 2
    assert any("does not exist" in line for line in job["console"])
    assert job["files"] == [] and job["started_at"] is None
