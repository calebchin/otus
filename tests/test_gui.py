"""P4-02: GUI settings, the jobs listing, and a window that opens no socket."""

import hashlib
import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import SENTINEL, StubJob

from otus.backends import registry
from otus.backends.registry import BackendKind
from otus.backends.stubs import StubAudioLoader, StubNERDetector, StubTranscriber
from otus.config import Stage, load_config
from otus.gui import app as gui_app
from otus.gui.api import GuiApi
from otus.gui.settings import (
    SettingsError,
    load_settings,
    prune,
    save_user_settings,
    site_settings_path,
    user_settings_path,
)
from otus.jobs import FileState, list_jobs
from otus.models import (
    FileStatus,
    ReviewState,
    RunManifest,
    SpanStatus,
    StageStatus,
    TranscriptMode,
)
from otus.review import decide, open_review
from otus.runner import run_job
from otus.store import ArtifactStore, file_id_from_hash

STATIC = Path(gui_app.__file__).parent / "static"
NOW = datetime(2026, 12, 3, tzinfo=UTC)


def _write(path: Path, raw: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw))
    return path


# --- settings (D43) --------------------------------------------------------------------------


def test_settings_paths_follow_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTUS_SITE_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert site_settings_path() == tmp_path / "cfg" / "otus" / "site.yaml"
    assert user_settings_path() == tmp_path / "cfg" / "otus" / "gui.yaml"
    monkeypatch.setenv("OTUS_SITE_CONFIG", str(tmp_path / "shared" / "site.yaml"))
    assert site_settings_path() == tmp_path / "shared" / "site.yaml"
    assert user_settings_path() == tmp_path / "cfg" / "otus" / "gui.yaml"


