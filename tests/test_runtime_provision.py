from __future__ import annotations

import json
import platform
import threading
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from ttsforge.runtime.lock import LockedDistribution, RuntimeLock, write_runtime_lock
from ttsforge.runtime.provision import (
    RuntimeProvisionError,
    _target_lock,
    active_runtime_environment,
    rollback_runtime_environment,
    sync_runtime_environment,
)

HASH_A = "a" * 64
HASH_B = "b" * 64
SOURCE = "https://pypi.org"


def current_target() -> tuple[str, str, str]:
    system = platform.system().lower()
    os_name = "macos" if system == "darwin" else system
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
    return os_name, arch, python_platform


def make_lock(ttsforge_version: str = "0.6.0") -> RuntimeLock:
    os_name, arch, python_platform = current_target()
    return RuntimeLock(
        spec_hash=f"sha256:{'c' * 64}",
        python_version="3.13",
        python_platform=python_platform,
        os=os_name,
        arch=arch,
        accelerator="cpu",
        runtime="native",
        uv_version="uv 0.11.21",
        packages=(
            LockedDistribution(
                "example-dep",
                "1.2.3",
                (SOURCE,),
                (f"sha256:{HASH_A}", f"sha256:{HASH_B}"),
                "sys_platform == 'linux'",
            ),
            LockedDistribution("readio", "0.6.14", (SOURCE,), (f"sha256:{HASH_A}",)),
            LockedDistribution(
                "ttsforge", ttsforge_version, (SOURCE,), (f"sha256:{HASH_B}",)
            ),
        ),
    )


def install_fake_uv(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_stage: str | None = None,
    version: str = "uv 0.11.21 (x86_64-unknown-linux-gnu)",
) -> tuple[list[list[str]], list[str]]:
    commands: list[list[str]] = []
    requirements: list[str] = []

    def fake_run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        commands.append(list(command))
        assert kwargs["check"] is False
        if command[0] == "uv" and command[1] == "--version":
            return CompletedProcess(command, 0, stdout=f"{version}\n", stderr="")
        if command[0] == "uv" and command[1] == "venv":
            if fail_stage == "venv":
                return CompletedProcess(command, 1, stdout="", stderr="no interpreter")
            environment = Path(command[2])
            python = (
                environment / "Scripts" / "python.exe"
                if platform.system() == "Windows"
                else environment / "bin" / "python"
            )
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("fake python", encoding="utf-8")
            return CompletedProcess(command, 0, stdout="", stderr="")
        if command[:3] == ["uv", "pip", "sync"]:
            requirements.append(Path(command[3]).read_text(encoding="utf-8"))
            if fail_stage == "package-sync":
                return CompletedProcess(
                    command,
                    2,
                    stdout="",
                    stderr=(
                        "missing https://user:secret@example.invalid/pkg "
                        "/tmp/private-cache"
                    ),
                )
            return CompletedProcess(command, 0, stdout="", stderr="")
        if len(command) > 3 and command[1:3] == ["-I", "-c"]:
            expected_packages = json.loads(command[-1])
            stdout = json.dumps(
                {"python": command[-2], "packages": expected_packages}, sort_keys=True
            )
            return CompletedProcess(command, 0, stdout=stdout, stderr="")
        raise AssertionError(f"unexpected process command: {command}")

    monkeypatch.setattr("ttsforge.runtime.provision.subprocess.run", fake_run)
    return commands, requirements


def write_lock(tmp_path: Path, lock: RuntimeLock) -> Path:
    path = tmp_path / "runtime.lock.json"
    write_runtime_lock(path, lock)
    return path


def test_sync_uses_hashes_offline_cache_and_atomic_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = make_lock()
    lock_path = write_lock(tmp_path, lock)
    target = tmp_path / "runtime"
    commands, requirements = install_fake_uv(monkeypatch)

    environment = sync_runtime_environment(
        lock_path,
        target_dir=target,
        uv_executable="uv",
        offline=True,
    )

    assert active_runtime_environment(target) == environment
    assert environment.environment_dir.is_dir()
    assert environment.python_executable.is_file()
    assert environment.lock_hash == lock.lock_hash
    assert len(requirements) == 1
    assert "ttsforge==0.6.0 --hash=sha256:" in requirements[0]
    assert "readio==0.6.14 --hash=sha256:" in requirements[0]
    assert "example-dep==1.2.3 ; sys_platform == 'linux'" in requirements[0]
    assert all(
        "--require-hashes" in command
        for command in commands
        if command[1:3] == ["pip", "sync"]
    )
    venv_command, sync_command = commands[1], commands[2]
    assert "--offline" in venv_command
    assert "--offline" in sync_command
    assert "--no-python-downloads" in venv_command
    cache_dir = Path(sync_command[sync_command.index("--cache-dir") + 1])
    assert target not in cache_dir.parents
    assert not (environment.environment_dir / ".ttsforge-requirements.txt").exists()


