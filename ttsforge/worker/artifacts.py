"""Authoritative Readio artifact manifests and safe byte verification."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath
from typing import cast

from ..application.models import WorkflowPlanView
from .protocol import JsonObject

_MANIFEST_SCHEMA = "ttsforge-artifact-manifest"
_MANIFEST_VERSION = 1
_MANIFEST_KEYS = {
    "schema",
    "version",
    "request_hash",
    "runtime_fingerprint",
    "workflow_state",
    "portability",
    "import_supported",
    "scope",
    "files",
    "manifest_hash",
}
_FILE_KEYS = {"path", "size_bytes", "sha256", "role", "owner", "portability"}
_OPTIONAL_FILE_KEYS = {"specialist_state"}


class ArtifactManifestError(ValueError):
    """A Readio-owned artifact reference cannot be safely inventoried."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def build_artifact_manifest(
    workflow: WorkflowPlanView,
    workspace_root: Path,
    *,
    request_hash: str,
    runtime_fingerprint: str,
    workflow_state: JsonObject,
) -> JsonObject:
    """Hash only files named by Readio's public workflow artifact references."""
    root = _workspace_root(workspace_root)
    refs = [
        artifact
        for step in workflow.steps
        for artifact in (*step.inputs, *step.outputs)
    ]
    if not refs:
        raise ArtifactManifestError(
            "artifact_inventory_unavailable",
            "Readio returned no authoritative artifact references for this workflow.",
        )

    files: dict[str, JsonObject] = {}
    for artifact in refs:
        if not artifact.kind or not artifact.owner:
            raise ArtifactManifestError(
                "artifact_reference_incomplete",
                "Readio artifact references must include kind and owner.",
            )
        relative_path = _reference_path(root, artifact.path)
        details = _file_details(root, relative_path)
        record: JsonObject = {
            "path": relative_path.as_posix(),
            "size_bytes": details["size_bytes"],
            "sha256": details["sha256"],
            "role": artifact.kind,
            "owner": artifact.owner,
            "portability": "unknown",
        }
        if artifact.state is not None:
            record["specialist_state"] = artifact.state
        path = relative_path.as_posix()
        previous = files.get(path)
        if previous is not None and previous != record:
            raise ArtifactManifestError(
                "artifact_owner_conflict",
                "Readio assigned conflicting ownership to one artifact path.",
            )
        files[path] = record

    manifest: JsonObject = {
        "schema": _MANIFEST_SCHEMA,
        "version": _MANIFEST_VERSION,
        "request_hash": request_hash,
        "runtime_fingerprint": runtime_fingerprint,
        "workflow_state": workflow_state,
        "scope": "readio_workflow_artifact_references",
        "portability": "unknown",
        "import_supported": False,
        "files": [files[path] for path in sorted(files)],
    }
    manifest["manifest_hash"] = _identity_hash(manifest)
    return manifest


def verify_artifact_manifest(
    manifest: JsonObject,
    workspace_root: Path,
    *,
    request_hash: str,
    runtime_fingerprint: str,
) -> JsonObject:
    """Verify manifest identity and listed bytes without granting import portability."""
    if (
        manifest.get("schema") != _MANIFEST_SCHEMA
        or type(manifest.get("version")) is not int
        or manifest.get("version") != _MANIFEST_VERSION
        or set(manifest) != _MANIFEST_KEYS
    ):
        raise ArtifactManifestError(
            "artifact_manifest_invalid",
            "Artifact manifest schema, version, or fields are unsupported.",
        )
    if (
        manifest.get("portability") != "unknown"
        or manifest.get("import_supported") is not False
    ):
        raise ArtifactManifestError(
            "artifact_portability_unknown",
            "Readio has not authorized portable artifact import.",
        )
    if manifest.get("request_hash") != request_hash:
        raise ArtifactManifestError(
            "artifact_request_mismatch",
            "Artifact manifest belongs to a different request.",
        )
    if manifest.get("runtime_fingerprint") != runtime_fingerprint:
        raise ArtifactManifestError(
            "artifact_runtime_mismatch",
            "Artifact manifest belongs to a different runtime.",
        )
    manifest_hash = manifest.get("manifest_hash")
    unsigned = {key: value for key, value in manifest.items() if key != "manifest_hash"}
    if not isinstance(manifest_hash, str) or _identity_hash(unsigned) != manifest_hash:
        raise ArtifactManifestError(
            "artifact_manifest_corrupt",
            "Artifact manifest hash does not match its contents.",
        )

    raw_files = manifest.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise ArtifactManifestError(
            "artifact_manifest_invalid",
            "Artifact manifest must list at least one file.",
        )
    root = _workspace_root(workspace_root)
    seen: set[str] = set()
    for index, value in enumerate(raw_files):
        record = _object(value, f"files[{index}]")
        if not _FILE_KEYS.issubset(record) or set(record).difference(
            _FILE_KEYS | _OPTIONAL_FILE_KEYS
        ):
            raise ArtifactManifestError(
                "artifact_manifest_invalid",
                f"files[{index}] has missing or unexpected fields.",
            )
        if record.get("portability") != "unknown":
            raise ArtifactManifestError(
                "artifact_portability_unknown",
                "Readio has not authorized portable artifact import.",
            )
        relative_path = _manifest_path(record.get("path"), f"files[{index}].path")
        key = relative_path.as_posix()
        if key in seen:
            raise ArtifactManifestError(
                "artifact_manifest_invalid",
                "Artifact manifest contains duplicate paths.",
            )
        seen.add(key)
        owner = record.get("owner")
        role = record.get("role")
        size_bytes = record.get("size_bytes")
        digest = record.get("sha256")
        if not isinstance(owner, str) or not owner:
            raise ArtifactManifestError(
                "artifact_manifest_invalid", f"files[{index}].owner must be non-empty."
            )
        if not isinstance(role, str) or not role:
            raise ArtifactManifestError(
                "artifact_manifest_invalid", f"files[{index}].role must be non-empty."
            )
        if type(size_bytes) is not int or size_bytes < 0:
            raise ArtifactManifestError(
                "artifact_manifest_invalid",
                f"files[{index}].size_bytes must be non-negative.",
            )
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            raise ArtifactManifestError(
                "artifact_manifest_invalid",
                f"files[{index}].sha256 must be a SHA-256 identity.",
            )
        actual = _file_details(root, relative_path)
        if actual["size_bytes"] != size_bytes or actual["sha256"] != digest:
            raise ArtifactManifestError(
                "artifact_corrupt",
                f"Artifact bytes do not match manifest path {key!r}.",
            )

    return {
        "manifest_hash_valid": True,
        "files_match_manifest": True,
        "file_count": len(seen),
        "manifest_hash": manifest_hash,
        "portability": "unknown",
        "import_supported": False,
    }


