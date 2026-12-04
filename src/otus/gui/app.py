"""The desktop window (D26): a Qt WebEngine view of local files, talking to Python over
QWebChannel. No HTTP server and no socket: the page is loaded from ``file://``, its
content security policy refuses scripts other than our own files, ``eval``, and any
network request, and the bridge is Qt's in-process channel.

Qt is imported only when the window opens, so the rest of ``otus.gui`` (and its tests)
needs no display.
"""

from __future__ import annotations

import json
import signal
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from otus.gui.api import GuiApi
from otus.gui.settings import site_settings_path, user_settings_path

STATIC = Path(__file__).parent / "static"

_LOCAL_HOSTS = frozenset({None, "", "localhost", "127.0.0.1", "::1"})


class NetworkBlockedError(OSError):
    """The GUI process tried to open a network socket."""


def install_network_guard() -> None:
    """Make every non-Unix socket connect or bind, and every remote name lookup, in this
    process fail (hard rule 4). Covers Python code (ours and libraries'), so a library
    that quietly starts a server fails loudly. Native code such as Qt WebEngine is
    covered by the page's content security policy instead. Subprocesses (``ssh``,
    ``otus run``) are unaffected."""
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_bind, real_getaddrinfo = socket.socket.bind, socket.getaddrinfo

    def check(sock: socket.socket) -> None:
        if sock.family != socket.AF_UNIX:
            raise NetworkBlockedError("network sockets are blocked in the otus GUI")

    def connect(self: socket.socket, address: Any) -> None:
        check(self)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        check(self)
        return real_connect_ex(self, address)

    def bind(self: socket.socket, address: Any) -> None:
        check(self)
        real_bind(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in _LOCAL_HOSTS:
            raise socket.gaierror("name lookups are blocked in the otus GUI")
        return real_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = connect  # type: ignore[method-assign,assignment]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign,assignment]
    socket.socket.bind = bind  # type: ignore[method-assign,assignment]
    socket.getaddrinfo = getaddrinfo


def page_url() -> str:
    """The page's ``file://`` URL. Always a ``file://`` URL, never a bare path."""
    return (STATIC / "index.html").as_uri()


OpenWindow = Callable[[GuiApi, str], int]


def main(open_window: OpenWindow | None = None) -> int:
    """Run the GUI until its window closes; returns the exit code. ``open_window`` is
    replaced in tests by a stub that needs no display."""
    install_network_guard()
    # Runs inherit an ignored SIGINT (e.g. when the window was started with `&` from a
    # script), which would make Cancel do nothing; the default also lets Ctrl-C in the
    # terminal close the window.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    api = GuiApi(site_settings_path(), user_settings_path())
    return (open_window or _open_qt_window)(api, page_url())


def _answer(call: Callable[[], Any]) -> str:
    """Run one API call for the page and return JSON. Unexpected errors are reported by
    type only, so no value can leak into the page or a console."""
    try:
        return json.dumps(call())
    except Exception as exc:
        return json.dumps({"error": f"unexpected error ({type(exc).__name__})"})


_ENDED = {
    0: "finished",
    1: "finished; some files failed",
    130: "was cancelled",
    2: "could not start",
}


def _open_qt_window(api: GuiApi, url: str) -> int:
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QObject, QTimer, QUrl, pyqtSlot
    from PyQt6.QtGui import QDesktopServices
    from PyQt6.QtWebChannel import QWebChannel
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication, QFileDialog, QStyle, QSystemTrayIcon

    # A program name only: Qt WebEngine aborts on an empty list, and Qt must not see
    # otus' own command-line arguments.
    app: QCoreApplication = QApplication.instance() or QApplication(sys.argv[:1] or ["otus"])
    profile = QWebEngineProfile()  # off the record: no disk cache, cookies or history
    page = QWebEnginePage(profile)
    view = QWebEngineView()

    class Bridge(QObject):
        """The page's ``otus`` object; every slot takes and returns JSON text."""

        @pyqtSlot(result="QString")
        def settings(self) -> str:
            return _answer(api.settings)

        @pyqtSlot(str, result="QString")
        def saveSettings(self, data: str) -> str:
            return _answer(lambda: api.save_settings(json.loads(data)))

        @pyqtSlot(result="QString")
        def jobs(self) -> str:
            return _answer(api.jobs)

        @pyqtSlot(str, result="QString")
        def jobDraft(self, job_id: str) -> str:
            return _answer(lambda: api.job_draft(job_id or None))

        @pyqtSlot(str, result="QString")
        def saveJob(self, data: str) -> str:
            return _answer(lambda: api.save_job(json.loads(data)))

        @pyqtSlot(str, result="QString")
        def checkModels(self, job_id: str) -> str:
            return _answer(lambda: api.check_models(job_id))

        @pyqtSlot(str, result="QString")
        def downloadModels(self, job_id: str) -> str:
            return _answer(lambda: api.download_models(job_id))

        @pyqtSlot(str, bool, result="QString")
        def runJob(self, job_id: str, rerun_deid: bool) -> str:
            return _answer(lambda: api.run(job_id, rerun_deid))

        @pyqtSlot(str, result="QString")
        def cancelJob(self, job_id: str) -> str:
            return _answer(lambda: api.cancel(job_id))

        @pyqtSlot(str, str, result="QString")
        def review(self, job: str, file_id: str) -> str:
            return _answer(lambda: api.review(job, file_id))

        @pyqtSlot(str, str, str, result="QString")
        def reviewAction(self, job: str, file_id: str, data: str) -> str:
            return _answer(lambda: api.review_action(job, file_id, json.loads(data)))

        @pyqtSlot(str, str, result="QString")
        def openExport(self, job: str, file_id: str) -> str:
            def open_folder() -> dict[str, Any]:
                reply = api.export_folder(job, file_id)
                if "path" in reply:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(reply["path"]))
                return reply

            return _answer(open_folder)

        @pyqtSlot(str, result="QString")
        def pickFiles(self, title: str) -> str:
            paths, _ = QFileDialog.getOpenFileNames(
                view, title, "", "Audio (*.wav *.m4a *.mp3);;All files (*)"
            )
            return json.dumps({"paths": paths})

        @pyqtSlot(str, result="QString")
        def pickFolder(self, title: str) -> str:
            return json.dumps({"path": QFileDialog.getExistingDirectory(view, title) or None})

        @pyqtSlot(str, result="QString")
        def pickFile(self, title: str) -> str:
            path, _ = QFileDialog.getOpenFileName(view, title, "", "YAML (*.yaml *.yml)")
            return json.dumps({"path": path or None})

    bridge = Bridge()
    channel = QWebChannel(page)
    channel.registerObject("otus", bridge)
    page.setWebChannel(channel)
    view.setPage(page)
    view.setWindowTitle("otus")
    view.resize(1100, 800)
    view.load(QUrl(url))
    view.show()

    # A desktop notification when a run started here ends (job IDs only).
    tray = QSystemTrayIcon(app.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))  # type: ignore[attr-defined]
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray.show()

    def notify() -> None:
        for run in api.finished():
            text = f"Job {run['job_id']} {_ENDED.get(run['exit_code'], 'stopped with an error')}"
            if tray.isVisible():
                tray.showMessage("otus", text)
            QApplication.alert(view)

    timer = QTimer()
    timer.timeout.connect(notify)
    timer.start(2000)
    code: int = app.exec()
    for obj in (view, page, profile):  # the page must go before its profile
        sip.delete(obj)
    return code
