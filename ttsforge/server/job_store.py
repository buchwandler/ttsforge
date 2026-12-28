"""Compatibility proxy for ttsforge_server.job_store."""

from __future__ import annotations

from typing import Any

from .._server_addon import forwarded_module

_module = forwarded_module("job_store")


def __getattr__(name: str) -> Any:
    return getattr(_module, name)


def __dir__() -> list[str]:
    return dir(_module)
