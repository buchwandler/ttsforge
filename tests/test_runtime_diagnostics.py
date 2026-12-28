from __future__ import annotations

import importlib
import json
import platform
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from ttsforge.application.errors import InputValidationError
from ttsforge.application.models import AudiobookCapabilitiesView
from ttsforge.cli import app
from ttsforge.runtime import (
    LockedDistribution,
    RuntimeLock,
    diagnostics,
    runtime_doctor,
    runtime_status,
    verify_runtime,
    write_runtime_lock,
)

cli_module = importlib.import_module("ttsforge.cli.app")
SOURCE = "https://example.invalid"
HASH = "sha256:" + "a" * 64


def make_inventory() -> dict[str, object]:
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
            "ttsforge": "0.6.0",
            "readio": "0.6.14",
            "audioexport": "1.0.0",
        },
        "tools": {
            "ffmpeg": {"available": True, "path": "/ffmpeg", "version": "ffmpeg 7"},
            "ffprobe": {"available": True, "path": "/ffprobe", "version": "ffprobe 7"},
            "uv": {"available": True, "path": "/uv", "version": "uv 7"},
        },
        "accelerators": {
            "cpu": {"state": "available"},
            "cuda": {"state": "unknown"},
            "metal": {"state": "not_applicable"},
        },
        "claims": {"hardware_support_certified": False, "runtime_portable": False},
    }


def make_lock() -> RuntimeLock:
    os_name = platform.system().lower()
    os_name = "macos" if os_name == "darwin" else os_name
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    python_platform = {
        ("linux", "x86_64"): "x86_64-unknown-linux-gnu",
        ("linux", "aarch64"): "aarch64-unknown-linux-gnu",
        ("windows", "x86_64"): "x86_64-pc-windows-msvc",
        ("windows", "aarch64"): "aarch64-pc-windows-msvc",
        ("macos", "x86_64"): "x86_64-apple-darwin",
        ("macos", "aarch64"): "aarch64-apple-darwin",
    }[(os_name, arch)]
    return RuntimeLock(
        spec_hash="sha256:" + "c" * 64,
        python_version=f"{platform.python_version_tuple()[0]}.{platform.python_version_tuple()[1]}",
        python_platform=python_platform,
        os=os_name,
        arch=arch,
        accelerator="cpu",
        runtime="native",
        uv_version="uv 0.11.21",
        packages=(
            LockedDistribution("readio", "0.6.14", (SOURCE,), (HASH,)),
            LockedDistribution("ttsforge", "0.6.0", (SOURCE,), (HASH,)),
        ),
    )


def test_runtime_status_reports_observed_inventory_and_stable_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        diagnostics,
        "_installed_distributions",
        lambda: {"readio": "0.6.14", "ttsforge": "0.6.0"},
    )
    monkeypatch.setattr(diagnostics, "_host_identity", lambda: ("linux", "x86_64"))
    monkeypatch.setattr(
        diagnostics,
        "_tool_inventory",
        lambda name, version_args=("-version",): {
            "available": True,
            "path": f"/{name}",
            "version": f"{name} 7",
        },
    )
    monkeypatch.setattr(diagnostics, "_cuda_inventory", lambda: {"state": "unknown"})

    first = runtime_status()
    second = runtime_status()

    monkeypatch.setattr(
        diagnostics,
        "_cuda_inventory",
        lambda: {"state": "detected", "devices": ["Example GPU, 1.0"]},
    )
    with_accelerator = runtime_status()

    assert first["schema"] == "ttsforge-runtime-observation"
    assert first["distributions"] == {"readio": "0.6.14", "ttsforge": "0.6.0"}
    assert first["accelerators"]["cuda"] == {"state": "unknown"}  # type: ignore[index]
    assert first["claims"] == {
        "hardware_support_certified": False,
        "runtime_portable": False,
    }
    assert first["runtime_fingerprint"] == second["runtime_fingerprint"]
    tools = cast(dict[str, dict[str, object]], first["tools"])
    assert tools["uv"]["version"] == "uv 7"
    assert with_accelerator["runtime_fingerprint"] != first["runtime_fingerprint"]


def test_doctor_has_actionable_tool_checks_and_does_not_certify_hardware() -> None:
    inventory = make_inventory()
    inventory["tools"] = {
        "ffmpeg": {"available": True, "version": "ffmpeg 7"},
        "ffprobe": {"available": False, "version": None},
    }

    report = runtime_doctor(inventory)
    checks = cast(list[dict[str, object]], report["checks"])
    checks_by_id = {check["id"]: check for check in checks}

    assert report["ready"] is False
    assert checks_by_id["tool-ffprobe"]["status"] == "error"
    assert "PATH" in str(checks_by_id["tool-ffprobe"]["remediation"])
    assert checks_by_id["accelerator-observation"]["status"] == "info"
    assert "not certified" in str(report["scope"])


