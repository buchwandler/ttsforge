"""Target-specific uv resolution and portable lock identity."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, metadata
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from .spec import RuntimeSpec

_LOCK_SCHEMA = "ttsforge-runtime-lock"
_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.!+_-]*$")
_MARKER = re.compile(r"^[A-Za-z0-9_ .,'\"=!<>()+-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UV_PLATFORMS = {
    ("linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("linux", "aarch64"): "aarch64-unknown-linux-gnu",
    ("windows", "x86_64"): "x86_64-pc-windows-msvc",
    ("windows", "aarch64"): "aarch64-pc-windows-msvc",
    ("macos", "x86_64"): "x86_64-apple-darwin",
    ("macos", "aarch64"): "aarch64-apple-darwin",
}


class RuntimeLockError(ValueError):
    """A runtime lock resolution or integrity failure."""


@dataclass(frozen=True, slots=True)
class LockedDistribution:
    name: str
    version: str
    sources: tuple[str, ...]
    hashes: tuple[str, ...]
    marker: str | None = None
    requires_python: str | None = None

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "name": self.name,
            "version": self.version,
            "sources": sorted(set(self.sources)),
            "hashes": sorted(set(self.hashes)),
        }
        if self.marker is not None:
            result["marker"] = self.marker
        if self.requires_python is not None:
            result["requires_python"] = self.requires_python
        return result


@dataclass(frozen=True, slots=True)
class RuntimeLock:
    spec_hash: str
    python_version: str
    python_platform: str
    os: str
    arch: str
    accelerator: str
    runtime: str
    uv_version: str
    packages: tuple[LockedDistribution, ...]

    def payload(self) -> dict[str, object]:
        return {
            "schema": _LOCK_SCHEMA,
            "version": 1,
            "spec_hash": self.spec_hash,
            "target": {
                "python_version": self.python_version,
                "python_platform": self.python_platform,
                "os": self.os,
                "arch": self.arch,
                "accelerator": self.accelerator,
                "runtime": self.runtime,
            },
            "resolver": {"name": "uv", "version": self.uv_version},
            "packages": [
                package.to_dict()
                for package in sorted(
                    self.packages,
                    key=lambda item: (item.name, item.marker or "", item.version),
                )
            ],
        }

    @property
    def lock_hash(self) -> str:
        canonical = json.dumps(
            self.payload(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"

    @property
    def canonical_json(self) -> str:
        data = self.payload()
        data["lock_hash"] = self.lock_hash
        return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def resolve_runtime_lock(
    spec: RuntimeSpec,
    *,
    uv_executable: str | Path,
    timeout_seconds: float = 600,
) -> RuntimeLock:
    """Resolve exact target distributions with uv using only trusted index config."""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    executable = str(uv_executable)
    if not executable:
        raise ValueError("uv_executable must not be empty")
    requirements = _runtime_requirements(spec)
    platform = _UV_PLATFORMS[(spec.platform.os, spec.platform.arch)]

    with tempfile.TemporaryDirectory(prefix="ttsforge-lock-") as temporary:
        directory = Path(temporary)
        requirements_file = directory / "requirements.in"
        pylock_file = directory / "pylock.toml"
        requirements_file.write_text("\n".join(requirements) + "\n", encoding="utf-8")
        version_output = _run_uv([executable, "--version"], timeout_seconds)
        if not version_output:
            raise RuntimeLockError("uv returned no version output")
        version_fields = version_output.splitlines()[0].split()
        if len(version_fields) < 2 or version_fields[0] != "uv":
            raise RuntimeLockError("uv returned unrecognized version output")
        uv_version = " ".join(version_fields[:2])
        command = [
            executable,
            "pip",
            "compile",
            str(requirements_file),
            "--format",
            "pylock.toml",
            "--generate-hashes",
            "--python-version",
            spec.python.version,
            "--python-platform",
            platform,
            "--output-file",
            str(pylock_file),
            "--no-progress",
        ]
        _run_uv(command, timeout_seconds)
        try:
            pylock = _load_toml(pylock_file)
        except OSError as error:
            raise RuntimeLockError(
                f"uv did not create its lock output: {error}"
            ) from error

    packages = parse_uv_pylock(pylock)
    return RuntimeLock(
        spec_hash=spec.spec_hash,
        python_version=spec.python.version,
        python_platform=platform,
        os=spec.platform.os,
        arch=spec.platform.arch,
        accelerator=spec.platform.accelerator,
        runtime=spec.platform.runtime,
        uv_version=uv_version,
        packages=packages,
    )


def parse_uv_pylock(data: object) -> tuple[LockedDistribution, ...]:
    """Extract exact packages, source origins and hashes from uv's PEP 751 lock."""
    root = _mapping(data, "pylock")
    if root.get("lock-version") != "1.0":
        raise RuntimeLockError("uv lock output must use pylock lock-version 1.0")
    packages_data = root.get("packages")
    if not isinstance(packages_data, list) or not packages_data:
        raise RuntimeLockError("uv lock output contains no resolved packages")

    packages: list[LockedDistribution] = []
    for index, value in enumerate(packages_data):
        field = f"packages[{index}]"
        package = _mapping(value, field)
        name = _normal_name(package.get("name"), f"{field}.name")
        version = _package_version(package.get("version"), f"{field}.version")
        if any(source in package for source in ("vcs", "directory", "path")):
            raise RuntimeLockError(f"{field}: local and VCS sources are not portable")

        sources: set[str] = set()
        index_url = package.get("index")
        if index_url is not None:
            sources.add(_source_origin(index_url, f"{field}.index"))
        hashes: set[str] = set()
        for artifact_name in ("archive", "sdist"):
            artifact = package.get(artifact_name)
            if artifact is not None:
                _collect_artifact(artifact, f"{field}.{artifact_name}", sources, hashes)
        wheels = package.get("wheels", [])
        if not isinstance(wheels, list):
            raise RuntimeLockError(f"{field}.wheels: must be an array")
        for wheel_index, wheel in enumerate(wheels):
            _collect_artifact(wheel, f"{field}.wheels[{wheel_index}]", sources, hashes)
        if not sources:
            raise RuntimeLockError(
                f"{field}: no portable distribution source was recorded"
            )
        if not hashes:
            raise RuntimeLockError(
                f"{field}: no SHA-256 distribution hash was recorded"
            )

        marker = package.get("marker")
        if marker is not None:
            marker = _package_marker(marker, f"{field}.marker")
        requires_python = package.get("requires-python")
        if requires_python is not None and (
            not isinstance(requires_python, str) or not requires_python
        ):
            raise RuntimeLockError(
                f"{field}.requires-python: must be a non-empty string"
            )
        packages.append(
            LockedDistribution(
                name=name,
                version=version,
                sources=tuple(sorted(sources)),
                hashes=tuple(sorted(hashes)),
                marker=marker,
                requires_python=requires_python,
            )
        )
    return tuple(
        sorted(packages, key=lambda item: (item.name, item.marker or "", item.version))
    )


