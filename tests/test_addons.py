from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from ttsforge import addons
from ttsforge.cli import app


@dataclass
class _EntryPoint:
    name: str
    value: str
    register: Callable[[], object] | Exception
    dist: Any = None

    def load(self) -> Callable[[], object]:
        if isinstance(self.register, Exception):
            raise self.register
        return self.register


def _set_entry_points(
    monkeypatch: pytest.MonkeyPatch, entries: list[_EntryPoint]
) -> None:
    def discover(*, group: str) -> list[_EntryPoint]:
        assert group == addons.ENTRY_POINT_GROUP
        return entries

    monkeypatch.setattr(addons, "entry_points", discover)


def test_load_addon_returns_the_registered_cli_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    addon_app = typer.Typer()
    _set_entry_points(
        monkeypatch,
        [
            _EntryPoint(
                "library",
                "ttsforge_library.plugin:register",
                lambda: addons.AddonRegistration(addons.ADDON_API_VERSION, addon_app),
            )
        ],
    )

    registration = addons.load_addon("library")

    assert registration.app is addon_app
    assert registration.api_version == addons.ADDON_API_VERSION


def test_load_addon_reports_missing_addon(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_entry_points(monkeypatch, [])

    with pytest.raises(addons.AddonNotInstalledError, match="same environment"):
        addons.load_addon("library")


def test_load_addon_reports_duplicate_commands_deterministically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_entry_points(
        monkeypatch,
        [
            _EntryPoint("library", "z_addon:register", lambda: None),
            _EntryPoint("library", "a_addon:register", lambda: None),
        ],
    )

    with pytest.raises(addons.AddonConflictError) as error:
        addons.load_addon("library")

    assert str(error.value).index("a_addon:register") < str(error.value).index(
        "z_addon:register"
    )


def test_load_addon_reports_import_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_entry_points(
        monkeypatch,
        [_EntryPoint("library", "broken:register", RuntimeError("import failed"))],
    )

    with pytest.raises(addons.AddonLoadError, match="import failed"):
        addons.load_addon("library")


def test_load_addon_rejects_incompatible_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_entry_points(
        monkeypatch,
        [
            _EntryPoint(
                "library",
                "old_addon:register",
                lambda: addons.AddonRegistration(0, typer.Typer()),
            )
        ],
    )

    with pytest.raises(addons.AddonCompatibilityError, match="supports API 1"):
        addons.load_addon("library")


def test_library_command_invokes_selected_addon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    addon_app = typer.Typer(no_args_is_help=True)

    @addon_app.command("search")
    def search(query: str) -> None:
        typer.echo(f"found {query}")

    @addon_app.command("browse")
    def browse() -> None:
        typer.echo("books")

    monkeypatch.setattr(
        addons,
        "load_addon",
        lambda command: addons.AddonRegistration(addons.ADDON_API_VERSION, addon_app),
    )

    result = CliRunner().invoke(app, ["library", "search", "novel"])

    assert result.exit_code == 0, result.output
    assert "found novel" in result.output


def test_library_command_reports_unavailable_addon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(command: str) -> addons.AddonRegistration:
        raise addons.AddonNotInstalledError("addon is not installed")

    monkeypatch.setattr(addons, "load_addon", unavailable)

    result = CliRunner().invoke(app, ["library"])

    assert result.exit_code == 1
    assert "addon is not installed" in result.output


def test_core_help_does_not_load_optional_addon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_loaded(command: str) -> addons.AddonRegistration:
        pytest.fail("addon loading must be deferred until its command is selected")

    monkeypatch.setattr(addons, "load_addon", fail_if_loaded)

    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "library" in result.output
    conversion_help = CliRunner().invoke(app, ["convert", "--help"])
    assert conversion_help.exit_code == 0, conversion_help.output
