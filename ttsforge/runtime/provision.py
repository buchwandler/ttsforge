"""Staged, isolated runtime environment provisioning."""

from __future__ import annotations

import errno
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .lock import RuntimeLock, load_runtime_lock

_ACTIVATION_SCHEMA = "ttsforge-runtime-activation"
_GENERATION = re.compile(r"^[0-9a-f]{64}-[0-9a-f]{32}$")


class RuntimeProvisionError(RuntimeError):
    """A runtime environment provisioning or activation failure."""

    def __init__(self, stage: str, message: str) -> None:
        self.stage = stage
        super().__init__(f"{stage}: {message}")


@dataclass(frozen=True, slots=True)
class RuntimeEnvironment:
    target_dir: Path
    environment_dir: Path
    python_executable: Path
    lock_hash: str


@dataclass(frozen=True, slots=True)
class _Activation:
    generation: str
    lock_hash: str

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": _ACTIVATION_SCHEMA,
            "version": 1,
            "generation": self.generation,
            "lock_hash": self.lock_hash,
        }


def sync_runtime_environment(
    lock_path: str | Path,
    *,
    target_dir: str | Path,
    uv_executable: str | Path,
    offline: bool = False,
    allow_model_downloads: bool = False,
    cache_dir: str | Path | None = None,
    timeout_seconds: float = 600,
    lock_timeout_seconds: float = 300,
) -> RuntimeEnvironment:
    """Build and activate a fresh environment without mutating its predecessor."""
    if allow_model_downloads:
        raise RuntimeProvisionError(
            "model-policy",
            "model provisioning is unavailable without an authoritative Readio model "
            "manifest; runtime sync only installs locked Python distributions",
        )
    if timeout_seconds <= 0 or lock_timeout_seconds <= 0:
        raise ValueError("provisioning timeouts must be positive")
    lock = load_runtime_lock(lock_path)
    _runtime_packages(lock)
    _require_host_target(lock)
    executable = str(uv_executable)
    if not executable:
        raise ValueError("uv_executable must not be empty")
    uv_version = _uv_version(executable, timeout_seconds)
    if uv_version != lock.uv_version:
        raise RuntimeProvisionError(
            "resolver",
            f"lock requires {lock.uv_version}, but selected uv is {uv_version}",
        )

    try:
        target = _target_path(target_dir, create=True)
        cache = _cache_path(target, cache_dir)
        generations = target / "generations"
        with _target_lock(target, lock_timeout_seconds):
            _ensure_generations_directory(generations)
            cache.mkdir(parents=True, exist_ok=True)
            previous = _read_activation(target / "active.json", generations)
            generation_name = (
                f"{lock.lock_hash.removeprefix('sha256:')}-{uuid.uuid4().hex}"
            )
            generation = generations / generation_name
            activated = False
            try:
                _run_uv(
                    [
                        executable,
                        "venv",
                        str(generation),
                        "--python",
                        lock.python_version,
                        "--no-project",
                        "--no-python-downloads",
                        "--cache-dir",
                        str(cache),
                        "--no-progress",
                        "--color",
                        "never",
                        *_offline_args(offline),
                    ],
                    stage="venv",
                    timeout_seconds=timeout_seconds,
                    offline=offline,
                )
                python_executable = _python_executable(generation)
                requirements = generation / ".ttsforge-requirements.txt"
                requirements.write_text(_requirements_text(lock), encoding="utf-8")
                try:
                    _run_uv(
                        [
                            executable,
                            "pip",
                            "sync",
                            str(requirements),
                            "--python",
                            str(python_executable),
                            "--require-hashes",
                            "--strict",
                            "--python-version",
                            lock.python_version,
                            "--python-platform",
                            lock.python_platform,
                            "--cache-dir",
                            str(cache),
                            "--no-progress",
                            "--color",
                            "never",
                            *_offline_args(offline),
                        ],
                        stage="package-sync",
                        timeout_seconds=timeout_seconds,
                        offline=offline,
                    )
                finally:
                    requirements.unlink(missing_ok=True)
                _verify_environment(
                    python_executable, lock, timeout_seconds=timeout_seconds
                )
                activation = _Activation(generation_name, lock.lock_hash)
                if previous is not None:
                    _write_activation(target / "previous.json", previous)
                _write_activation(target / "active.json", activation)
                activated = True
                return RuntimeEnvironment(
                    target, generation, python_executable, lock.lock_hash
                )
            finally:
                if not activated and generation.exists():
                    shutil.rmtree(generation)
    except RuntimeProvisionError:
        raise
    except OSError as error:
        raise RuntimeProvisionError("filesystem", str(error)) from error


def active_runtime_environment(target_dir: str | Path) -> RuntimeEnvironment | None:
    """Return the active generation, or None when the target has not been synced."""
    target = _target_path(target_dir, create=False)
    generations = target / "generations"
    activation = _read_activation(target / "active.json", generations)
    if activation is None:
        return None
    generation = generations / activation.generation
    return RuntimeEnvironment(
        target,
        generation,
        _python_executable(generation),
        activation.lock_hash,
    )


