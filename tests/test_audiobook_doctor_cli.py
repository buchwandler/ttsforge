from __future__ import annotations

import json
from importlib import import_module
from io import StringIO
from typing import Any

import click
import readio.api as readio_api
from rich.console import Console
from typer.testing import CliRunner

from ttsforge.application.errors import WorkflowFailureError
from ttsforge.application.models import EngineModelView
from ttsforge.cli import app

cli_module = import_module("ttsforge.cli.app")


def _inventory() -> dict[str, object]:
    return {
        "schema": "ttsforge-runtime-observation",
        "version": 1,
        "runtime_fingerprint": "sha256:" + "b" * 64,
        "python": {
            "version": "3.13.2",
            "implementation": "CPython",
            "executable": "/python",
            "prefix": "/venv",
            "base_prefix": "/python-base",
            "venv_active": True,
            "abi": "cpython-313-x86_64-linux-gnu",
        },
        "platform": {
            "os": "linux",
            "arch": "x86_64",
            "release": "test-kernel",
            "runtime": "unknown",
        },
        "distributions": {
            "ttsforge": "0.6.1",
            "readio": "0.6.16",
            "audioexport": "1.0.0",
            "voicerender": "0.4.0",
        },
        "tools": {
            "ffmpeg": {"available": True, "path": "/ffmpeg", "version": "ffmpeg 7"},
            "ffprobe": {"available": True, "path": "/ffprobe", "version": "ffprobe 7"},
            "uv": {"available": False},
        },
        "accelerators": {
            "cpu": {"state": "available"},
            "cuda": {"state": "unknown"},
            "metal": {"state": "not_applicable"},
        },
        "claims": {"hardware_support_certified": False, "runtime_portable": False},
    }


class _DoctorBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.engine_failure = False
        self.engine_rows = (
            readio_api.EngineInfo(
                id="engine-a",
                version="1.0",
                installed=True,
                runnable=True,
                features=(),
            ),
        )

    def list_engines(self) -> tuple[readio_api.EngineInfo, ...]:
        if self.engine_failure:
            raise WorkflowFailureError(
                "private catalog detail",
                category="catalog failure",
            )
        return self.engine_rows

    def list_targets(self, **kwargs: object) -> tuple[readio_api.TargetInfo, ...]:
        self.calls.append(("targets", dict(kwargs)))
        return (
            readio_api.TargetInfo(
                id="target-a",
                languages=("en-US",),
                status="ready",
                runtime_available=True,
                default_voice="voice-a",
                voice_count=1,
                qualities=(),
                voice_mode="named",
                sample_rate=24000,
                features=("named_voices",),
                reference_only=False,
            ),
        )

    def list_voices(self, **kwargs: object) -> tuple[readio_api.VoiceInfo, ...]:
        self.calls.append(("voices", dict(kwargs)))
        return (
            readio_api.VoiceInfo(
                "voice-a", "en-US", "en-US", "English", "unknown", "builtin", True, True
            ),
        )

    def list_models(self, engine: str, **kwargs: object) -> tuple[EngineModelView, ...]:
        self.calls.append(("models", {"engine": engine, **kwargs}))
        return (
            EngineModelView(
                engine="engine-a",
                target="target-a",
                quality="standard",
                language="en-US",
                label="Local model",
                installed=True,
                available=True,
                state="ready",
                local_version="1.0",
                available_version="1.0",
                update_state="current",
                bytes_installed=None,
                bytes_download=None,
                storage_id=None,
                installable=False,
                updatable=False,
                removable=False,
                verifiable=False,
                reason=None,
            ),
        )

    def list_spacy_models(self, language: str) -> tuple[Any, ...]:
        self.calls.append(("spacy", {"language": language}))
        return ()


def _patch_cli(monkeypatch, backend: _DoctorBackend) -> None:
    monkeypatch.setattr(cli_module, "_service", lambda: (backend, object()))
    monkeypatch.setattr(cli_module, "runtime_status", _inventory)


def _invoke(args: list[str]):
    return CliRunner().invoke(app, args, color=False, env={"FORCE_COLOR": ""})


