"""Compatibility proxy for ttsforge_server.worker."""

from __future__ import annotations

from typing import Any

from .._server_addon import forwarded_module

_module = forwarded_module("worker")


def __getattr__(name: str) -> Any:
    return getattr(_module, name)


def __dir__() -> list[str]:
    return dir(_module)


if __name__ == "__main__":
    raise SystemExit(_module.main())