def test_verify_runtime_matches_lock_and_reports_package_drift(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lock_path = tmp_path / "runtime-lock.json"
    write_runtime_lock(lock_path, make_lock())
    inventory = make_inventory()
    inventory["platform"] = {
        "os": make_lock().os,
        "arch": make_lock().arch,
        "release": "test-kernel",
        "runtime": "unknown",
    }
    inventory["python"]["version"] = f"{make_lock().python_version}.2"  # type: ignore[index]
    monkeypatch.setattr(diagnostics, "runtime_status", lambda: inventory)

    passed = verify_runtime(lock_path)
    assert passed["verified"] is True
    assert passed["mode"] == "locked"
    assert (
        cast(dict[str, object], passed["claims"])["hardware_support_certified"] is False
    )

    inventory["distributions"]["readio"] = "0.6.13"  # type: ignore[index]
    failed = verify_runtime(lock_path)
    assert failed["verified"] is False
    assert any(
        check["id"] == "distribution-readio" and check["status"] == "error"
        for check in cast(list[dict[str, object]], failed["checks"])
    )


def test_verify_runtime_without_lock_is_explicitly_observed_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = make_inventory()
    monkeypatch.setattr(diagnostics, "runtime_status", lambda: inventory)

    report = verify_runtime()

    assert report["mode"] == "observed-only"
    assert report["lock_hash"] is None
    assert report["verified"] is True


def test_runtime_cli_emits_structured_status_doctor_capabilities_and_verify(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    inventory = make_inventory()
    monkeypatch.setattr(cli_module, "runtime_status", lambda: inventory)
    monkeypatch.setattr(
        cli_module,
        "runtime_doctor",
        lambda: {
            "schema": "ttsforge-runtime-doctor",
            "version": 1,
            "ready": False,
            "checks": [],
        },
    )
    capabilities = AudiobookCapabilitiesView(
        source_inspection=True,
        synthesis_preview=True,
        m4b_export=True,
        persistent_workspace=True,
        available_engines=("kokoro",),
    )

    class Service:
        def capabilities(self) -> AudiobookCapabilitiesView:
            return capabilities

    monkeypatch.setattr(cli_module, "_service", lambda: (object(), Service()))
    lock_path = tmp_path / "runtime-lock.json"
    verify_call: dict[str, Any] = {}

    def fake_verify(path: Path | None, *, smoke_test: bool) -> dict[str, object]:
        verify_call.update({"path": path, "smoke_test": smoke_test})
        return {
            "schema": "ttsforge-runtime-verification",
            "mode": "locked",
            "verified": True,
            "checks": [],
        }

    monkeypatch.setattr(cli_module, "verify_runtime", fake_verify)
    runner = CliRunner()

    status = runner.invoke(app, ["runtime", "status", "--json"])
    doctor = runner.invoke(app, ["runtime", "doctor", "--json"])
    available = runner.invoke(app, ["runtime", "capabilities", "--json"])
    verified = runner.invoke(
        app,
        ["runtime", "verify", "--lock", str(lock_path), "--smoke-test", "--json"],
    )

    assert status.exit_code == 0, status.output
    assert (
        json.loads(status.output)["runtime_fingerprint"]
        == inventory["runtime_fingerprint"]
    )
    assert doctor.exit_code == 1
    assert json.loads(doctor.output)["ready"] is False
    assert available.exit_code == 0, available.output
    assert json.loads(available.output)["audiobook"]["available_engines"] == ["kokoro"]
    assert json.loads(available.output)["model_inventory"]["performed"] is False
    assert verified.exit_code == 0, verified.output
    assert verify_call == {"path": lock_path, "smoke_test": True}


def test_runtime_cli_reports_capability_and_lock_errors_as_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class FailingService:
        def capabilities(self) -> AudiobookCapabilitiesView:
            raise InputValidationError("Readio capability discovery failed")

    monkeypatch.setattr(cli_module, "_service", lambda: (object(), FailingService()))
    monkeypatch.setattr(diagnostics, "runtime_status", make_inventory)
    runner = CliRunner()

    capabilities = runner.invoke(app, ["runtime", "capabilities", "--json"])
    verification = runner.invoke(
        app,
        ["runtime", "verify", "--lock", str(tmp_path / "missing-lock.json"), "--json"],
    )

    assert capabilities.exit_code == 1
    assert json.loads(capabilities.output)["error"]["type"] == "InputValidationError"
    assert verification.exit_code == 1
    assert json.loads(verification.output)["error"]["type"] == "RuntimeLockError"


def test_runtime_cli_doctor_and_observed_verify_match_baseline_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture_path = (
        Path(__file__).parent / "fixtures" / "runtime_diagnostics_contract_v1.json"
    )
    contract = json.loads(fixture_path.read_text(encoding="utf-8"))
    inventory = make_inventory()
    monkeypatch.setattr(cli_module, "runtime_status", lambda: inventory)
    monkeypatch.setattr(diagnostics, "runtime_status", lambda: inventory)
    runner = CliRunner()

    doctor = runner.invoke(app, ["runtime", "doctor", "--json"])
    doctor_report = json.loads(doctor.output)
    expected_doctor = contract["doctor"]
    assert doctor.exit_code == expected_doctor["ready_exit_code"]
    assert doctor_report["schema"] == expected_doctor["schema"]
    assert doctor_report["version"] == expected_doctor["version"]
    assert set(doctor_report) == set(expected_doctor["required_keys"])
    assert [check["id"] for check in doctor_report["checks"]] == expected_doctor[
        "check_ids"
    ]

    verification = runner.invoke(app, ["runtime", "verify", "--json"])
    verification_report = json.loads(verification.output)
    expected_verify = contract["verify"]
    assert verification.exit_code == expected_verify["ready_exit_code"]
    assert verification_report["schema"] == expected_verify["schema"]
    assert verification_report["version"] == expected_verify["version"]
    assert verification_report["mode"] == expected_verify["observed_mode"]
    assert set(verification_report) == set(expected_verify["required_keys"])
    assert verification_report["verified"] is True

    tools = cast(dict[str, dict[str, object]], inventory["tools"])
    tools["ffprobe"] = {"available": False, "version": None}
    blocked_doctor = runner.invoke(app, ["runtime", "doctor", "--json"])
    blocked_verify = runner.invoke(app, ["runtime", "verify", "--json"])
    assert blocked_doctor.exit_code == expected_doctor["blocked_exit_code"]
    assert json.loads(blocked_doctor.output)["ready"] is False
    assert blocked_verify.exit_code == expected_verify["blocked_exit_code"]
    assert json.loads(blocked_verify.output)["verified"] is False
