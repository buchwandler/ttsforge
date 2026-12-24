"""Strict, portable TTSForge runtime specifications."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


_SCHEMA = "ttsforge-runtime"
_FIELD_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_MODEL_ID = re.compile(
    r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(?:/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$"
)
_VERSION = re.compile(
    r"^[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?"
    r"(?:\+[A-Za-z0-9.]+)?$"
)
_PYTHON = re.compile(r"^3\.([0-9]+)$")
_SHA256 = re.compile(r"^(?:sha256:)?[0-9a-fA-F]{64}$")
_WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_SHELL_CHARACTERS = frozenset(";&|$`<>\"'\\\n\r")


class RuntimeSpecError(ValueError):
    """A runtime specification error tied to its field path."""

    def __init__(self, field: str, message: str) -> None:
        self.field = field
        self.message = message
        super().__init__(f"{field}: {message}")


@dataclass(frozen=True, slots=True)
class PythonSpec:
    version: str


@dataclass(frozen=True, slots=True)
class TTSForgeSpec:
    version: str


@dataclass(frozen=True, slots=True)
class PlatformSpec:
    os: str
    arch: str
    accelerator: str
    runtime: str


@dataclass(frozen=True, slots=True)
class ModelSpec:
    name: str
    languages: tuple[str, ...] | None = None
    size: str | None = None
    provider: str | None = None
    model_id: str | None = None
    revision: str | None = None
    checksum: str | None = None
    license: str | None = None
    availability: str | None = None

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {}
        if self.languages is not None:
            result["languages"] = list(self.languages)
        for name in (
            "size",
            "provider",
            "model_id",
            "revision",
            "checksum",
            "license",
            "availability",
        ):
            value = getattr(self, name)
            if value is not None:
                result[name] = value
        return result


@dataclass(frozen=True, slots=True)
class RuntimeSpec:
    python: PythonSpec
    ttsforge: TTSForgeSpec
    platform: PlatformSpec
    enabled_engines: tuple[str, ...]
    models: tuple[ModelSpec, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": _SCHEMA,
            "version": 1,
            "python": {"version": self.python.version},
            "ttsforge": {"version": self.ttsforge.version},
            "platform": {
                "os": self.platform.os,
                "arch": self.platform.arch,
                "accelerator": self.platform.accelerator,
                "runtime": self.platform.runtime,
            },
            "engines": {"enabled": list(self.enabled_engines)},
            "models": {
                model.name: model.to_dict()
                for model in sorted(self.models, key=lambda item: item.name)
            },
        }

    @property
    def canonical_json(self) -> str:
        return json.dumps(
            self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )

    @property
    def spec_hash(self) -> str:
        digest = hashlib.sha256(self.canonical_json.encode("utf-8")).hexdigest()
        return f"sha256:{digest}"


def parse_runtime_spec(
    data: object, *, known_engine_ids: Collection[str] | None = None
) -> RuntimeSpec:
    """Validate and normalize a decoded TOML or JSON runtime object."""
    root = _mapping(data, "document")
    _allowed(
        root,
        {"schema", "version", "python", "ttsforge", "platform", "engines", "models"},
        "document",
    )
    if root.get("schema") != _SCHEMA:
        raise RuntimeSpecError("schema", f"must be {_SCHEMA!r}")
    if type(root.get("version")) is not int or root["version"] != 1:
        raise RuntimeSpecError("version", "must be integer 1")

    python_data = _mapping(_required(root, "python", "document"), "python")
    _allowed(python_data, {"version"}, "python")
    python_version = _string(
        _required(python_data, "version", "python"), "python.version"
    )
    python_match = _PYTHON.fullmatch(python_version)
    if python_match is None or int(python_match.group(1)) < 10:
        raise RuntimeSpecError(
            "python.version", "must be a supported Python version of 3.10 or newer"
        )

    ttsforge_data = _mapping(_required(root, "ttsforge", "document"), "ttsforge")
    _allowed(ttsforge_data, {"version"}, "ttsforge")
    ttsforge_version = _string(
        _required(ttsforge_data, "version", "ttsforge"), "ttsforge.version"
    )
    if _VERSION.fullmatch(ttsforge_version) is None:
        raise RuntimeSpecError(
            "ttsforge.version", "must be an exact PEP 440 release version"
        )

    platform_data = _mapping(_required(root, "platform", "document"), "platform")
    _allowed(platform_data, {"os", "arch", "accelerator", "runtime"}, "platform")
    os_name = _choice(
        _required(platform_data, "os", "platform"),
        "platform.os",
        {"linux", "windows", "macos"},
    )
    arch = _choice(
        _required(platform_data, "arch", "platform"),
        "platform.arch",
        {"x86_64", "aarch64"},
    )
    accelerator = _choice(
        _required(platform_data, "accelerator", "platform"),
        "platform.accelerator",
        {"cpu", "cuda", "metal", "rocm"},
    )
    runtime = _choice(
        platform_data.get("runtime", "native"),
        "platform.runtime",
        {"native", "container"},
    )
    _validate_platform(os_name, arch, accelerator, runtime)

    engines_data = _mapping(_required(root, "engines", "document"), "engines")
    _allowed(engines_data, {"enabled"}, "engines")
    enabled_data = _required(engines_data, "enabled", "engines")
    if not isinstance(enabled_data, list):
        raise RuntimeSpecError("engines.enabled", "must be an array of engine IDs")
    enabled = tuple(
        _identifier(value, f"engines.enabled[{index}]")
        for index, value in enumerate(enabled_data)
    )
    if len(set(enabled)) != len(enabled):
        raise RuntimeSpecError(
            "engines.enabled", "must not contain duplicate engine IDs"
        )
    if known_engine_ids is None:
        known_engine_ids = _readio_engine_ids()
    unknown = sorted(set(enabled).difference(known_engine_ids))
    if unknown:
        raise RuntimeSpecError(
            "engines.enabled", f"unknown Readio engine ID(s): {', '.join(unknown)}"
        )

    models_data = root.get("models", {})
    models_mapping = _mapping(models_data, "models")
    models: list[ModelSpec] = []
    for name in sorted(models_mapping):
        if not isinstance(name, str) or _FIELD_NAME.fullmatch(name) is None:
            raise RuntimeSpecError("models", f"invalid model key {name!r}")
        model_path = f"models.{name}"
        model_data = _mapping(models_mapping[name], model_path)
        _allowed(
            model_data,
            {
                "languages",
                "size",
                "provider",
                "model_id",
                "revision",
                "checksum",
                "license",
                "availability",
            },
            model_path,
        )
        languages_data = model_data.get("languages")
        languages: tuple[str, ...] | None = None
        if languages_data is not None:
            if not isinstance(languages_data, list):
                raise RuntimeSpecError(
                    f"{model_path}.languages", "must be an array of language tags"
                )
            languages = tuple(
                _language(value, f"{model_path}.languages[{index}]")
                for index, value in enumerate(languages_data)
            )
            if len(set(languages)) != len(languages):
                raise RuntimeSpecError(
                    f"{model_path}.languages", "must not contain duplicates"
                )
        size = _optional_identifier(model_data, "size", model_path)
        provider = _optional_identifier(model_data, "provider", model_path)
        model_id = _optional_model_id(model_data, model_path)
        if (provider is None) != (model_id is None):
            raise RuntimeSpecError(
                model_path, "provider and model_id must be specified together"
            )
        revision = _optional_reference(model_data, "revision", model_path)
        checksum = model_data.get("checksum")
        if checksum is not None:
            checksum = _string(checksum, f"{model_path}.checksum")
            if _SHA256.fullmatch(checksum) is None:
                raise RuntimeSpecError(
                    f"{model_path}.checksum", "must be a SHA-256 digest"
                )
            checksum = f"sha256:{checksum.removeprefix('sha256:').lower()}"
        license_value = _optional_identifier(model_data, "license", model_path)
        availability = model_data.get("availability")
        if availability is not None:
            availability = _choice(
                availability,
                f"{model_path}.availability",
                {"available", "gated", "unknown"},
            )
        models.append(
            ModelSpec(
                name=name,
                languages=languages,
                size=size,
                provider=provider,
                model_id=model_id,
                revision=revision,
                checksum=checksum,
                license=license_value,
                availability=availability,
            )
        )

    return RuntimeSpec(
        python=PythonSpec(python_version),
        ttsforge=TTSForgeSpec(ttsforge_version),
        platform=PlatformSpec(os_name, arch, accelerator, runtime),
        enabled_engines=enabled,
        models=tuple(models),
    )


def load_runtime_spec(
    path: str | Path, *, known_engine_ids: Collection[str] | None = None
) -> RuntimeSpec:
    """Load a strict TOML or JSON spec from a local file."""
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise RuntimeSpecError("document", f"cannot read {source}: {error}") from error
    try:
        if source.suffix.lower() == ".json":
            data = json.loads(text, object_pairs_hook=_unique_json_object)
        elif source.suffix.lower() == ".toml":
            data = tomllib.loads(text)
        else:
            raise RuntimeSpecError("document", "file extension must be .json or .toml")
    except RuntimeSpecError:
        raise
    except (json.JSONDecodeError, tomllib.TOMLDecodeError, ValueError) as error:
        raise RuntimeSpecError(
            "document", f"invalid {source.suffix.lower().lstrip('.')} document: {error}"
        ) from error
    return parse_runtime_spec(data, known_engine_ids=known_engine_ids)


def _readio_engine_ids() -> Collection[str]:
    try:
        from ..readio_backend import ReadioBackend

        return tuple(engine.id for engine in ReadioBackend().list_engines())
    except Exception as error:
        raise RuntimeSpecError(
            "engines.enabled",
            f"cannot discover engine IDs through Readio's public API: {error}",
        ) from error


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeSpecError("document", f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def _mapping(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise RuntimeSpecError(field, "must be an object/table")
    if any(not isinstance(key, str) for key in value):
        raise RuntimeSpecError(field, "field names must be strings")
    return value


def _allowed(data: Mapping[str, object], names: set[str], field: str) -> None:
    unknown = sorted(set(data).difference(names))
    if unknown:
        raise RuntimeSpecError(f"{field}.{unknown[0]}", "unknown field")


def _required(data: Mapping[str, object], name: str, field: str) -> object:
    if name not in data:
        raise RuntimeSpecError(f"{field}.{name}", "required field is missing")
    return data[name]


def _string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise RuntimeSpecError(
            field, "must be a non-empty string without surrounding whitespace"
        )
    if (
        "://" in value
        or value.startswith(("/", "~/", "file:"))
        or _WINDOWS_PATH.match(value)
        or any(character in _SHELL_CHARACTERS for character in value)
    ):
        raise RuntimeSpecError(
            field, "URLs, local paths and shell fragments are not allowed"
        )
    return value


def _identifier(value: object, field: str) -> str:
    text = _string(value, field)
    if _IDENTIFIER.fullmatch(text) is None:
        raise RuntimeSpecError(field, "must be a simple identifier")
    return text


def _optional_identifier(
    data: Mapping[str, object], name: str, parent: str
) -> str | None:
    value = data.get(name)
    return None if value is None else _identifier(value, f"{parent}.{name}")


def _optional_model_id(data: Mapping[str, object], parent: str) -> str | None:
    return _optional_reference(data, "model_id", parent)


def _optional_reference(
    data: Mapping[str, object], name: str, parent: str
) -> str | None:
    value = data.get(name)
    if value is None:
        return None
    text = _string(value, f"{parent}.{name}")
    if _MODEL_ID.fullmatch(text) is None or any(
        part in {".", ".."} for part in text.split("/")
    ):
        raise RuntimeSpecError(
            f"{parent}.{name}", "must be a portable model identifier"
        )
    return text


def _language(value: object, field: str) -> str:
    text = _string(value, field)
    if _LANGUAGE.fullmatch(text) is None:
        raise RuntimeSpecError(field, "must be a language tag")
    return text


def _choice(value: object, field: str, choices: set[str]) -> str:
    text = _string(value, field)
    if text not in choices:
        raise RuntimeSpecError(field, f"must be one of {', '.join(sorted(choices))}")
    return text


def _validate_platform(os_name: str, arch: str, accelerator: str, runtime: str) -> None:
    if runtime == "container" and os_name != "linux":
        raise RuntimeSpecError("platform.runtime", "container targets must use Linux")
    if accelerator == "cuda" and (os_name != "linux" or arch != "x86_64"):
        raise RuntimeSpecError(
            "platform.accelerator", "CUDA v1 targets require Linux x86_64"
        )
    if accelerator == "metal" and (
        os_name != "macos" or arch != "aarch64" or runtime != "native"
    ):
        raise RuntimeSpecError(
            "platform.accelerator", "Metal v1 targets require native macOS aarch64"
        )
    if accelerator == "rocm":
        raise RuntimeSpecError(
            "platform.accelerator", "ROCm is not supported by runtime spec v1"
        )