def _reference_path(root: Path, value: Path | None) -> PurePosixPath:
    if value is None:
        raise ArtifactManifestError(
            "artifact_reference_incomplete",
            "Readio returned an artifact reference without a file path.",
        )
    candidate = value if value.is_absolute() else root / value
    try:
        lexical_relative = candidate.relative_to(root)
    except ValueError as error:
        raise ArtifactManifestError(
            "artifact_outside_workspace",
            "Readio artifact reference resolves outside the worker workspace.",
        ) from error
    return _manifest_path(lexical_relative.as_posix(), "artifact path")


def _workspace_root(workspace_root: Path) -> Path:
    if workspace_root.is_symlink():
        raise ArtifactManifestError(
            "artifact_unsafe_workspace", "Worker workspace root must not be a symlink."
        )
    try:
        root = workspace_root.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ArtifactManifestError(
            "artifact_unsafe_workspace", "Worker workspace root is unavailable."
        ) from error
    if not root.is_dir():
        raise ArtifactManifestError(
            "artifact_unsafe_workspace", "Worker workspace root must be a directory."
        )
    return root


def _manifest_path(value: object, field: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ArtifactManifestError(
            "artifact_unsafe_path", f"{field} must be a safe POSIX-relative path."
        )
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or not path.parts
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ArtifactManifestError(
            "artifact_unsafe_path", f"{field} must not escape the worker workspace."
        )
    return path


def _file_details(root: Path, relative_path: PurePosixPath) -> JsonObject:
    current = root
    for part in relative_path.parts:
        current = current / part
        if current.is_symlink():
            raise ArtifactManifestError(
                "artifact_symlink",
                f"Artifact path {relative_path.as_posix()!r} contains a symlink.",
            )
    try:
        before = current.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise ArtifactManifestError(
                "artifact_not_regular",
                f"Artifact {relative_path.as_posix()!r} is not a regular file.",
            )
        digest = hashlib.sha256()
        bytes_hashed = 0
        with current.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if _stat_identity(opened) != _stat_identity(before):
                raise OSError("artifact changed before hashing")
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                bytes_hashed += len(chunk)
            after = os.fstat(stream.fileno())
    except ArtifactManifestError:
        raise
    except OSError as error:
        raise ArtifactManifestError(
            "artifact_unreadable",
            f"Artifact {relative_path.as_posix()!r} cannot be read safely.",
        ) from error
    if bytes_hashed != before.st_size or _stat_identity(after) != _stat_identity(
        before
    ):
        raise ArtifactManifestError(
            "artifact_changed_during_hash",
            f"Artifact {relative_path.as_posix()!r} changed while hashing.",
        )
    return {"size_bytes": bytes_hashed, "sha256": f"sha256:{digest.hexdigest()}"}


def _stat_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _identity_hash(value: JsonObject) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


def _object(value: object, field: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ArtifactManifestError(
            "artifact_manifest_invalid", f"{field} must be an object."
        )
    return cast(JsonObject, value)
