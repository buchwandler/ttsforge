from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest

from ttsforge.runtime.lock import (
    LockedDistribution,
    RuntimeLock,
    RuntimeLockError,
    _runtime_requirements,
    load_runtime_lock,
    parse_uv_pylock,
    resolve_runtime_lock,
    verify_runtime_lock,
    write_runtime_lock,
)
from ttsforge.runtime.spec import RuntimeSpec, parse_runtime_spec

HASH_A = "a" * 64
HASH_B = "b" * 64
INDEX = "https://pypi.org"
ARTIFACTS = "https://files.pythonhosted.org"


def make_spec() -> RuntimeSpec:
    return parse_runtime_spec(
        {
            "schema": "ttsforge-runtime",
            "version": 1,
            "python": {"version": "3.13"},
            "ttsforge": {"version": "0.6.0"},
            "platform": {"os": "linux", "arch": "x86_64", "accelerator": "cpu"},
            "engines": {"enabled": ["kokoro"]},
            "models": {"spacy": {"languages": ["en"], "size": "lg"}},
        },
        known_engine_ids={"kokoro"},
    )


def make_lock(spec: RuntimeSpec) -> RuntimeLock:
    return RuntimeLock(
        spec_hash=spec.spec_hash,
        python_version="3.13",
        python_platform="x86_64-unknown-linux-gnu",
        os="linux",
        arch="x86_64",
        accelerator="cpu",
        runtime="native",
        uv_version="uv 0.11.21",
        packages=(
            LockedDistribution(
                "readio", "0.6.14", (ARTIFACTS, INDEX), (f"sha256:{HASH_A}",)
            ),
            LockedDistribution(
                "ttsforge", "0.6.0", (ARTIFACTS, INDEX), (f"sha256:{HASH_B}",)
            ),
        ),
    )


def pylock_package(name: str, version: str, digest: str = HASH_A) -> dict[str, Any]:
    return {
        "name": name,
        "version": version,
        "index": "https://pypi.org/simple/",
        "sdist": {
            "url": f"{ARTIFACTS}/packages/{name}.tar.gz",
            "hashes": {"sha256": digest},
        },
        "wheels": [
            {
                "url": f"{ARTIFACTS}/packages/{name}-py3-none-any.whl",
                "hashes": {"sha256": HASH_B},
            }
        ],
    }


def pylock_toml() -> str:
    return f'''lock-version = "1.0"
created-by = "uv 0.11.21"

[[packages]]
name = "readio"
version = "0.6.14"
index = "https://pypi.org/simple/"
[[packages.wheels]]
url = "{ARTIFACTS}/readio-0.6.14-py3-none-any.whl"
hashes = {{ sha256 = "{HASH_A}" }}

[[packages]]
name = "ttsforge"
version = "0.6.0"
index = "https://pypi.org/simple/"
[[packages.wheels]]
url = "{ARTIFACTS}/ttsforge-0.6.0-py3-none-any.whl"
hashes = {{ sha256 = "{HASH_B}" }}
'''


def test_pylock_conversion_preserves_markers_hashes_and_source_origins() -> None:
    package = pylock_package("Example_Pkg", "1.2.3")
    package["marker"] = "sys_platform == 'linux'"
    package["requires-python"] = ">=3.10"

    distributions = parse_uv_pylock({"lock-version": "1.0", "packages": [package]})

    assert len(distributions) == 1
    distribution = distributions[0]
    assert distribution.name == "example-pkg"
    assert distribution.version == "1.2.3"
    assert distribution.marker == "sys_platform == 'linux'"
    assert distribution.requires_python == ">=3.10"
    assert distribution.sources == (ARTIFACTS, INDEX)
    assert distribution.hashes == (f"sha256:{HASH_A}", f"sha256:{HASH_B}")


@pytest.mark.parametrize(
    "package",
    [
        {
            "name": "local-pkg",
            "version": "1.0",
            "path": "../local-pkg",
            "wheels": [],
        },
        {
            "name": "private-pkg",
            "version": "1.0",
            "index": "https://user:secret@example.invalid/simple",
            "wheels": [],
        },
        {
            "name": "query-pkg",
            "version": "1.0",
            "index": "https://example.invalid/simple?token=secret",
            "wheels": [],
        },
    ],
)
def test_pylock_rejects_nonportable_or_secret_sources(
    package: dict[str, object],
) -> None:
    with pytest.raises(RuntimeLockError):
        parse_uv_pylock({"lock-version": "1.0", "packages": [package]})


def test_pylock_requires_package_hashes() -> None:
    package = {
        "name": "missing-hash",
        "version": "1.0",
        "index": "https://pypi.org/simple",
        "wheels": [{"url": f"{ARTIFACTS}/missing-hash.whl", "hashes": {}}],
    }

    with pytest.raises(RuntimeLockError, match="SHA-256"):
        parse_uv_pylock({"lock-version": "1.0", "packages": [package]})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", "1.0; --index-url=https://evil.invalid"),
        ("marker", "sys_platform == 'linux'\n--index-url=https://evil.invalid"),
    ],
)
def test_pylock_rejects_requirements_file_injection(field: str, value: str) -> None:
    package = pylock_package("safe-package", "1.0.0")
    package[field] = value

    with pytest.raises(RuntimeLockError):
        parse_uv_pylock({"lock-version": "1.0", "packages": [package]})


