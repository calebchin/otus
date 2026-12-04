"""GUI settings: a site file written by the install, overridden by the user's own file (D43).

Both are YAML on the lab workstation and need no sudo:

- site file: ``$OTUS_SITE_CONFIG``, else ``$XDG_CONFIG_HOME/otus/site.yaml``
  (``~/.config/otus/site.yaml`` when ``XDG_CONFIG_HOME`` is unset);
- user file: ``gui.yaml`` in the same default folder. The settings page edits only this,
  and the GUI adds each new job's output folder to its ``output_dirs``.

User values override site values key by key (sections merge; the ``hosts`` list is
replaced whole). ``$VAR`` and ``~`` in paths are expanded here, on the lab workstation,
so only absolute paths ever reach a GPU host.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from otus.store import atomic_writer


class SettingsError(Exception):
    """A settings file cannot be read, or its values are invalid. Messages hold field
    paths and file names only."""


def _expand(value: str) -> str:
    expanded = os.path.expanduser(os.path.expandvars(value))
    if "$" in expanded:
        raise ValueError("uses an environment variable that is not set")
    return expanded


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Machine(_Model):
    """Settings for one machine that runs jobs."""

    cache_dir: Path | None = None
    """Where this machine keeps model weights (D44); None means otus' defaults."""

    @field_validator("cache_dir", mode="before")
    @classmethod
    def _absolute(cls, value: Any) -> Any:
        return _absolute_path(value)


class Host(Machine):
    """A GPU workstation reached over SSH (D27)."""

    name: str = Field(min_length=1)
    ssh: str = Field(min_length=1)
    """The host as ``ssh`` knows it (a name from ``~/.ssh/config`` or a host name)."""
    otus_command: str = "otus"
    """The command that runs otus on the host."""

    @field_validator("otus_command", mode="before")
    @classmethod
    def _expand_command(cls, value: Any) -> Any:
        return _expand(value) if isinstance(value, str) else value


class GuiSettings(_Model):
    """The effective GUI settings."""

    output_dir: Path | None = None
    """The default output folder for new jobs; each job may choose another. Must be on
    the shared file system for GPU-host runs."""
    output_dirs: list[Path] = []
    """Other output folders jobs were created in, remembered so the jobs list finds
    them. Written by the GUI, not the settings page."""
    base_config: Path | None = None
    """The job config new jobs start from."""
    local: Machine = Machine()
    hosts: list[Host] = []

    @field_validator("output_dir", "base_config", mode="before")
    @classmethod
    def _absolute(cls, value: Any) -> Any:
        return _absolute_path(value)

    @field_validator("output_dirs", mode="before")
    @classmethod
    def _all_absolute(cls, value: Any) -> Any:
        return [_absolute_path(v) for v in value] if isinstance(value, list) else value


def _absolute_path(value: Any) -> Any:
    if not isinstance(value, str | Path):
        return value
    path = Path(_expand(str(value)))
    if not path.is_absolute():
        raise ValueError("must be an absolute path")
    return path


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "otus"


def site_settings_path() -> Path:
    """The site file's path."""
    override = os.environ.get("OTUS_SITE_CONFIG")
    return Path(override).expanduser() if override else _config_home() / "site.yaml"


def user_settings_path() -> Path:
    """The user's own settings file."""
    return _config_home() / "gui.yaml"


def read_raw(path: Path) -> dict[str, Any]:
    """A settings file as a mapping; empty if the file does not exist."""
    if not path.is_file():
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SettingsError(f"{path.name}: cannot be read ({type(exc).__name__})") from None
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SettingsError(f"{path.name}: must be a YAML mapping")
    return raw


def merge(site: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    """User values over site values; nested sections merge, lists are replaced."""
    merged = dict(site)
    for key, value in user.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def validate(raw: dict[str, Any]) -> GuiSettings:
    """Validate a settings mapping; raises ``SettingsError`` listing each bad field."""
    try:
        return GuiSettings.model_validate(raw)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}"
            for err in exc.errors(include_input=False, include_url=False)
        ]
        raise SettingsError("; ".join(problems)) from None


def load_settings(site: Path, user: Path) -> GuiSettings:
    """The effective settings from the site and user files."""
    return validate(merge(read_raw(site), read_raw(user)))


def prune(raw: Any) -> Any:
    """Drop empty values (``""``, None, empty sections and lists): an empty field on the
    settings page means "use the site value"."""
    if isinstance(raw, dict):
        pruned = {k: prune(v) for k, v in raw.items()}
        return {k: v for k, v in pruned.items() if v not in ("", None, {}, [])}
    if isinstance(raw, list):
        return [v for v in (prune(item) for item in raw) if v not in ("", None, {}, [])]
    return raw


def save_user_settings(path: Path, site: Path, user_raw: dict[str, Any]) -> GuiSettings:
    """Prune, check the result together with the site file, then write the user file
    atomically, as entered (variables unexpanded). Returns the new effective settings."""
    user_raw = prune(user_raw)
    effective = validate(merge(read_raw(site), user_raw))
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_writer(path) as f:
        yaml.safe_dump(user_raw, f, sort_keys=False)
    return effective


def remember_output_dir(path: Path, site: Path, folder: Path) -> None:
    """Add ``folder`` to the user file's remembered output folders."""
    raw = read_raw(path)
    save_user_settings(
        path, site, {**raw, "output_dirs": [*raw.get("output_dirs", []), str(folder)]}
    )
