"""What the GUI page can ask Python for. Plain Python, so it is tested without Qt; the
Qt bridge in ``otus.gui.app`` only passes JSON to and from these methods.

Answers carry settings, paths, IDs and statuses only, never transcript text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from otus.gui.settings import (
    SettingsError,
    load_settings,
    read_raw,
    save_user_settings,
)
from otus.jobs import list_jobs


class GuiApi:
    """The page's view of settings and jobs."""

    def __init__(self, site: Path, user: Path) -> None:
        self.site = site
        self.user = user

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
        """Save the user's settings; on a problem, nothing is written."""
        try:
            effective = save_user_settings(self.user, self.site, user_raw)
        except SettingsError as exc:
            return {"error": str(exc)}
        return {"effective": effective.model_dump(mode="json")}

    def jobs(self) -> dict[str, Any]:
        """The jobs in the configured output folder."""
        try:
            settings = load_settings(self.site, self.user)
        except SettingsError as exc:
            return {"error": str(exc), "jobs": []}
        if settings.output_dir is None:
            return {"output_dir": None, "jobs": []}
        jobs = list_jobs(settings.output_dir)
        return {
            "output_dir": str(settings.output_dir),
            "jobs": [job.model_dump(mode="json") for job in jobs],
        }