def test_user_values_override_site_and_paths_expand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("USER", "rev1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    site = _write(
        tmp_path / "site.yaml",
        {
            "output_dir": "/scratch/$USER/otus",
            "base_config": "/scratch/lab/base.yaml",
            "local": {"cache_dir": "~/cache"},
            "hosts": [{"name": "gpu", "ssh": "gpu1", "cache_dir": "/scratch/$USER/cache"}],
        },
    )
    user = _write(tmp_path / "gui.yaml", {"base_config": "~/mine.yaml"})
    settings = load_settings(site, user)
    assert settings.output_dir == Path("/scratch/rev1/otus")
    assert settings.base_config == tmp_path / "home" / "mine.yaml"
    assert settings.local.cache_dir == tmp_path / "home" / "cache"
    assert settings.hosts[0].cache_dir == Path("/scratch/rev1/cache")
    assert settings.hosts[0].otus_command == "otus"
    # A user host replaces the site's host list whole.
    _write(user, {"hosts": [{"name": "other", "ssh": "gpu2"}]})
    assert [h.ssh for h in load_settings(site, user).hosts] == ["gpu2"]
    assert load_settings(tmp_path / "none.yaml", tmp_path / "none2.yaml").output_dir is None


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"output_dir": "relative/otus"}, "output_dir: Value error, must be an absolute path"),
        ({"output_dir": "/scratch/$OTUS_UNSET_VAR/x"}, "not set"),
        ({"hosts": [{"name": "gpu"}]}, "hosts.0.ssh"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_bad_settings_are_refused_by_field(
    tmp_path: Path, raw: dict[str, Any], message: str
) -> None:
    with pytest.raises(SettingsError, match=message):
        load_settings(_write(tmp_path / "site.yaml", raw), tmp_path / "gui.yaml")


def test_save_writes_pruned_values_unexpanded_and_nothing_on_error(tmp_path: Path) -> None:
    site = _write(tmp_path / "site.yaml", {"hosts": [{"name": "gpu", "ssh": "gpu1"}]})
    user = tmp_path / "cfg" / "gui.yaml"
    form = {
        "output_dir": "/scratch/$USER/otus",
        "base_config": "",
        "local": {"cache_dir": ""},
        "hosts": [{"name": "", "ssh": "", "otus_command": "", "cache_dir": ""}],
    }
    save_user_settings(user, site, form)
    assert yaml.safe_load(user.read_text()) == {"output_dir": "/scratch/$USER/otus"}
    before = user.read_text()
    with pytest.raises(SettingsError):
        save_user_settings(user, site, {"output_dir": "not/absolute"})
    assert user.read_text() == before
    assert prune({"a": "", "b": {"c": None}, "d": [{}], "e": 0}) == {"e": 0}


# --- jobs listing (D40) ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    registry.register(BackendKind.AUDIO_LOADER, "default", lambda _: StubAudioLoader())
    yield


def _fid(content: bytes) -> str:
    return file_id_from_hash(hashlib.sha256(content).hexdigest())


FILES = {"x/good.wav": b"good", "x/reviewed.wav": b"reviewed", "y/bad.wav": b"bad"}


def _output(stub_job: StubJob) -> Path:
    """Two jobs: ``done`` (one file reviewed, one failed at transcribe) and
    ``partial`` (finished stages up to diarize only, then left unfinished)."""
    text = f"my aunt {SENTINEL} lived here"
    registry.register(
        BackendKind.TRANSCRIBER,
        "stub",
        lambda _: StubTranscriber(text=text, fail_on=[_fid(b"bad")]),
    )
    registry.register(BackendKind.NER, "stub", lambda _: StubNERDetector({SENTINEL: "first_name"}))
    person = {"name": "PERSON", "tag": "[PERSON_{n}]", "ner_labels": ["first_name"]}
    deid = {"entity_types": [person]}
    config = load_config(stub_job(FILES, deid=deid))
    run_job(config, "done")
    store = ArtifactStore(config.data.output_dir, config.data.input_dir, "done")
    layer, _ = open_review(store, _fid(b"reviewed"), TranscriptMode.VERBATIM)
    store.write_review(decide(layer, [layer.spans[0].id], SpanStatus.APPROVED, "r", NOW))

    run_job(load_config(stub_job(FILES, stages={"end": "diarize"}, deid=deid)), "partial")
    partial = ArtifactStore(config.data.output_dir, config.data.input_dir, "partial")
    status = partial.read_status(_fid(b"good"))
    assert status is not None
    stages = {**status.stages, Stage.DIARIZE: StageStatus.PENDING}
    partial.write_status(FileStatus.model_validate({**status.model_dump(), "stages": stages}))
    manifest = partial.read_manifest()
    assert manifest is not None
    partial.write_manifest(manifest.model_copy(update={"finished_at": None}))
    return config.data.output_dir


def test_jobs_list_files_with_status_and_review(
    stub_job: StubJob, caplog: pytest.LogCaptureFixture
) -> None:
    output = _output(stub_job)
    jobs = {job.job_id: job for job in list_jobs(output)}
    assert set(jobs) == {"done", "partial"}
    done = {f.name: f for f in jobs["done"].files}
    assert list(done) == ["x/good.wav", "x/reviewed.wav", "y/bad.wav"]
    assert (done["x/good.wav"].state, done["x/good.wav"].review) == (FileState.DONE, "not_started")
    assert done["x/reviewed.wav"].review is ReviewState.COMPLETE  # its one span approved
    bad = done["y/bad.wav"]
    assert (bad.state, bad.stage, bad.error_code, bad.review) == (
        FileState.FAILED,
        Stage.TRANSCRIBE,
        "STUB_FAILURE",
        None,
    )
    assert jobs["done"].finished_at is not None
    partial = {f.name: f for f in jobs["partial"].files}
    assert jobs["partial"].finished_at is None
    assert (partial["x/good.wav"].state, partial["x/good.wav"].stage) == (
        FileState.INCOMPLETE,
        Stage.DIARIZE,
    )
    assert partial["x/reviewed.wav"].state is FileState.DONE  # its range ends at diarize
    listing = json.dumps([job.model_dump(mode="json") for job in jobs.values()])
    assert SENTINEL not in listing and SENTINEL not in caplog.text


def test_unreadable_jobs_are_reported_and_other_folders_ignored(tmp_path: Path) -> None:
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.json").write_text("{not json")
    (tmp_path / "not-a-job").mkdir()
    (tmp_path / "stray.txt").write_text("x")
    [row] = list_jobs(tmp_path)
    assert (row.job_id, row.problem, row.files) == ("broken", "ValidationError", [])
    assert list_jobs(tmp_path / "missing") == []


def test_pending_file_before_ingest_shows_its_id(stub_job: StubJob) -> None:
    config = load_config(stub_job(FILES))
    run_job(config, "job")
    store = ArtifactStore(config.data.output_dir, config.data.input_dir, "job")
    manifest = store.read_manifest()
    assert manifest is not None
    store.write_manifest(
        RunManifest.model_validate(
            {**manifest.model_dump(), "input_hashes": {**manifest.input_hashes, "f9": "abc"}}
        )
    )
    rows = {f.file_id: f for f in list_jobs(config.data.output_dir)[0].files}
    assert (rows["f9"].name, rows["f9"].state) == ("f9", FileState.PENDING)


# --- the API and window start-up --------------------------------------------------------------


def test_api_answers_settings_and_jobs(stub_job: StubJob, tmp_path: Path) -> None:
    output = _output(stub_job)
    site = _write(tmp_path / "cfg" / "site.yaml", {"output_dir": str(output)})
    api = GuiApi(site, tmp_path / "cfg" / "gui.yaml")
    assert api.settings()["effective"]["output_dir"] == str(output)
    assert {j["job_id"] for j in api.jobs()["jobs"]} == {"done", "partial"}
    assert api.save_settings({"output_dir": "nope"})["error"].startswith("output_dir")
    assert "effective" in api.save_settings({"output_dir": str(tmp_path / "elsewhere")})
    assert api.jobs() == {"output_dirs": [str(tmp_path / "elsewhere")], "jobs": []}
    assert GuiApi(tmp_path / "a.yaml", tmp_path / "b.yaml").jobs() == {
        "output_dirs": [],
        "jobs": [],
    }


def test_window_start_up_opens_no_socket_and_guards_the_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("connect", "connect_ex", "bind"):  # restore the test guard afterwards
        monkeypatch.setattr(socket.socket, name, getattr(socket.socket, name))
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("OTUS_SITE_CONFIG", raising=False)
    seen: dict[str, Any] = {}

    def stub_window(api: GuiApi, url: str) -> int:
        seen.update(url=url, settings=api.settings(), jobs=api.jobs())
        return 0

    assert gui_app.main(stub_window) == 0
    assert seen["url"] == (STATIC / "index.html").as_uri() and seen["url"].startswith("file://")
    assert seen["jobs"] == {"output_dirs": [], "jobs": []}
    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(gui_app.NetworkBlockedError):
            tcp.bind(("127.0.0.1", 0))
        with pytest.raises(gui_app.NetworkBlockedError):
            tcp.connect(("127.0.0.1", 9))
    finally:
        tcp.close()
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("example.com", 443)


def test_page_policy_is_strict_and_page_never_uses_eval_or_html_strings() -> None:
    html = (STATIC / "index.html").read_text()
    policy = html.split('content="', 1)[1].split('"', 1)[0]
    assert "default-src 'none'" in policy and "connect-src 'none'" in policy
    assert "unsafe" not in policy and "http:" not in html and "https:" not in html
    assert "<script>" not in html and " style=" not in html  # no inline script or style
    js = (STATIC / "app.js").read_text()
    for banned in ("innerHTML", "eval(", "new Function", "insertAdjacentHTML", "fetch("):
        assert banned not in js
    assert "http" not in (STATIC / "style.css").read_text()  # no remote fonts or images


def test_library_never_imports_the_gui_or_qt() -> None:
    code = (
        "import importlib, pathlib, sys, otus\n"
        "root = pathlib.Path(otus.__file__).parent\n"
        "for f in root.rglob('*.py'):\n"
        "    parts = f.relative_to(root.parent).with_suffix('').parts\n"
        "    if parts[1:2] != ('gui',) and not {'vllm_server', '__main__'} & set(parts):\n"
        "        importlib.import_module('.'.join(p for p in parts if p != '__init__'))\n"
        "print(sorted(n for n in sys.modules if n.startswith(('otus.gui', 'PyQt6'))))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


# --- the real window (needs Qt WebEngine; run with -m gui) ------------------------------------


@pytest.mark.gui
def test_real_window_loads_jobs_through_the_bridge(
    stub_job: StubJob, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("connect", "connect_ex", "bind"):
        monkeypatch.setattr(socket.socket, name, getattr(socket.socket, name))
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    output = _output(stub_job)
    site = _write(tmp_path / "cfg" / "site.yaml", {"output_dir": str(output)})
    monkeypatch.setenv("OTUS_SITE_CONFIG", str(site))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))

    from PyQt6.QtCore import QTimer
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["otus"])  # WebEngine needs a name
    seen: dict[str, Any] = {}

    def inspect() -> None:
        [view] = [w for w in app.topLevelWidgets() if isinstance(w, QWebEngineView)]
        script = "document.getElementById('jobs').textContent"

        def got(value: Any) -> None:
            seen["page"] = value
            app.quit()

        view.page().runJavaScript(script, got)

    QTimer.singleShot(4000, inspect)
    QTimer.singleShot(15000, app.quit)  # never hang
    assert gui_app.main() == 0
    assert "done" in seen["page"] and "partial" in seen["page"]