def test_model_download_permission_is_explicitly_gated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = write_lock(tmp_path, make_lock())
    target = tmp_path / "runtime"
    commands, _ = install_fake_uv(monkeypatch)

    with pytest.raises(
        RuntimeProvisionError, match="authoritative Readio model manifest"
    ):
        sync_runtime_environment(
            lock_path,
            target_dir=target,
            uv_executable="uv",
            allow_model_downloads=True,
        )

    assert not target.exists()
    assert commands == []


def test_offline_failure_is_actionable_and_preserves_no_partial_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = write_lock(tmp_path, make_lock())
    target = tmp_path / "runtime"
    install_fake_uv(monkeypatch, fail_stage="package-sync")

    with pytest.raises(RuntimeProvisionError, match="Offline mode requires") as error:
        sync_runtime_environment(
            lock_path,
            target_dir=target,
            uv_executable="uv",
            offline=True,
        )

    assert "secret" not in str(error.value)
    assert "/tmp/private-cache" not in str(error.value)
    assert active_runtime_environment(target) is None
    assert list((target / "generations").iterdir()) == []


def test_failed_update_keeps_previous_generation_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_lock = make_lock()
    lock_path = write_lock(tmp_path, first_lock)
    target = tmp_path / "runtime"
    install_fake_uv(monkeypatch)
    first = sync_runtime_environment(lock_path, target_dir=target, uv_executable="uv")

    second_lock = make_lock("0.6.1")
    second_lock_path = tmp_path / "second.lock.json"
    write_runtime_lock(second_lock_path, second_lock)
    install_fake_uv(monkeypatch, fail_stage="package-sync")

    with pytest.raises(RuntimeProvisionError, match="package-sync"):
        sync_runtime_environment(
            second_lock_path, target_dir=target, uv_executable="uv"
        )

    assert active_runtime_environment(target) == first
    assert list((target / "generations").iterdir()) == [first.environment_dir]


def test_rollback_switches_between_preserved_generations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_lock = make_lock()
    first_lock_path = write_lock(tmp_path, first_lock)
    target = tmp_path / "runtime"
    install_fake_uv(monkeypatch)
    first = sync_runtime_environment(
        first_lock_path, target_dir=target, uv_executable="uv"
    )

    second_lock = make_lock("0.6.1")
    second_lock_path = tmp_path / "second.lock.json"
    write_runtime_lock(second_lock_path, second_lock)
    install_fake_uv(monkeypatch)
    second = sync_runtime_environment(
        second_lock_path, target_dir=target, uv_executable="uv"
    )

    assert active_runtime_environment(target) == second
    assert rollback_runtime_environment(target) == first
    assert active_runtime_environment(target) == first
    assert rollback_runtime_environment(target) == second
    assert active_runtime_environment(target) == second
    assert first.environment_dir.is_dir()
    assert second.environment_dir.is_dir()


def test_sync_rejects_cross_platform_lock_before_running_uv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ttsforge.runtime.provision.platform.system", lambda: "Linux")
    monkeypatch.setattr("ttsforge.runtime.provision.platform.machine", lambda: "x86_64")
    lock = make_lock()
    windows_lock = RuntimeLock(
        spec_hash=lock.spec_hash,
        python_version=lock.python_version,
        python_platform="x86_64-pc-windows-msvc",
        os="windows",
        arch="x86_64",
        accelerator="cpu",
        runtime="native",
        uv_version=lock.uv_version,
        packages=lock.packages,
    )
    lock_path = write_lock(tmp_path, windows_lock)
    commands, _ = install_fake_uv(monkeypatch)

    with pytest.raises(RuntimeProvisionError, match="cannot provision windows/x86_64"):
        sync_runtime_environment(
            lock_path, target_dir=tmp_path / "runtime", uv_executable="uv"
        )

    assert commands == []


def test_sync_rejects_uv_version_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = write_lock(tmp_path, make_lock())
    commands, _ = install_fake_uv(monkeypatch, version="uv 0.12.0")

    with pytest.raises(RuntimeProvisionError, match="lock requires uv 0.11.21"):
        sync_runtime_environment(
            lock_path, target_dir=tmp_path / "runtime", uv_executable="uv"
        )

    assert len(commands) == 1


def test_target_lock_serializes_concurrent_operations(tmp_path: Path) -> None:
    target = tmp_path / "runtime"
    target.mkdir()
    acquired = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with _target_lock(target, 2):
            acquired.set()
            release.wait(2)

    thread = threading.Thread(target=holder)
    thread.start()
    assert acquired.wait(1)
    try:
        with (
            pytest.raises(RuntimeProvisionError, match="another runtime operation"),
            _target_lock(target, 0.05),
        ):
            pytest.fail("second operation acquired the target lock")
    finally:
        release.set()
        thread.join(2)

    assert not thread.is_alive()
