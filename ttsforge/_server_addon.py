"""Compatibility loading for modules moved to the server addon."""

from __future__ import annotations

from importlib import import_module
from types import ModuleType


def forwarded_module(module_name: str) -> ModuleType:
    try:
        return import_module(f"ttsforge_server.{module_name}")
    except ModuleNotFoundError as error:
        if error.name != "ttsforge_server":
            raise
        raise ImportError(
            "TTSForge server modules are provided by the optional "
            "ttsforge-server addon."
        ) from error
