from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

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



def _make_forwarding_app() -> typer.Typer:
    addon_app = typer.Typer(no_args_is_help=False)
    sync_app = typer.Typer(no_args_is_help=False)

    @addon_app.callback(invoke_without_command=True)
    def menu(ctx: typer.Context) -> None:
        if ctx.invoked_subcommand is None:
            typer.echo("Library menu: Sync / Back / Exit")
            selection = typer.prompt("Choice", default="Exit")
            typer.echo(f"selected={selection}")

    @sync_app.callback(invoke_without_command=True)
    def sync(
        provider: str = typer.Option("all", "--provider"),
        force: bool = typer.Option(False, "--force"),
        json_mode: bool = typer.Option(False, "--json"),
        fail: bool = typer.Option(False, "--fail"),
        query: str | None = typer.Argument(None),
    ) -> None:
        typer.echo(
            json.dumps(
                {
                    "provider": provider,
                    "force": force,
                    "json": json_mode,
                    "query": query,
                },
                sort_keys=True,
            )
        )
        typer.echo("sync output on stderr", err=True)
        if fail:
            typer.echo("sync failed", err=True)
            raise typer.Exit(7)

    addon_app.add_typer(sync_app, name="sync")
    return addon_app


def _invoke_direct_and_delegated(
    monkeypatch: pytest.MonkeyPatch,
    addon_app: typer.Typer,
    arguments: list[str],
    *,
    input_data: str | None = None,
) -> tuple[Any, Any]:
    registration = addons.AddonRegistration(addons.ADDON_API_VERSION, addon_app)
    monkeypatch.setattr(addons, "load_addon", lambda command: registration)
    runner = CliRunner()
    direct = runner.invoke(
        addon_app,
        arguments,
        input=input_data,
        prog_name="ttsforge library",
    )
    delegated = runner.invoke(app, ["library", *arguments], input=input_data)
    return direct, delegated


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


@pytest.mark.parametrize(
    "registration",
    [
        object(),
        addons.AddonRegistration(addons.ADDON_API_VERSION, cast(typer.Typer, object())),
    ],
    ids=["wrong-registration-type", "wrong-app-type"],
)
def test_load_addon_rejects_malformed_registration(
    monkeypatch: pytest.MonkeyPatch, registration: object
) -> None:
    _set_entry_points(
        monkeypatch,
        [_EntryPoint("library", "broken:register", lambda: registration)],
    )

    with pytest.raises(addons.AddonLoadError):
        addons.load_addon("library")


def test_load_addon_rejects_boolean_api_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_entry_points(
        monkeypatch,
        [
            _EntryPoint(
                "library",
                "malformed:register",
                lambda: addons.AddonRegistration(True, typer.Typer()),
            )
        ],
    )

    with pytest.raises(addons.AddonCompatibilityError, match="supports API 1"):
        addons.load_addon("library")


@pytest.mark.parametrize("broken", [False, True], ids=["missing", "broken"])
def test_unrelated_host_version_works_without_a_usable_addon(
    monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    entries = (
        [_EntryPoint("library", "broken:register", RuntimeError("import failed"))]
        if broken
        else []
    )
    _set_entry_points(monkeypatch, entries)

    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0, result.output
    assert "ttsforge version" in result.output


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


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(["--help"], id="library-help"),
        pytest.param(["sync", "--help"], id="sync-help"),
        pytest.param(
            ["sync", "--provider", "gutenberg", "--force", "--json"],
            id="provider-force-json",
        ),
        pytest.param(
            ["sync", "--provider", "example", "A search phrase"],
            id="quoted-positional",
        ),
        pytest.param(["sync", "--fail"], id="failure-exit-status"),
    ],
)
def test_library_delegation_matches_standalone_app(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    addon_app = _make_forwarding_app()

    direct, delegated = _invoke_direct_and_delegated(monkeypatch, addon_app, arguments)

    assert delegated.exit_code == direct.exit_code
    assert delegated.stdout == direct.stdout
    assert delegated.stderr == direct.stderr
    if "--fail" in arguments:
        assert delegated.exit_code == 7


def test_library_menu_delegation_forwards_input_and_allows_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    direct, delegated = _invoke_direct_and_delegated(
        monkeypatch, _make_forwarding_app(), [], input_data="Exit\n"
    )

    assert delegated.exit_code == direct.exit_code == 0
    assert delegated.stdout == direct.stdout
    assert delegated.stderr == direct.stderr
    assert "Sync / Back / Exit" in delegated.stdout
    assert "selected=Exit" in delegated.stdout


@pytest.mark.parametrize(
    "input_data",
    [pytest.param("\x03", id="cancel"), pytest.param(None, id="eof")],
)
def test_library_menu_cancel_and_eof_match_standalone_app(
    monkeypatch: pytest.MonkeyPatch, input_data: str | None
) -> None:
    direct, delegated = _invoke_direct_and_delegated(
        monkeypatch, _make_forwarding_app(), [], input_data=input_data
    )

    assert delegated.exit_code == direct.exit_code
    assert delegated.stdout == direct.stdout
    assert delegated.stderr == direct.stderr
