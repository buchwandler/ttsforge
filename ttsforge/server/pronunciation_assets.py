"""Immutable, token-owned G2Lex assets for the local server API."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from ..application.errors import InputValidationError
from ..application.serialization import JsonValue, json_value


@dataclass(frozen=True, slots=True)
class PronunciationAsset:
    asset_id: str
    filename: str
    path: Path
    size: int
    sha256: str
    language: str | None
    phoneme_encoding: str | None
    engine: str
    created_at: str
    inspection: dict[str, JsonValue]

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            **self.inspection,
            "asset_id": self.asset_id,
            "filename": self.filename,
            "size": self.size,
            "sha256": self.sha256,
            "language": self.language,
            "phoneme_encoding": self.phoneme_encoding,
            "engine": self.engine,
            "created_at": self.created_at,
        }


class PronunciationAssetStore:
    """Store write-once G2Lex bytes without exposing server paths."""

    def __init__(self, root: Path, *, owner: str) -> None:
        self.root = root.expanduser().resolve()
        self.owner = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def create(
        self,
        filename: str | None,
        content: bytes,
        *,
        engine: str,
        inspect: Callable[[Path], object],
    ) -> PronunciationAsset:
        asset_id = str(uuid.uuid4())
        directory = self.root / asset_id
        directory.mkdir(mode=0o700)
        path = directory / "dictionary.g2lex"
        safe_filename = _safe_filename(filename)
        digest = hashlib.sha256(content).hexdigest()
        try:
            _write_immutable(path, content)
            inspection = inspect(path)
            if _inspection_field(inspection, "valid") is not True:
                reason = (
                    _inspection_field(inspection, "reason") or "G2Lex file is invalid."
                )
                raise InputValidationError(redact_server_path_text(str(reason)))
            if _inspection_field(inspection, "compatible") is False:
                reason = _inspection_field(inspection, "reason")
                if not reason:
                    reason = "G2Lex file is incompatible."
                raise InputValidationError(redact_server_path_text(str(reason)))
            inspected_digest = _digest_key(_inspection_field(inspection, "sha256"))
            if inspected_digest != digest:
                raise InputValidationError(
                    "G2Lex inspection did not confirm the uploaded bytes."
                )
            serialized = json_value(inspection)
            if not isinstance(serialized, dict):
                raise InputValidationError(
                    "G2Lex inspection returned an invalid record."
                )
            inspection_data = dict(serialized)
            inspection_data.pop("path", None)

            created_at = datetime.now(timezone.utc).isoformat()
            metadata = {
                "asset_id": asset_id,
                "owner": self.owner,
                "filename": safe_filename,
                "size": len(content),
                "sha256": digest,
                "language": _inspection_field(inspection, "language"),
                "phoneme_encoding": _inspection_field(inspection, "phoneme_encoding"),
                "engine": engine,
                "created_at": created_at,
                "inspection": inspection_data,
            }
            _write_metadata(directory / "asset.json", metadata)
            return PronunciationAsset(
                asset_id=asset_id,
                filename=safe_filename,
                path=path,
                size=len(content),
                sha256=digest,
                language=metadata["language"],
                phoneme_encoding=metadata["phoneme_encoding"],
                engine=engine,
                created_at=created_at,
                inspection=inspection_data,
            )
        except BaseException:
            _remove_asset_directory(directory)
            raise

    def resolve_reference(
        self, asset_id: str, expected_sha256: str | None = None
    ) -> dict[str, object]:
        asset = self.get(asset_id)
        if expected_sha256 is not None and _digest_key(expected_sha256) != asset.sha256:
            raise InputValidationError(
                "G2Lex asset content changed since it was selected."
            )
        return {"asset_id": asset.asset_id, "path": asset.path, "sha256": asset.sha256}

    def get(self, asset_id: str) -> PronunciationAsset:
        try:
            normalized_id = str(uuid.UUID(asset_id))
        except (ValueError, AttributeError):
            raise InputValidationError(
                "G2Lex asset id is invalid or unavailable."
            ) from None
        if normalized_id != asset_id:
            raise InputValidationError("G2Lex asset id is invalid or unavailable.")
        directory = self.root / normalized_id
        metadata_path = directory / "asset.json"
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise InputValidationError("G2Lex asset is unavailable.") from None
        if not isinstance(metadata, dict) or metadata.get("owner") != self.owner:
            raise InputValidationError("G2Lex asset is unavailable.")
        if not all(
            isinstance(metadata.get(name), str)
            for name in ("filename", "engine", "created_at")
        ):
            raise InputValidationError("G2Lex asset metadata is invalid.")
        inspection = metadata.get("inspection")
        if not isinstance(inspection, dict):
            raise InputValidationError("G2Lex asset inspection metadata is invalid.")
        path = directory / "dictionary.g2lex"
        try:
            resolved_path = path.resolve(strict=True)
            resolved_path.relative_to(self.root)
            content = resolved_path.read_bytes()
        except (OSError, ValueError):
            raise InputValidationError("G2Lex asset bytes are unavailable.") from None
        digest = hashlib.sha256(content).hexdigest()
        if metadata.get("sha256") != digest:
            raise InputValidationError("G2Lex asset content changed after upload.")
        return PronunciationAsset(
            asset_id=normalized_id,
            filename=str(metadata["filename"]),
            path=resolved_path,
            size=len(content),
            sha256=digest,
            language=_optional_string(metadata.get("language")),
            phoneme_encoding=_optional_string(metadata.get("phoneme_encoding")),
            engine=str(metadata["engine"]),
            inspection=inspection,
            created_at=str(metadata["created_at"]),
        )

    def asset_id_for_path(self, path: Path) -> str | None:
        try:
            resolved = path.resolve(strict=True)
            relative = resolved.relative_to(self.root)
        except (OSError, ValueError):
            return None
        if len(relative.parts) != 2 or relative.parts[1] != "dictionary.g2lex":
            return None
        asset = self.get(relative.parts[0])
        if asset.path != resolved:
            return None
        return asset.asset_id

    def reference_for_path(
        self, path: Path, sha256: str | None = None
    ) -> dict[str, object] | None:
        asset_id = self.asset_id_for_path(path)
        if asset_id is None:
            return None
        return self.resolve_reference(asset_id, sha256)


def _safe_filename(filename: str | None) -> str:
    name = PurePosixPath((filename or "dictionary.g2lex").replace("\\", "/")).name
    name = re.sub(r"[^\w. -]", "_", name, flags=re.UNICODE).strip(" .")
    return (name or "dictionary.g2lex")[:180]


def _digest_key(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.removeprefix("sha256:").casefold()
    return normalized if re.fullmatch(r"[0-9a-f]{64}", normalized) else None


def _inspection_field(inspection: object, name: str) -> object:
    if isinstance(inspection, dict):
        return inspection.get(name)
    return getattr(inspection, name, None)


_UNIX_ABSOLUTE_PATH = re.compile(r"(?<![\w:/])/(?:[^\s/]+/?)+")
_WINDOWS_ABSOLUTE_PATH = re.compile(r"(?i)\b[A-Z]:[\\/](?:[^\s\\/]+[\\/])*[^\s\\/]*")


def redact_server_path_text(value: str) -> str:
    if _UNIX_ABSOLUTE_PATH.search(value) or _WINDOWS_ABSOLUTE_PATH.search(value):
        return "[server path omitted]"
    return value


def _write_immutable(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _write_metadata(path: Path, metadata: dict[str, Any]) -> None:
    temporary = path.with_suffix(".json.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(
            metadata,
            handle,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _remove_asset_directory(directory: Path) -> None:
    for child in directory.iterdir():
        child.unlink(missing_ok=True)
    directory.rmdir()