def write_runtime_lock(path: str | Path, lock: RuntimeLock) -> None:
    """Atomically publish a portable JSON lock without registry credentials."""
    destination = Path(path)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(lock.canonical_json)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def load_runtime_lock(
    path: str | Path, *, expected_spec_hash: str | None = None
) -> RuntimeLock:
    """Load a JSON runtime lock and verify its canonical identity."""
    source = Path(path)
    try:
        raw = json.loads(
            source.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_object
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeLockError(f"cannot read runtime lock {source}: {error}") from error
    root = _mapping(raw, "lock")
    _allowed(
        root,
        {
            "schema",
            "version",
            "spec_hash",
            "target",
            "resolver",
            "packages",
            "lock_hash",
        },
        "lock",
    )
    if (
        root.get("schema") != _LOCK_SCHEMA
        or type(root.get("version")) is not int
        or root["version"] != 1
    ):
        raise RuntimeLockError("lock schema must be ttsforge-runtime-lock version 1")
    spec_hash = _hash(root.get("spec_hash"), "lock.spec_hash")
    if expected_spec_hash is not None and spec_hash != expected_spec_hash:
        raise RuntimeLockError(
            "lock.spec_hash does not match the requested runtime spec"
        )
    target = _mapping(root.get("target"), "lock.target")
    _allowed(
        target,
        {"python_version", "python_platform", "os", "arch", "accelerator", "runtime"},
        "lock.target",
    )
    resolver = _mapping(root.get("resolver"), "lock.resolver")
    _allowed(resolver, {"name", "version"}, "lock.resolver")
    if resolver.get("name") != "uv":
        raise RuntimeLockError("lock.resolver.name must be 'uv'")
    uv_version = _text(resolver.get("version"), "lock.resolver.version")
    package_data = root.get("packages")
    if not isinstance(package_data, list) or not package_data:
        raise RuntimeLockError("lock.packages must be a non-empty array")
    packages = tuple(
        _load_distribution(value, index) for index, value in enumerate(package_data)
    )
    python_version = _text(target.get("python_version"), "lock.target.python_version")
    python_platform = _text(
        target.get("python_platform"), "lock.target.python_platform"
    )
    target_os = _choice(
        target.get("os"), "lock.target.os", {"linux", "windows", "macos"}
    )
    target_arch = _choice(target.get("arch"), "lock.target.arch", {"x86_64", "aarch64"})
    accelerator = _choice(
        target.get("accelerator"),
        "lock.target.accelerator",
        {"cpu", "cuda", "metal", "rocm"},
    )
    runtime = _choice(
        target.get("runtime"), "lock.target.runtime", {"native", "container"}
    )
    _validate_lock_target(
        python_version, python_platform, target_os, target_arch, accelerator, runtime
    )
    result = RuntimeLock(
        spec_hash=spec_hash,
        python_version=python_version,
        python_platform=python_platform,
        os=target_os,
        arch=target_arch,
        accelerator=accelerator,
        runtime=runtime,
        uv_version=uv_version,
        packages=packages,
    )
    identities = [
        (package.name, package.version, package.marker) for package in packages
    ]
    if len(identities) != len(set(identities)):
        raise RuntimeLockError(
            "lock.packages contains a duplicate distribution identity"
        )
    expected_hash = _hash(root.get("lock_hash"), "lock.lock_hash")
    if result.lock_hash != expected_hash:
        raise RuntimeLockError("lock.lock_hash does not match the lock contents")
    return result


def verify_runtime_lock(lock: RuntimeLock, spec: RuntimeSpec) -> None:
    """Ensure a lock is bound to the exact runtime spec and selected target."""
    expected_platform = _UV_PLATFORMS[(spec.platform.os, spec.platform.arch)]
    if (
        lock.spec_hash != spec.spec_hash
        or lock.python_version != spec.python.version
        or lock.python_platform != expected_platform
        or lock.os != spec.platform.os
        or lock.arch != spec.platform.arch
        or lock.accelerator != spec.platform.accelerator
        or lock.runtime != spec.platform.runtime
    ):
        raise RuntimeLockError("runtime lock target does not match the requested spec")
    ttsforge_versions = [
        package.version for package in lock.packages if package.name == "ttsforge"
    ]
    if ttsforge_versions != [spec.ttsforge.version]:
        raise RuntimeLockError(
            "runtime lock does not contain the requested TTSForge version"
        )
    readio_versions = [
        package.version for package in lock.packages if package.name == "readio"
    ]
    if len(readio_versions) != 1:
        raise RuntimeLockError(
            "runtime lock does not contain exactly one Readio package"
        )


def _validate_lock_target(
    python_version: str,
    python_platform: str,
    os_name: str,
    arch: str,
    accelerator: str,
    runtime: str,
) -> None:
    python_match = re.fullmatch(r"3\.([0-9]+)", python_version)
    if python_match is None or int(python_match.group(1)) < 10:
        raise RuntimeLockError(
            "lock.target.python_version must be a supported Python version"
        )
    if _UV_PLATFORMS.get((os_name, arch)) != python_platform:
        raise RuntimeLockError(
            "lock.target.python_platform does not match its OS and architecture"
        )
    if accelerator == "cuda" and (os_name != "linux" or arch != "x86_64"):
        raise RuntimeLockError("lock.target has an unsupported CUDA platform")
    if accelerator == "metal" and (
        os_name != "macos" or arch != "aarch64" or runtime != "native"
    ):
        raise RuntimeLockError("lock.target has an unsupported Metal platform")
    if accelerator == "rocm":
        raise RuntimeLockError("lock.target uses unsupported accelerator 'rocm'")
    if runtime == "container" and os_name != "linux":
        raise RuntimeLockError(
            "lock.target container runtime is only supported on Linux"
        )


def _runtime_requirements(spec: RuntimeSpec) -> list[str]:
    extras = set(spec.enabled_engines)
    if any(model.name == "spacy" for model in spec.models):
        extras.add("spacy")
    if extras:
        available = _readio_extras()
        unknown = sorted(extras.difference(available))
        if unknown:
            raise RuntimeLockError(
                "Readio distribution metadata does not declare requested extra(s): "
                + ", ".join(unknown)
            )
    requirements = [f"ttsforge=={spec.ttsforge.version}"]
    if extras:
        requirements.append(f"readio[{','.join(sorted(extras))}]")
    return requirements


def _readio_extras() -> set[str]:
    try:
        return set(metadata("readio").get_all("Provides-Extra") or ())
    except PackageNotFoundError as error:
        raise RuntimeLockError("Readio distribution metadata is unavailable") from error


def _run_uv(command: Sequence[str], timeout_seconds: float) -> str:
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
        raise RuntimeLockError(
            f"uv command timed out after {timeout_seconds:g} seconds"
        ) from error
    except OSError as error:
        raise RuntimeLockError(f"cannot execute uv: {error}") from error
    if result.returncode != 0:
        output = _sanitize_output(result.stderr or result.stdout)
        detail = f": {output}" if output else ""
        raise RuntimeLockError(
            f"uv command failed with exit code {result.returncode}{detail}"
        )
    return result.stdout.strip()


def _sanitize_output(value: str) -> str:
    output = re.sub(r"https?://[^\s]+", "<registry-url>", value)
    output = re.sub(r"(?:[A-Za-z]:)?[/\\][^\s:]+", "<path>", output)
    return output.strip()[-2000:]


def _load_toml(path: Path) -> Mapping[str, object]:
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib
    try:
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise RuntimeLockError("uv lock output is invalid TOML") from error
    return cast(Mapping[str, object], parsed)


def _collect_artifact(
    value: object, field: str, sources: set[str], hashes: set[str]
) -> None:
    artifact = _mapping(value, field)
    if "path" in artifact:
        raise RuntimeLockError(f"{field}.path: local artifact paths are not portable")
    artifact_url = artifact.get("url")
    if artifact_url is None:
        raise RuntimeLockError(f"{field}.url: distribution URL is required")
    sources.add(_source_origin(artifact_url, f"{field}.url"))
    hashes_data = artifact.get("hashes")
    if not isinstance(hashes_data, Mapping):
        raise RuntimeLockError(f"{field}.hashes: hash table is required")
    sha256 = hashes_data.get("sha256")
    if not isinstance(sha256, str) or _SHA256.fullmatch(sha256) is None:
        raise RuntimeLockError(f"{field}.hashes.sha256: a SHA-256 hash is required")
    hashes.add(f"sha256:{sha256}")


def _source_origin(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise RuntimeLockError(f"{field}: source must be an HTTPS URL")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as error:
        raise RuntimeLockError(f"{field}: invalid source URL") from error
    if (
        parsed.scheme != "https"
        or hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeLockError(
            f"{field}: source must use HTTPS and must not contain credentials, "
            "query, or fragment"
        )
    host = hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    suffix = f":{port}" if port is not None and port != 443 else ""
    return f"https://{host}{suffix}"


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeLockError(f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def _mapping(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise RuntimeLockError(f"{field}: must be an object/table with string keys")
    return value


def _allowed(data: Mapping[str, object], names: set[str], field: str) -> None:
    unknown = sorted(set(data).difference(names))
    if unknown:
        raise RuntimeLockError(f"{field}.{unknown[0]}: unknown field")


def _normal_name(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise RuntimeLockError(f"{field}: must be a distribution name")
    name = re.sub(r"[-_.]+", "-", value).lower()
    if _NAME.fullmatch(name) is None:
        raise RuntimeLockError(f"{field}: invalid distribution name")
    return name


def _package_version(value: object, field: str) -> str:
    if not isinstance(value, str) or _VERSION.fullmatch(value) is None:
        raise RuntimeLockError(f"{field}: must be an exact distribution version")
    return value


def _package_marker(value: object, field: str) -> str:
    if not isinstance(value, str) or _MARKER.fullmatch(value) is None:
        raise RuntimeLockError(f"{field}: invalid environment marker")
    return value


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise RuntimeLockError(f"{field}: must be a non-empty string")
    return value


def _hash(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise RuntimeLockError(f"{field}: must be a SHA-256 identity")
    digest = value.removeprefix("sha256:")
    if _SHA256.fullmatch(digest) is None:
        raise RuntimeLockError(f"{field}: must be a SHA-256 identity")
    return value


def _choice(value: object, field: str, choices: set[str]) -> str:
    text = _text(value, field)
    if text not in choices:
        raise RuntimeLockError(f"{field}: unsupported value {text!r}")
    return text


def _load_distribution(value: object, index: int) -> LockedDistribution:
    field = f"lock.packages[{index}]"
    data = _mapping(value, field)
    _allowed(
        data,
        {"name", "version", "sources", "hashes", "marker", "requires_python"},
        field,
    )
    name = _normal_name(data.get("name"), f"{field}.name")
    version = _package_version(data.get("version"), f"{field}.version")
    source_data = data.get("sources")
    hashes_data = data.get("hashes")
    if not isinstance(source_data, list) or not source_data:
        raise RuntimeLockError(f"{field}.sources: must be a non-empty array")
    if not isinstance(hashes_data, list) or not hashes_data:
        raise RuntimeLockError(f"{field}.hashes: must be a non-empty array")
    sources = tuple(
        sorted({_source_origin(item, f"{field}.sources") for item in source_data})
    )
    hashes = tuple(sorted({_hash(item, f"{field}.hashes") for item in hashes_data}))
    if len(sources) != len(source_data):
        raise RuntimeLockError(f"{field}.sources: duplicate source origin")
    if len(hashes) != len(hashes_data):
        raise RuntimeLockError(f"{field}.hashes: duplicate hash")
    requires_python = data.get("requires_python")
    marker = data.get("marker")
    if marker is not None:
        marker = _package_marker(marker, f"{field}.marker")
    if requires_python is not None:
        requires_python = _text(requires_python, f"{field}.requires_python")
    return LockedDistribution(name, version, sources, hashes, marker, requires_python)
