"""Resilient console-script launcher, aligned with Taskledger's entry boundary."""

from __future__ import annotations

import sys
import traceback
from collections.abc import Callable
from importlib import import_module
from typing import cast


def _safe_import_summary(error: Exception) -> str:
    if isinstance(error, ModuleNotFoundError):
        name = error.name
        if name and all(part.isidentifier() for part in name.split(".")):
            return f"Required Python module {name!r} could not be found."
        return "A required Python module could not be found."
    if isinstance(error, ImportError):
        return "A required Python module could not be imported."
    if isinstance(error, (AttributeError, TypeError)):
        return "The installed TTSForge CLI entry point is not compatible."
    return "The TTSForge CLI failed while loading a required module."


def main() -> None:
    try:
        cli_module = import_module("ttsforge.cli")
        cli_main = cli_module.cli_main
        if not callable(cli_main):
            raise TypeError("ttsforge.cli.cli_main is not callable.")
    except Exception as exc:
        interpreter = f'"{sys.executable}"'
        sys.stderr.write("ttsforge failed to import its CLI.\n")
        sys.stderr.write(f"Exception type: {type(exc).__name__}\n")
        sys.stderr.write(f"Summary: {_safe_import_summary(exc)}\n")
        sys.stderr.write(
            "Repair TTSForge in the same Python environment as this console script.\n"
        )
        sys.stderr.write("From the TTSForge source checkout:\n")
        sys.stderr.write(f"  {interpreter} -m pip install -e .\n")
        sys.stderr.write("For a published install:\n")
        sys.stderr.write(f"  {interpreter} -m pip install --force-reinstall ttsforge\n")
        sys.stderr.write(
            "The doctor command cannot run until the CLI import is repaired.\n"
        )
        sys.stderr.write(
            "Troubleshooting: "
            "https://github.com/buchwandler/ttsforge/blob/main/docs/troubleshooting.md\n"
        )
        if "--debug" in sys.argv:
            traceback.print_exc()
        raise SystemExit(1) from exc
    cast(Callable[[], None], cli_main)()
