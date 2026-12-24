"""Workspace-relative path validation for worker request and artifact files."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath

from .protocol import ProtocolError


def resolve_workspace_path(
    workspace_root: Path | str,
    relative_path: str,
    *,
    must_exist: bool = True,
) -> Path:
    if not isinstance(relative_path, str) or not relative_path or "\0" in relative_path:
        raise ProtocolError(
            "unsafe_path", "workspace path must be a non-empty relative path"
        )
    if "\\" in relative_path or ":" in relative_path:
        raise ProtocolError(
            "unsafe_path", "workspace path must use safe POSIX-relative syntax"
        )
    parts = relative_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ProtocolError(
            "unsafe_path", "workspace path must not contain traversal components"
        )
    windows_path = PureWindowsPath(relative_path)
    if windows_path.is_absolute() or windows_path.drive:
        raise ProtocolError("unsafe_path", "workspace path must be relative")

    root = Path(workspace_root)
    try:
        if root.is_symlink():
            raise ProtocolError("unsafe_path", "workspace root must not be a symlink")
        resolved_root = root.resolve(strict=True)
        if not resolved_root.is_dir():
            raise ProtocolError("unsafe_path", "workspace root must be a directory")
        resolved_path = resolved_root.joinpath(*parts).resolve(strict=must_exist)
    except ProtocolError:
        raise
    except (OSError, RuntimeError) as error:
        raise ProtocolError(
            "unsafe_path", "workspace path cannot be resolved safely"
        ) from error

    try:
        resolved_path.relative_to(resolved_root)
    except ValueError as error:
        raise ProtocolError(
            "unsafe_path", "workspace path resolves outside the workspace"
        ) from error
    return resolved_path
