"""Running ``otus`` for the GUI as subprocesses (D28, D42, D44): model check and download,
and job runs that outlive the window.

A run starts in its own session, so closing the window does not stop it; its PID goes
to ``<job>/run.pid`` so a later window can see it is still running and cancel it. Its
console output (log events and setup messages, never transcript text, hard rule 1) goes
to ``<job>/console.log``. Cancel sends Ctrl-C (SIGINT) to its process group; completed
stages are kept, so Run resumes.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from otus.store import atomic_writer

PID_FILE = "run.pid"
CONSOLE_LOG = "console.log"
JOB_CONFIG = "job.yaml"

LOCAL_OTUS = [sys.executable, "-m", "otus"]
"""otus from the GUI's own environment, so both are the same version."""


def cache_env(cache_dir: Path | None) -> dict[str, str]:
    """The D44 cache variables for a machine's ``cache_dir`` (none when unset). The same
    for check, download and run, so a check stays valid for the run."""
    if cache_dir is None:
        return {}
    return {
        "HF_HUB_CACHE": str(cache_dir / "huggingface"),
        "CRISPERWHISPER_CACHE": str(cache_dir / "crisperwhisper"),
        "OTUS_CACHE": str(cache_dir / "otus"),
    }


class ModelState(StrEnum):
    """Where a job's model check stands."""

    CHECKING = "checking"
    DOWNLOADING = "downloading"
    READY = "ready"  # check passed: Run is enabled
    MISSING = "missing"  # check failed: Download is offered
    DOWNLOAD_FAILED = "download_failed"


@dataclass(frozen=True)
class ModelCheck:
    """The latest model check or download for one job."""

    state: ModelState
    env: dict[str, str]
    lines: list[str] = field(default_factory=list)
    """``otus models`` output: model labels and states only."""


class RunError(Exception):
    """A run, check or download cannot start; the message is shown as is."""


class Runner:
    """Starts and tracks ``otus`` subprocesses for jobs in one output folder."""

    def __init__(self, otus: list[str] | None = None) -> None:
        self.otus = otus or LOCAL_OTUS
        self._procs: dict[Path, subprocess.Popen[bytes]] = {}
        self._exits: dict[Path, int] = {}
        self._checks: dict[Path, ModelCheck] = {}

    # --- models (D42) ------------------------------------------------------------------

    def model_check(self, job_dir: Path) -> ModelCheck | None:
        """The job's latest check, or None if it has not been checked since its config
        last changed."""
        return self._checks.get(job_dir)

    def forget_check(self, job_dir: Path) -> None:
        """Call when the job's config changes: Run then needs a new check."""
        self._checks.pop(job_dir, None)

    def check_models(self, job_dir: Path, env: dict[str, str]) -> None:
        """Start ``otus models check`` in the background."""
        self._models(job_dir, env, download=False)

    def download_models(self, job_dir: Path, env: dict[str, str]) -> None:
        """Start ``otus models download``, then check again."""
        self._models(job_dir, env, download=True)

    def _models(self, job_dir: Path, env: dict[str, str], *, download: bool) -> None:
        current = self._checks.get(job_dir)
        if current and current.state in (ModelState.CHECKING, ModelState.DOWNLOADING):
            raise RunError("a model check or download is already running for this job")
        state = ModelState.DOWNLOADING if download else ModelState.CHECKING
        self._checks[job_dir] = ModelCheck(state, env)
        threading.Thread(
            target=self._models_task, args=(job_dir, env, download), daemon=True
        ).start()

    def _models_task(self, job_dir: Path, env: dict[str, str], download: bool) -> None:
        config = str(job_dir / JOB_CONFIG)
        lines: list[str] = []
        if download:
            code, lines = self._capture(["models", "download", "--config", config], env)
            if code != 0:
                self._checks[job_dir] = ModelCheck(ModelState.DOWNLOAD_FAILED, env, lines)
                return
        code, checked = self._capture(["models", "check", "--config", config], env)
        state = ModelState.READY if code == 0 else ModelState.MISSING
        self._checks[job_dir] = ModelCheck(state, env, lines + checked)

    def _capture(self, args: list[str], env: dict[str, str]) -> tuple[int, list[str]]:
        try:
            done = subprocess.run(
                [*self.otus, *args],
                env={**os.environ, **env},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            return -1, [f"cannot start otus ({type(exc).__name__})"]
        return done.returncode, (done.stdout + done.stderr).splitlines()

    # --- runs (D28) --------------------------------------------------------------------

    def start(
        self, job_dir: Path, job_id: str, env: dict[str, str], *, from_stage: str | None = None
    ) -> None:
        """Start ``otus run`` for the job. Refused unless its model check passed with
        the same cache settings, or while it is already running."""
        check = self._checks.get(job_dir)
        if check is None or check.state is not ModelState.READY or check.env != env:
            raise RunError("check the models before running this job")
        if self.running(job_dir):
            raise RunError("this job is already running")
        args = ["run", "--config", str(job_dir / JOB_CONFIG), "--job-id", job_id]
        if from_stage is not None:
            args += ["--start", from_stage]
        with (job_dir / CONSOLE_LOG).open("ab") as console:
            proc = subprocess.Popen(
                [*self.otus, *args],
                cwd=job_dir,
                env={**os.environ, **env},
                stdin=subprocess.DEVNULL,
                stdout=console,
                stderr=console,
                start_new_session=True,  # survives the window; Cancel signals its group
            )
        self._procs[job_dir] = proc
        self._exits.pop(job_dir, None)
        with atomic_writer(job_dir / PID_FILE) as f:
            f.write(f"{proc.pid}\n")

    def running(self, job_dir: Path) -> bool:
        """Whether a run of the job is in progress (started by this window or an earlier
        one)."""
        self._reap()
        if job_dir in self._procs:
            return True
        pid = self._pid(job_dir)
        if pid is None:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            (job_dir / PID_FILE).unlink(missing_ok=True)
            return False
        except PermissionError:  # another user's process now has that PID
            return False
        return True

    def cancel(self, job_dir: Path) -> None:
        """Send Ctrl-C to the job's run; it stops after saving what it finished."""
        pid = self._procs[job_dir].pid if job_dir in self._procs else self._pid(job_dir)
        if pid is None or not self.running(job_dir):
            raise RunError("this job is not running")
        with contextlib.suppress(ProcessLookupError):  # it ended meanwhile
            os.killpg(pid, signal.SIGINT)

    def exit_code(self, job_dir: Path) -> int | None:
        """How this window's last run of the job ended, if it has."""
        self._reap()
        return self._exits.get(job_dir)

    def finished(self) -> list[tuple[Path, int]]:
        """Runs started by this window that ended since the last call."""
        return self._reap()

    def _reap(self) -> list[tuple[Path, int]]:
        ended = []
        for job_dir, proc in list(self._procs.items()):
            code = proc.poll()
            if code is None:
                continue
            del self._procs[job_dir]
            self._exits[job_dir] = code
            (job_dir / PID_FILE).unlink(missing_ok=True)
            ended.append((job_dir, code))
        return ended

    @staticmethod
    def _pid(job_dir: Path) -> int | None:
        # shortcut: a PID file left by a run that ended while no window was open could
        # match a newer process with the same PID; check the process command line if
        # that ever happens in practice.
        try:
            return int((job_dir / PID_FILE).read_text().strip())
        except (OSError, ValueError):
            return None


def console_tail(job_dir: Path, n_lines: int = 5) -> list[str]:
    """The last lines of a run's console output (setup errors are printed there)."""
    try:
        text = (job_dir / CONSOLE_LOG).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-n_lines:]