def rollback_runtime_environment(
    target_dir: str | Path, *, lock_timeout_seconds: float = 300
) -> RuntimeEnvironment:
    """Atomically switch the target to its previous verified generation."""
    if lock_timeout_seconds <= 0:
        raise ValueError("lock_timeout_seconds must be positive")
    target = _target_path(target_dir, create=False)
    generations = target / "generations"
    try:
        with _target_lock(target, lock_timeout_seconds):
            current = _read_activation(target / "active.json", generations)
            previous = _read_activation(target / "previous.json", generations)
            if current is None or previous is None:
                raise RuntimeProvisionError(
                    "rollback", "no previous runtime generation is available"
                )
            _write_activation(target / "previous.json", current)
            _write_activation(target / "active.json", previous)
            generation = generations / previous.generation
            return RuntimeEnvironment(
                target,
                generation,
                _python_executable(generation),
                previous.lock_hash,
            )
    except RuntimeProvisionError:
        raise
    except OSError as error:
        raise RuntimeProvisionError("rollback", str(error)) from error


def _offline_args(offline: bool) -> list[str]:
    return ["--offline"] if offline else []


def _runtime_packages(lock: RuntimeLock) -> dict[str, str]:
    result: dict[str, str] = {}
    for name in ("ttsforge", "readio"):
        versions = [
            package.version for package in lock.packages if package.name == name
        ]
        if len(versions) != 1:
            raise RuntimeProvisionError(
                "lock", f"lock must contain exactly one {name} distribution"
            )
        result[name] = versions[0]
    return result


def _require_host_target(lock: RuntimeLock) -> None:
    system = platform.system().lower()
    host_os = "macos" if system == "darwin" else system
    machine = platform.machine().lower()
    host_arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    if (lock.os, lock.arch) != (host_os, host_arch):
        raise RuntimeProvisionError(
            "target",
            f"cannot provision {lock.os}/{lock.arch} on {host_os}/{host_arch}; "
            "sync requires the lock's target platform",
        )


def _uv_version(executable: str, timeout_seconds: float) -> str:
    output = _run_uv(
        [executable, "--version"], stage="resolver", timeout_seconds=timeout_seconds
    )
    if not output:
        raise RuntimeProvisionError("resolver", "uv returned no version output")
    fields = output.splitlines()[0].split()
    if len(fields) < 2 or fields[0] != "uv":
        raise RuntimeProvisionError(
            "resolver", "uv returned unrecognized version output"
        )
    return " ".join(fields[:2])


def _requirements_text(lock: RuntimeLock) -> str:
    lines: list[str] = []
    for package in lock.packages:
        requirement = f"{package.name}=={package.version}"
        if package.marker is not None:
            requirement += f" ; {package.marker}"
        hashes = " ".join(f"--hash={value}" for value in package.hashes)
        lines.append(f"{requirement} {hashes}")
    return "\n".join(lines) + "\n"


