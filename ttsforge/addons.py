"""Versioned optional addon registration for the TTSForge CLI."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import entry_points

import typer

ADDON_API_VERSION = 1
ENTRY_POINT_GROUP = "ttsforge.addons"


class AddonError(Exception):
    """Base error for optional addon discovery and loading."""


class AddonNotInstalledError(AddonError):
    """Raised when no addon is installed for a requested command."""


class AddonConflictError(AddonError):
    """Raised when multiple installed addons claim the same command."""


class AddonLoadError(AddonError):
    """Raised when an addon cannot be imported or registered."""


class AddonCompatibilityError(AddonError):
    """Raised when an addon targets a different host protocol version."""


@dataclass(frozen=True, slots=True)
class AddonRegistration:
    """An addon CLI application registered against a host API version."""

    api_version: int
    app: typer.Typer


def _entry_point_sort_key(entry_point: object) -> tuple[str, str]:
    distribution = getattr(entry_point, "dist", None)
    distribution_name = getattr(distribution, "name", "")
    return str(getattr(entry_point, "value", "")), str(distribution_name)


def load_addon(command: str) -> AddonRegistration:
    """Load exactly one installed addon for an explicitly selected command."""
    matches = sorted(
        (
            entry_point
            for entry_point in entry_points(group=ENTRY_POINT_GROUP)
            if entry_point.name == command
        ),
        key=_entry_point_sort_key,
    )
    if not matches:
        raise AddonNotInstalledError(
            f"No addon is installed for 'ttsforge {command}'. "
            "Install the addon in the same environment as TTSForge."
        )
    if len(matches) > 1:
        candidates = ", ".join(entry_point.value for entry_point in matches)
        raise AddonConflictError(
            f"Multiple addons register 'ttsforge {command}': {candidates}. "
            "Remove the duplicate registration."
        )

    entry_point = matches[0]
    try:
        register = entry_point.load()
        if not callable(register):
            raise TypeError("the entry point is not callable")
        registration = register()
    except Exception as exc:
        raise AddonLoadError(
            f"Could not load addon {entry_point.value!r}: {type(exc).__name__}: {exc}"
        ) from exc

    if not isinstance(registration, AddonRegistration):
        raise AddonLoadError(
            f"Addon {entry_point.value!r} did not return AddonRegistration."
        )
    if not isinstance(registration.app, typer.Typer):
        raise AddonLoadError(
            f"Addon {entry_point.value!r} returned an invalid CLI application."
        )
    if (
        type(registration.api_version) is not int
        or registration.api_version != ADDON_API_VERSION
    ):
        raise AddonCompatibilityError(
            f"Addon {entry_point.value!r} uses addon API "
            f"{registration.api_version}; TTSForge supports API {ADDON_API_VERSION}."
        )
    return registration


__all__ = [
    "ADDON_API_VERSION",
    "ENTRY_POINT_GROUP",
    "AddonCompatibilityError",
    "AddonConflictError",
    "AddonError",
    "AddonLoadError",
    "AddonNotInstalledError",
    "AddonRegistration",
    "load_addon",
]
