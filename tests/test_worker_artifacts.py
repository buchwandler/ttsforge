from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import cast

import jsonschema
import pytest

from ttsforge.application.models import (
    WorkflowArtifactView,
    WorkflowPlanView,
    WorkflowStepView,
)
from ttsforge.worker.artifacts import (
    ArtifactManifestError,
    build_artifact_manifest,
    verify_artifact_manifest,
)
from ttsforge.worker.protocol import JsonObject

_REQUEST_HASH = f"sha256:{'a' * 64}"
_RUNTIME_FINGERPRINT = f"sha256:{'b' * 64}"
_OTHER_RUNTIME_FINGERPRINT = f"sha256:{'c' * 64}"


def _workflow(root: Path, artifact: WorkflowArtifactView) -> WorkflowPlanView:
    return WorkflowPlanView(
        source=root / "book.epub",
        workspace=root,
        workspace_mode="project",
        output=root / "book.m4b",
        steps=(
            WorkflowStepView(
                stage="render",
                package=artifact.owner,
                action="reuse",
                selector=None,
                reason="artifact_current",
                state="complete",
                outputs=(artifact,),
            ),
        ),
    )


def _artifact(path: Path) -> WorkflowArtifactView:
    return WorkflowArtifactView(
        kind="rendered_audio",
        owner="voicerender",
        path=path,
        identity="readio-stage-identity",
        state="complete",
    )


def _manifest(root: Path, artifact: WorkflowArtifactView) -> JsonObject:
    return build_artifact_manifest(
        _workflow(root, artifact),
        root,
        request_hash=_REQUEST_HASH,
        runtime_fingerprint=_RUNTIME_FINGERPRINT,
        workflow_state={
            "state": "complete",
            "reusable": True,
            "step_count": 1,
            "variant": None,
        },
    )


def _rehash(manifest: JsonObject) -> None:
    unsigned = {key: value for key, value in manifest.items() if key != "manifest_hash"}
    canonical = json.dumps(
        unsigned,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    manifest["manifest_hash"] = (
        f"sha256:{hashlib.sha256(canonical.encode()).hexdigest()}"
    )


def test_manifest_hashes_only_readio_references_and_keeps_portability_unknown(
    tmp_path: Path,
) -> None:
    output = tmp_path / "render.wav"
    output.write_bytes(b"audio")
    manifest = _manifest(tmp_path, _artifact(output))

    verification = verify_artifact_manifest(
        manifest,
        tmp_path,
        request_hash=_REQUEST_HASH,
        runtime_fingerprint=_RUNTIME_FINGERPRINT,
    )
    files = manifest["files"]
    assert isinstance(files, list)
    record = files[0]
    assert isinstance(record, dict)
    assert record["owner"] == "voicerender"
    assert record["path"] == "render.wav"
    assert record["size_bytes"] == 5
    assert record["portability"] == "unknown"
    assert manifest["scope"] == "readio_workflow_artifact_references"
    assert manifest["portability"] == "unknown"
    assert manifest["import_supported"] is False
    assert verification["manifest_hash_valid"] is True
    assert verification["files_match_manifest"] is True
    assert verification["file_count"] == 1
    assert verification["import_supported"] is False
    schema_path = (
        Path(__file__).resolve().parents[1]
        / "schemas/ttsforge-artifact-manifest-v1.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(manifest)


def test_manifest_rejects_artifact_path_traversal(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.wav"
    outside.write_bytes(b"audio")

    with pytest.raises(ArtifactManifestError) as error:
        _manifest(tmp_path, _artifact(Path("../outside.wav")))

    assert error.value.code == "artifact_unsafe_path"


def test_manifest_rejects_symlink_artifacts(tmp_path: Path) -> None:
    target = tmp_path / "target.wav"
    target.write_bytes(b"audio")
    link = tmp_path / "linked.wav"
    link.symlink_to(target)

    with pytest.raises(ArtifactManifestError) as error:
        _manifest(tmp_path, _artifact(link))

    assert error.value.code == "artifact_symlink"


def test_manifest_verification_rejects_changed_artifact_bytes(tmp_path: Path) -> None:
    output = tmp_path / "render.wav"
    output.write_bytes(b"audio")
    manifest = _manifest(tmp_path, _artifact(output))
    output.write_bytes(b"changed")

    with pytest.raises(ArtifactManifestError) as error:
        verify_artifact_manifest(
            manifest,
            tmp_path,
            request_hash=_REQUEST_HASH,
            runtime_fingerprint=_RUNTIME_FINGERPRINT,
        )

    assert error.value.code == "artifact_corrupt"


def test_manifest_verification_rejects_runtime_mismatch(tmp_path: Path) -> None:
    output = tmp_path / "render.wav"
    output.write_bytes(b"audio")
    manifest = _manifest(tmp_path, _artifact(output))

    with pytest.raises(ArtifactManifestError) as error:
        verify_artifact_manifest(
            manifest,
            tmp_path,
            request_hash=_REQUEST_HASH,
            runtime_fingerprint=_OTHER_RUNTIME_FINGERPRINT,
        )

    assert error.value.code == "artifact_runtime_mismatch"


def test_manifest_verification_rejects_traversal_and_tampered_manifest_hash(
    tmp_path: Path,
) -> None:
    output = tmp_path / "render.wav"
    output.write_bytes(b"audio")
    manifest = _manifest(tmp_path, _artifact(output))
    files = cast(list[JsonObject], manifest["files"])
    files[0]["path"] = "../render.wav"
    _rehash(manifest)

    with pytest.raises(ArtifactManifestError) as error:
        verify_artifact_manifest(
            manifest,
            tmp_path,
            request_hash=_REQUEST_HASH,
            runtime_fingerprint=_RUNTIME_FINGERPRINT,
        )

    assert error.value.code == "artifact_unsafe_path"


def test_manifest_verification_rejects_manifest_content_tampering(
    tmp_path: Path,
) -> None:
    output = tmp_path / "render.wav"
    output.write_bytes(b"audio")
    manifest = _manifest(tmp_path, _artifact(output))
    manifest["workflow_state"] = {"state": "complete", "reusable": False}

    with pytest.raises(ArtifactManifestError) as error:
        verify_artifact_manifest(
            manifest,
            tmp_path,
            request_hash=_REQUEST_HASH,
            runtime_fingerprint=_RUNTIME_FINGERPRINT,
        )

    assert error.value.code == "artifact_manifest_corrupt"
