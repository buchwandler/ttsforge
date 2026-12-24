"""Read-only runtime inventory and verification helpers."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import cast

from ..application.errors import WorkflowFailureError
from .lock import RuntimeLock, load_runtime_lock

_INVENTORY_SCHEMA = "ttsforge-runtime-observation"
_DOCTOR_SCHEMA = "ttsforge-runtime-doctor"
_VERIFY_SCHEMA = "ttsforge-runtime-verification"
_HOST_PLATFORMS = {
    ("linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("linux", "aarch64"): "aarch64-unknown-linux-gnu",
    ("windows", "x86_64"): "x86_64-pc-windows-msvc",
    ("windows", "aarch64"): "aarch64-pc-windows-msvc",
    ("macos", "x86_64"): "x86_64-apple-darwin",
    ("macos", "aarch64"): "aarch64-apple-darwin",
}
_REQUIRED_DISTRIBUTIONS = ("ttsforge", "readio", "audioexport")


def runtime_status() -> dict[str, object]:
    """Return observed interpreter, distribution, tool and hardware information."""
    distributions = _installed_distributions()
    system, machine = _host_identity()
    tools = {
        "ffmpeg": _tool_inventory("ffmpeg"),
        "ffprobe": _tool_inventory("ffprobe"),
        "uv": _tool_inventory("uv", ("--version",)),
    }
    cuda = _cuda_inventory()
    python = {
        "version": platform.python_version(),
        "implementation": platform.python_implementation(),
        "executable": sys.executable,
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "venv_active": sys.prefix != sys.base_prefix,
        "abi": sysconfig.get_config_var("SOABI"),
    }
    host = {
        "os": system,
        "arch": machine,
        "release": platform.release(),
        "runtime": "unknown",
    }
    accelerators: dict[str, object] = {
        "cpu": {"state": "available"},
        "cuda": cuda,
        "metal": {
            "state": "unverified"
            if system == "macos" and machine == "aarch64"
            else "not_applicable"
        },
    }
    fingerprint_input = {
        "schema": _INVENTORY_SCHEMA,
        "version": 1,
        "python": {
            "version": python["version"],
            "implementation": python["implementation"],
            "abi": python["abi"],
        },
        "platform": host,
        "distributions": distributions,
        "tools": {name: info.get("version") for name, info in tools.items()},
        "accelerators": {
            "cuda": cuda,
            "metal": accelerators["metal"],
        },
    }
    canonical = json.dumps(
        fingerprint_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    fingerprint = f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
    return {
        "schema": _INVENTORY_SCHEMA,
        "version": 1,
        "runtime_fingerprint": fingerprint,
        "python": python,
        "platform": host,
        "distributions": distributions,
        "tools": tools,
        "accelerators": accelerators,
        "claims": {
            "hardware_support_certified": False,
            "runtime_portable": False,
        },
    }


def runtime_doctor(inventory: dict[str, object] | None = None) -> dict[str, object]:
    """Report local prerequisite checks with remediation, without loading models."""
    observed = inventory or runtime_status()
    python = cast(dict[str, object], observed["python"])
    platform_info = cast(dict[str, object], observed["platform"])
    distributions = cast(dict[str, str], observed["distributions"])
    tools = cast(dict[str, dict[str, object]], observed["tools"])
    checks: list[dict[str, object]] = []

    python_version = str(python["version"])
    major_minor = tuple(int(part) for part in python_version.split(".")[:2])
    checks.append(
        _check(
            "python-version",
            "pass" if major_minor >= (3, 10) else "error",
            f"Python {python_version} is installed.",
            None if major_minor >= (3, 10) else "Install Python 3.10 or newer.",
        )
    )
    host_os = str(platform_info.get("os"))
    host_arch = str(platform_info.get("arch"))
    supported_host = (host_os, host_arch) in _HOST_PLATFORMS
    checks.append(
        _check(
            "host-platform",
            "pass" if supported_host else "error",
            f"Observed host {host_os}/{host_arch} is "
            f"{'supported' if supported_host else 'unsupported'}.",
            None
            if supported_host
            else "Use Linux, Windows or macOS on x86_64 or aarch64.",
        )
    )
    for name in _REQUIRED_DISTRIBUTIONS:
        version = distributions.get(name)
        checks.append(
            _check(
                f"distribution-{name}",
                "pass" if version is not None else "error",
                f"{name} {version} is installed."
                if version is not None
                else f"The {name} distribution is not installed.",
                None
                if version is not None
                else f"Install a trusted TTSForge runtime containing {name}.",
            )
        )
    for name, tool in tools.items():
        available = tool.get("available") is True
        checks.append(
            _check(
                f"tool-{name}",
                "pass" if available else "error",
                f"{name} {tool.get('version')} is available."
                if available
                else f"{name} is unavailable or did not return version information.",
                None if available else f"Install {name} and make it available on PATH.",
            )
        )

    accelerators = cast(dict[str, object], observed["accelerators"])
    cuda = cast(dict[str, object], accelerators["cuda"])
    checks.append(
        _check(
            "accelerator-observation",
            "info",
            "CUDA device detection is observational; "
            "it does not certify engine or GPU support. "
            f"CUDA state: {cuda.get('state')}; platform: "
            f"{platform_info.get('os')}/{platform_info.get('arch')}.",
            "Use a real engine-specific hardware test before claiming "
            "accelerator support.",
        )
    )
    errors = any(check["status"] == "error" for check in checks)
    return {
        "schema": _DOCTOR_SCHEMA,
        "version": 1,
        "ready": not errors,
        "scope": "Local audiobook prerequisites only. "
        "Engines and hardware are not certified.",
        "checks": checks,
        "inventory": observed,
    }


def verify_runtime(
    lock_path: str | Path | None = None, *, smoke_test: bool = False
) -> dict[str, object]:
    """Compare the environment with an optional lock and public API smoke test."""
    inventory = runtime_status()
    if lock_path is None:
        doctor = runtime_doctor(inventory)
        checks = cast(list[dict[str, object]], doctor["checks"])
        mode = "observed-only"
        lock_hash = None
    else:
        lock = load_runtime_lock(lock_path)
        checks = _verify_lock(lock, inventory)
        mode = "locked"
        lock_hash = lock.lock_hash

    if smoke_test:
        checks.append(_readio_smoke_check())
    return {
        "schema": _VERIFY_SCHEMA,
        "version": 1,
        "mode": mode,
        "lock_hash": lock_hash,
        "verified": all(
            check["status"] in {"pass", "skipped", "info"} for check in checks
        ),
        "checks": checks,
        "inventory": inventory,
        "claims": {
            "hardware_support_certified": False,
            "runtime_kind_certified": False,
            "runtime_portable": False,
        },
        "verification_scope": (
            "Python, host platform and active locked distributions. "
            "Runtime kind and hardware support remain observational."
        ),
    }


def _installed_distributions() -> dict[str, str]:
    installed: dict[str, str] = {}
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata["Name"]
        normalized = re.sub(r"[-_.]+", "-", name).lower()
        installed[normalized] = distribution.version
    return dict(sorted(installed.items()))


def _host_identity() -> tuple[str, str]:
    system = platform.system().lower()
    os_name = "macos" if system == "darwin" else system
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    return os_name, arch


def _tool_inventory(
    name: str, version_args: tuple[str, ...] = ("-version",)
) -> dict[str, object]:
    executable = shutil.which(name)
    if executable is None:
        return {"available": False, "path": None, "version": None, "error": "not found"}
    try:
        result = subprocess.run(
            [executable, *version_args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {
            "available": False,
            "path": executable,
            "version": None,
            "error": type(error).__name__,
        }
    first_line = (result.stdout or result.stderr).splitlines()
    version = first_line[0].strip() if result.returncode == 0 and first_line else None
    return {
        "available": version is not None,
        "path": executable,
        "version": version,
        "error": None if version is not None else f"exit code {result.returncode}",
    }


def _cuda_inventory() -> dict[str, object]:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return {"state": "unknown", "reason": "nvidia-smi is unavailable"}
    try:
        result = subprocess.run(
            [
                executable,
                "--query-gpu=name,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"state": "unknown", "reason": type(error).__name__}
    if result.returncode != 0:
        return {"state": "unknown", "reason": f"nvidia-smi exited {result.returncode}"}
    devices = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return {
        "state": "detected" if devices else "not_detected",
        "devices": sorted(devices),
    }


def _check(
    check_id: str,
    status: str,
    message: str,
    remediation: str | None,
) -> dict[str, object]:
    return {
        "id": check_id,
        "status": status,
        "message": message,
        "remediation": remediation,
    }


def _verify_lock(
    lock: RuntimeLock, inventory: dict[str, object]
) -> list[dict[str, object]]:
    python = cast(dict[str, object], inventory["python"])
    host = cast(dict[str, object], inventory["platform"])
    distributions = cast(dict[str, str], inventory["distributions"])
    observed_python = str(python["version"])
    python_matches = observed_python.startswith(f"{lock.python_version}.")
    host_os = str(host["os"])
    host_arch = str(host["arch"])
    expected_platform = _HOST_PLATFORMS.get((host_os, host_arch))
    platform_matches = (
        host_os == lock.os
        and host_arch == lock.arch
        and expected_platform == lock.python_platform
    )
    checks = [
        _check(
            "python-version",
            "pass" if python_matches else "error",
            f"Expected Python {lock.python_version}, observed {observed_python}.",
            "Activate an environment created for the lock's Python version.",
        ),
        _check(
            "platform",
            "pass" if platform_matches else "error",
            f"Expected {lock.os}/{lock.arch} ({lock.python_platform}), observed "
            f"{host_os}/{host_arch}.",
            "Use the lock only on its declared platform.",
        ),
    ]
    accelerators = cast(dict[str, object], inventory["accelerators"])
    if lock.accelerator == "cpu":
        checks.append(
            _check(
                "accelerator",
                "pass",
                "CPU target selected. This does not certify performance.",
                None,
            )
        )
    else:
        accelerator = cast(dict[str, object], accelerators[lock.accelerator])
        state = accelerator.get("state")
        status = {
            "detected": "info",
            "not_detected": "error",
            "unknown": "unknown",
            "unverified": "unknown",
        }.get(str(state), "unknown")
        checks.append(
            _check(
                "accelerator",
                status,
                f"Expected {lock.accelerator}; observed state {state}.",
                "Run a real engine-specific hardware test before claiming support.",
            )
        )
    observed_runtime = str(host.get("runtime"))
    runtime_matches = observed_runtime == lock.runtime
    checks.append(
        _check(
            "runtime-kind",
            "pass" if runtime_matches else "info",
            f"Lock requests {lock.runtime}; "
            f"observed runtime kind is {observed_runtime}.",
            None
            if runtime_matches
            else "Runtime kind detection is unavailable and remains unverified.",
        )
    )
    for package in lock.packages:
        active = _marker_active(package.marker)
        if active is False:
            checks.append(
                _check(
                    f"distribution-{package.name}",
                    "skipped",
                    f"{package.name} is excluded by its lock marker.",
                    None,
                )
            )
            continue
        if active is None:
            checks.append(
                _check(
                    f"distribution-{package.name}",
                    "unknown",
                    f"Cannot evaluate the marker for locked package {package.name}.",
                    "Install packaging to evaluate lock markers, "
                    "then rerun verification",
                )
            )
            continue
        actual = distributions.get(package.name)
        status = "pass" if actual == package.version else "error"
        remediation = (
            None
            if status == "pass"
            else "Install the exact locked distribution versions."
        )
        checks.append(
            _check(
                f"distribution-{package.name}",
                status,
                f"Expected {package.name} {package.version}, "
                f"observed {actual or 'missing'}.",
                remediation,
            )
        )
    return checks


def _marker_active(marker: str | None) -> bool | None:
    if marker is None:
        return True
    try:
        from packaging.markers import InvalidMarker, Marker
    except ImportError:
        return None
    try:
        return Marker(marker).evaluate()
    except InvalidMarker:
        return None


def _readio_smoke_check() -> dict[str, object]:
    try:
        from ..readio_backend import ReadioBackend
    except ImportError as error:
        return _check(
            "readio-api-smoke-test",
            "error",
            f"Readio public API import failed: {error}",
            "Install a compatible Readio runtime and rerun the smoke test.",
        )
    try:
        engines = ReadioBackend().list_engines()
    except WorkflowFailureError as error:
        return _check(
            "readio-api-smoke-test",
            "error",
            f"Readio public API smoke test failed: {error}",
            "Install a compatible Readio runtime and rerun the smoke test.",
        )
    return _check(
        "readio-api-smoke-test",
        "pass",
        f"Readio public API listed {len(engines)} engines without loading models.",
        None,
    )