def test_runtime_lock_round_trip_and_identity_verification(tmp_path: Path) -> None:
    spec = make_spec()
    lock = make_lock(spec)
    path = tmp_path / "runtime.lock.json"

    write_runtime_lock(path, lock)
    loaded = load_runtime_lock(path, expected_spec_hash=spec.spec_hash)
    verify_runtime_lock(loaded, spec)

    assert loaded == lock
    assert loaded.lock_hash == lock.lock_hash
    assert "files.pythonhosted.org" in path.read_text(encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))["lock_hash"] == lock.lock_hash


def test_runtime_lock_identity_is_deterministic_across_input_order() -> None:
    spec = make_spec()
    lock = make_lock(spec)
    reordered_packages = tuple(
        replace(
            package,
            sources=tuple(reversed(package.sources)),
            hashes=tuple(reversed(package.hashes)),
        )
        for package in reversed(lock.packages)
    )
    reordered = replace(lock, packages=reordered_packages)

    assert reordered.lock_hash == lock.lock_hash
    assert reordered.canonical_json == lock.canonical_json


def test_runtime_lock_verification_rejects_another_platform() -> None:
    spec = make_spec()
    windows_lock = replace(
        make_lock(spec),
        python_platform="x86_64-pc-windows-msvc",
        os="windows",
    )

    with pytest.raises(RuntimeLockError, match="does not match the requested spec"):
        verify_runtime_lock(windows_lock, spec)


def test_runtime_lock_load_rejects_tampering_and_wrong_spec(tmp_path: Path) -> None:
    spec = make_spec()
    lock = make_lock(spec)
    path = tmp_path / "runtime.lock.json"
    write_runtime_lock(path, lock)

    with pytest.raises(
        RuntimeLockError, match="does not match the requested runtime spec"
    ):
        load_runtime_lock(path, expected_spec_hash=f"sha256:{'0' * 64}")

    document = json.loads(path.read_text(encoding="utf-8"))
    document["packages"][0]["version"] = "9.9.9"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(RuntimeLockError, match="lock_hash"):
        load_runtime_lock(path)


def test_runtime_lock_rejects_duplicate_json_fields(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.json"
    path.write_text('{"schema":"a","schema":"b"}', encoding="utf-8")

    with pytest.raises(RuntimeLockError, match="duplicate JSON field 'schema'"):
        load_runtime_lock(path)


def test_runtime_lock_checks_target_platform_consistency(tmp_path: Path) -> None:
    spec = make_spec()
    lock = replace(make_lock(spec), python_platform="x86_64-pc-windows-msvc")
    path = tmp_path / "runtime.lock.json"
    write_runtime_lock(path, lock)

    with pytest.raises(
        RuntimeLockError, match="does not match its OS and architecture"
    ):
        load_runtime_lock(path)


def test_runtime_requirements_request_readio_engine_and_model_extras(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "ttsforge.runtime.lock._readio_extras", lambda: {"kokoro", "spacy"}
    )

    assert _runtime_requirements(make_spec()) == [
        "ttsforge==0.6.0",
        "readio[kokoro,spacy]",
    ]


def test_target_resolution_uses_uv_platform_and_keeps_lock_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = make_spec()
    commands: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        commands.append(list(command))
        assert kwargs["check"] is False
        assert kwargs["timeout"] == 5
        if command[1] == "--version":
            return CompletedProcess(
                command,
                0,
                stdout="uv 0.11.21 (x86_64-unknown-linux-gnu)\n",
                stderr="",
            )
        requirements_path = Path(command[3])
        assert requirements_path.read_text(encoding="utf-8").splitlines() == [
            "ttsforge==0.6.0",
            "readio[kokoro,spacy]",
        ]
        output_path = Path(command[command.index("--output-file") + 1])
        assert output_path.name == "pylock.toml"
        output_path.write_text(pylock_toml(), encoding="utf-8")
        return CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(
        "ttsforge.runtime.lock._readio_extras", lambda: {"kokoro", "spacy"}
    )
    monkeypatch.setattr("ttsforge.runtime.lock.subprocess.run", fake_run)

    lock = resolve_runtime_lock(spec, uv_executable="uv", timeout_seconds=5)

    compile_command = commands[1]
    assert compile_command[:3] == ["uv", "pip", "compile"]
    assert compile_command[compile_command.index("--python-version") + 1] == "3.13"
    assert (
        compile_command[compile_command.index("--python-platform") + 1]
        == "x86_64-unknown-linux-gnu"
    )
    assert lock.spec_hash == spec.spec_hash
    assert [package.name for package in lock.packages] == ["readio", "ttsforge"]
    verify_runtime_lock(lock, spec)


def test_uv_failures_are_reported_without_registry_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        return CompletedProcess(
            command,
            2,
            stdout="",
            stderr=(
                "failed https://user:secret@example.invalid/token?key=secret "
                "/tmp/private-cache"
            ),
        )

    monkeypatch.setattr("ttsforge.runtime.lock.subprocess.run", fake_run)

    from ttsforge.runtime.lock import _run_uv

    with pytest.raises(RuntimeLockError) as error:
        _run_uv(["uv", "--version"], 1)
    assert "secret" not in str(error.value)
    assert "/tmp/private-cache" not in str(error.value)


def test_runtime_lock_schema_is_versioned_and_strict() -> None:
    schema_path = (
        Path(__file__).parents[1] / "schemas/ttsforge-runtime-lock-v1.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    assert schema["$id"] == "urn:ttsforge:runtime-lock:v1"
    assert schema["properties"]["schema"]["const"] == "ttsforge-runtime-lock"
    assert schema["additionalProperties"] is False