def test_root_doctor_json_is_one_object_and_forwards_offline_selectors(
    monkeypatch,
) -> None:
    backend = _DoctorBackend()
    _patch_cli(monkeypatch, backend)

    result = _invoke(
        [
            "doctor",
            "--engine",
            "engine-a",
            "--target",
            "target-a",
            "--language",
            "en-US",
            "--json",
        ]
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["schema"] == "ttsforge-audiobook-doctor"
    assert report["version"] == 1
    assert report["inspection_ready"] is True
    assert report["render_prerequisites"] == "ready"
    assert report["synthesis_verified"] is False
    assert result.stderr == ""
    assert "\x1b" not in result.stdout
    assert (
        "targets",
        {
            "engine": "engine-a",
            "language": "en-US",
            "offline": True,
            "refresh": False,
        },
    ) in backend.calls
    assert (
        "voices",
        {
            "engine": "engine-a",
            "target": "target-a",
            "language": "en-US",
            "offline": True,
            "refresh": False,
        },
    ) in backend.calls
    assert any(
        name == "models" and call["offline"] is True and call["refresh"] is False
        for name, call in backend.calls
    )


def test_root_doctor_human_output_separates_optional_checks_and_synthesis(
    monkeypatch,
) -> None:
    backend = _DoctorBackend()
    _patch_cli(monkeypatch, backend)
    output = StringIO()
    monkeypatch.setattr(
        cli_module,
        "_output",
        Console(file=output, width=160, highlight=False, markup=False),
    )

    result = _invoke(["doctor", "--engine", "engine-a"])

    assert result.exit_code == 0, result.output
    rendered = output.getvalue()
    assert "EPUB inspection prerequisites: ready" in rendered
    assert "Render prerequisites: ready" in rendered
    assert "Required checks" in rendered
    assert "Optional observations" in rendered
    assert "Synthesis verification: not performed." in rendered
    assert (
        "Prerequisites appear ready, but synthesis has not been verified." in rendered
    )


def test_root_doctor_returns_json_and_failure_exit_for_missing_engine(
    monkeypatch,
) -> None:
    backend = _DoctorBackend()
    backend.engine_rows = ()
    _patch_cli(monkeypatch, backend)

    result = _invoke(["doctor", "--json"])

    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert report["render_prerequisites"] == "action_required"
    assert report["synthesis_verified"] is False
    assert result.stderr == ""


def test_root_doctor_selector_errors_are_usage_errors(monkeypatch) -> None:
    def fail_service():
        raise AssertionError("selector validation should precede service setup")

    monkeypatch.setattr(cli_module, "_service", fail_service)

    missing_engine = _invoke(["doctor", "--target", "target-a"])
    empty_engine = _invoke(["doctor", "--engine", " "])

    assert missing_engine.exit_code == 2
    assert "--target requires --engine" in click.unstyle(missing_engine.output)
    assert empty_engine.exit_code == 2
    assert "--engine cannot be empty" in click.unstyle(empty_engine.output)


def test_root_doctor_catalog_errors_are_redacted_in_json(monkeypatch) -> None:
    backend = _DoctorBackend()
    backend.engine_failure = True
    _patch_cli(monkeypatch, backend)

    result = _invoke(["doctor", "--json"])

    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert report["render_prerequisites"] == "unknown"
    assert "private catalog detail" not in result.stdout
    assert result.stderr == ""


def test_root_doctor_debug_controls_traceback_for_setup_errors(monkeypatch) -> None:
    def fail_service():
        raise ImportError("missing local readio module")

    monkeypatch.setattr(cli_module, "_service", fail_service)
    regular = _invoke(["doctor"])
    debug = _invoke(["doctor", "--debug"])

    assert regular.exit_code == 1
    assert "Traceback" not in regular.stderr
    assert "missing local readio module" in regular.stderr
    assert debug.exit_code == 1
    assert "Traceback (most recent call last)" in debug.stderr


def test_root_doctor_is_listed_with_documented_selectors() -> None:
    root_help = _invoke(["--help"])
    doctor_help = _invoke(["doctor", "--help"])

    assert root_help.exit_code == 0
    assert "doctor" in root_help.stdout
    assert doctor_help.exit_code == 0
    for option in ("--engine", "--target", "--language", "--json", "--debug"):
        assert option in click.unstyle(doctor_help.stdout)
