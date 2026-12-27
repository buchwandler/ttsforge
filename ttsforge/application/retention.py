"""Atomic storage for the project-level audio-retention preference."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import cast

from .models import RetentionPolicy

_SCHEMA = "ttsforge-audio-retention-v1"
_FILENAME = "audio-retention.json"
_POLICIES = frozenset({"final", "rendered", "all"})


def _preference_path(project_root: Path) -> Path:
    return project_root / _FILENAME


def load_retention_preference(project_root: Path) -> RetentionPolicy | None:
    """Load a saved preference, rejecting malformed or non-regular files."""
    path = _preference_path(project_root)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(
            f"Cannot inspect audio-retention preference {path}: {error}"
        ) from error

    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Audio-retention preference is not a regular file: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(
            f"Cannot read audio-retention preference {path}: {error}"
        ) from error

    if not isinstance(value, dict) or value.get("schema") != _SCHEMA:
        raise ValueError(
            f"Audio-retention preference has an unsupported schema: {path}"
        )
    policy = value.get("policy")
    if policy not in _POLICIES:
        raise ValueError(f"Audio-retention preference has an invalid policy: {path}")
    return cast(RetentionPolicy, policy)


def save_retention_preference(project_root: Path, policy: RetentionPolicy) -> Path:
    """Atomically persist a confirmed project-level retention preference."""
    if policy not in _POLICIES:
        raise ValueError(f"Unsupported audio-retention policy: {policy!r}")

    project_root.mkdir(parents=True, exist_ok=True)
    path = _preference_path(project_root)
    load_retention_preference(project_root)
    payload = json.dumps({"schema": _SCHEMA, "policy": policy}, indent=2) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{_FILENAME}.", suffix=".tmp", dir=project_root
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        try:
            directory_descriptor = os.open(project_root, os.O_RDONLY)
        except OSError:
            return path
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    finally:
        temporary_path.unlink(missing_ok=True)
    return path
