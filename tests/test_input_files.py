"""P4-01: processing selected input files (D39)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from conftest import StubJob
from pydantic import ValidationError
from typer.testing import CliRunner

from otus import runner
from otus.backends import registry
from otus.backends.registry import BackendKind
from otus.backends.stubs import StubAudioLoader
from otus.cli import app
from otus.config import DataConfig, load_config
from otus.runner import JobSetupError, discover_inputs, run_job
from otus.store import ArtifactStore

EXTS = [".wav", ".m4a"]


def _inputs(root: Path) -> Path:
    for name, content in {
        "z.wav": b"1",
        "sub/a.WAV": b"2",
        "sub/b.m4a": b"3",
        "n.txt": b"4",
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return root


def test_files_are_made_absolute_under_input_dir(tmp_path: Path) -> None:
    data = DataConfig(
        input_dir=tmp_path / "in",
        output_dir=tmp_path / "out",
        files=[Path("sub/a.wav"), tmp_path / "in" / "z.wav"],
    )
    assert data.files == [tmp_path / "in" / "sub" / "a.wav", tmp_path / "in" / "z.wav"]
    assert DataConfig(input_dir=tmp_path, output_dir=tmp_path / "o").files is None
    with pytest.raises(ValidationError):
        DataConfig(input_dir=tmp_path, output_dir=tmp_path / "o", files=[])


def test_only_listed_files_are_discovered_and_hashed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _inputs(tmp_path / "in")
    hashed: list[Path] = []
    real = runner.hash_file
    monkeypatch.setattr(runner, "hash_file", lambda p: hashed.append(p) or real(p))
    found = discover_inputs(root, EXTS, [root / "z.wav", root / "sub" / ".." / "sub" / "a.WAV"])
    assert [f.path for f in found.files] == [root / "sub" / "a.WAV", root / "z.wav"]
    assert sorted(hashed) == [root / "sub" / "a.WAV", root / "z.wav"]
    # Listing a file twice processes it once.
    assert len(discover_inputs(root, EXTS, [root / "z.wav", root / "z.wav"]).files) == 1


def test_without_files_the_whole_folder_is_discovered(tmp_path: Path) -> None:
    root = _inputs(tmp_path / "in")
    assert len(discover_inputs(root, EXTS).files) == len(discover_inputs(root, EXTS, None).files)
    assert len(discover_inputs(root, EXTS).files) == 3


@pytest.mark.parametrize(
    ("listed", "message"),
    [
        ("missing.wav", "does not exist"),
        ("sub", "does not exist or is not a file"),
        ("n.txt", "allowed audio extension"),
        ("../outside.wav", "not inside input_dir"),
    ],
)
def test_bad_listed_files_fail_setup_naming_the_path(
    tmp_path: Path, listed: str, message: str
) -> None:
    root = _inputs(tmp_path / "in")
    (tmp_path / "outside.wav").write_bytes(b"5")
    with pytest.raises(JobSetupError, match=message) as info:
        discover_inputs(root, EXTS, [root / listed])
    assert Path(listed).name in str(info.value)


# --- through a job and the CLI ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    registry.register(BackendKind.AUDIO_LOADER, "default", lambda _: StubAudioLoader())
    yield


FILES = {"x/one.wav": b"one", "x/two.wav": b"two", "y/three.wav": b"three"}


def _exports(stub_job: StubJob, job_id: str, **data: object) -> list[str]:
    config = load_config(stub_job(FILES, stages={"end": "assign_speakers"}, data=data))
    summary = run_job(config, job_id)
    assert not summary.failed
    store = ArtifactStore(config.data.output_dir, config.data.input_dir, job_id)
    return sorted(
        {
            p.parent.relative_to(store.transcripts_dir).as_posix()
            for p in store.transcripts_dir.rglob("*.words.tsv")
        }
    )


def test_a_selected_file_exports_where_its_folder_run_puts_it(stub_job: StubJob) -> None:
    whole = _exports(stub_job, "whole")
    one = _exports(stub_job, "one", files=["x/two.wav"])
    assert len(whole) == 3 and len(one) == 1
    assert one[0] in whole and one[0].startswith("x/two-")


def test_cli_file_flag_resolves_against_the_current_folder(
    stub_job: StubJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = stub_job(FILES)
    input_dir = Path(load_config(config).data.input_dir)
    monkeypatch.chdir(input_dir / "x")
    args = ["--file", "one.wav", "--file", str(input_dir / "y" / "three.wav")]
    result = CliRunner().invoke(app, ["run", "--config", str(config), "--dry-run", *args])
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(result.stdout)["data"]["files"] == [
        str(input_dir / "x" / "one.wav"),
        str(input_dir / "y" / "three.wav"),
    ]


def test_cli_missing_file_exits_2_naming_it(stub_job: StubJob) -> None:
    config = stub_job(FILES)
    missing = Path(load_config(config).data.input_dir) / "x" / "missing.wav"
    result = CliRunner().invoke(app, ["run", "--config", str(config), "--file", str(missing)])
    assert result.exit_code == 2
    assert "x/missing.wav" in result.stderr and "does not exist" in result.stderr