def _verify_environment(
    python_executable: Path, lock: RuntimeLock, *, timeout_seconds: float
) -> None:
    expected_packages = _runtime_packages(lock)
    script = (
        "import importlib.metadata as m, json, sys; "
        "version = f'{sys.version_info.major}.{sys.version_info.minor}'; "
        "expected = json.loads(sys.argv[2]); "
        "actual = {name: m.version(name) for name in expected}; "
        "print(json.dumps({'python': version, 'packages': actual}, sort_keys=True))"
    )
    command = [
        str(python_executable),
        "-I",
        "-c",
        script,
        lock.python_version,
        json.dumps(expected_packages, sort_keys=True),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeProvisionError(
            "verify", "environment inspection timed out"
        ) from error
    except OSError as error:
        raise RuntimeProvisionError(
            "verify", f"cannot run provisioned Python: {error}"
        ) from error
    if result.returncode != 0:
        detail = _sanitize_diagnostic(result.stderr or result.stdout)
        suffix = f": {detail}" if detail else ""
        raise RuntimeProvisionError(
            "verify", f"provisioned Python inspection failed{suffix}"
        )
    try:
        observed = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeProvisionError(
            "verify", "Python returned invalid verification JSON"
        ) from error
    expected = {"python": lock.python_version, "packages": expected_packages}
    if observed != expected:
        raise RuntimeProvisionError(
            "verify", "provisioned Python or package versions do not match the lock"
        )


def _run_uv(
    command: Sequence[str], *, stage: str, timeout_seconds: float, offline: bool = False
) -> str:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeProvisionError(
            stage, f"uv command timed out after {timeout_seconds:g} seconds"
        ) from error
    except OSError as error:
        raise RuntimeProvisionError(stage, f"cannot execute uv: {error}") from error
    if result.returncode != 0:
        output = _sanitize_diagnostic(result.stderr or result.stdout)
        detail = f": {output}" if output else ""
        offline_hint = (
            " Offline mode requires the requested Python and every exact locked "
            "distribution artifact to be available in the configured uv cache."
            if offline
            else ""
        )
        raise RuntimeProvisionError(
            stage,
            f"uv command failed with exit code {result.returncode}{detail}"
            f"{offline_hint}",
        )
    return result.stdout.strip()


def _target_path(target_dir: str | Path, *, create: bool) -> Path:
    target = Path(os.path.abspath(os.path.expanduser(os.fspath(target_dir))))
    if target.is_symlink():
        raise RuntimeProvisionError("target", "runtime target must not be a symlink")
    if target == target.parent:
        raise RuntimeProvisionError(
            "target", "filesystem root cannot be a runtime target"
        )
    if target.exists() and not target.is_dir():
        raise RuntimeProvisionError("target", "runtime target must be a directory")
    if create:
        target.mkdir(parents=True, exist_ok=True)
    elif not target.is_dir():
        raise RuntimeProvisionError("target", "runtime target does not exist")
    return target


def _cache_path(target: Path, cache_dir: str | Path | None) -> Path:
    cache = (
        Path(cache_dir).expanduser().absolute()
        if cache_dir is not None
        else target.parent / f".{target.name}.uv-cache"
    )
    resolved_cache = cache.resolve()
    resolved_target = target.resolve()
    if resolved_cache == resolved_target or resolved_target in resolved_cache.parents:
        raise RuntimeProvisionError(
            "cache", "uv cache must be outside the runtime target"
        )
    return cache


def _ensure_generations_directory(path: Path) -> None:
    if path.is_symlink():
        raise RuntimeProvisionError(
            "target", "runtime generations directory must not be a symlink"
        )
    path.mkdir(parents=True, exist_ok=True)


def _python_executable(environment_dir: Path) -> Path:
    if os.name == "nt":
        return environment_dir / "Scripts" / "python.exe"
    return environment_dir / "bin" / "python"


def _target_lock(target: Path, timeout_seconds: float) -> AbstractContextManager[None]:
    return _file_lock(target / ".sync.lock", timeout_seconds)


@contextmanager
def _file_lock(path: Path, timeout_seconds: float) -> Iterator[None]:
    if path.is_symlink():
        raise RuntimeProvisionError("lock", "runtime lock file must not be a symlink")
    with path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        deadline = time.monotonic() + timeout_seconds
        while True:
            stream.seek(0)
            try:
                _try_lock(stream)
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise RuntimeProvisionError(
                        "lock", f"cannot lock runtime target: {error}"
                    ) from error
                if time.monotonic() >= deadline:
                    raise RuntimeProvisionError(
                        "lock", "another runtime operation holds the target lock"
                    ) from error
                time.sleep(0.025)
        try:
            yield
        finally:
            stream.seek(0)
            _unlock(stream)


def _try_lock(stream: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        locking_name = "locking"
        mode_name = "LK_NBLCK"
        getattr(msvcrt, locking_name)(stream.fileno(), getattr(msvcrt, mode_name), 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(stream: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        locking_name = "locking"
        mode_name = "LK_UNLCK"
        getattr(msvcrt, locking_name)(stream.fileno(), getattr(msvcrt, mode_name), 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _read_activation(path: Path, generations: Path) -> _Activation | None:
    if generations.is_symlink():
        raise RuntimeProvisionError(
            "activation", "runtime generations directory must not be a symlink"
        )
    if path.is_symlink():
        raise RuntimeProvisionError("activation", f"{path.name} must not be a symlink")
    if not path.exists():
        return None
    try:
        raw = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeProvisionError(
            "activation", f"cannot read {path.name}: {error}"
        ) from error
    required = {"schema", "version", "generation", "lock_hash"}
    if not isinstance(raw, dict) or set(raw) != required:
        raise RuntimeProvisionError("activation", f"{path.name} has an invalid shape")
    if (
        raw["schema"] != _ACTIVATION_SCHEMA
        or type(raw["version"]) is not int
        or raw["version"] != 1
    ):
        raise RuntimeProvisionError(
            "activation", f"{path.name} uses an unsupported schema"
        )
    generation = raw["generation"]
    lock_hash = raw["lock_hash"]
    if not isinstance(generation, str) or _GENERATION.fullmatch(generation) is None:
        raise RuntimeProvisionError(
            "activation", f"{path.name} has an unsafe generation name"
        )
    if not isinstance(lock_hash, str) or lock_hash != f"sha256:{generation[:64]}":
        raise RuntimeProvisionError(
            "activation", f"{path.name} has an invalid lock identity"
        )
    environment = generations / generation
    if environment.is_symlink() or not environment.is_dir():
        raise RuntimeProvisionError(
            "activation", f"{path.name} points to a missing generation"
        )
    if not _python_executable(environment).is_file():
        raise RuntimeProvisionError(
            "activation", f"{path.name} generation has no Python executable"
        )
    return _Activation(generation, lock_hash)


def _write_activation(path: Path, activation: _Activation) -> None:
    _atomic_json(path, activation.to_dict())


def _atomic_json(path: Path, value: dict[str, object]) -> None:
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeProvisionError("activation", f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def _sanitize_diagnostic(value: str) -> str:
    output = re.sub(r"https?://[^\s]+", "<registry-url>", value)
    output = re.sub(r"(?:[A-Za-z]:)?[/\\][^\s:]+", "<path>", output)
    return output.strip()[-2000:]
