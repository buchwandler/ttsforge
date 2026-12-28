from __future__ import annotations

from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from ttsforge import addons
from ttsforge.cli.app import app


def test_server_and_legacy_commands_forward_to_optional_addon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    addon_app = typer.Typer(no_args_is_help=False)
    calls: list[dict[str, object]] = []

    @addon_app.callback()
    def root() -> None:
        pass

    @addon_app.command()
    def start(
        host: str = "127.0.0.1",
        port: int = 8765,
        token: str = "",
        state_dir: Path | None = None,
        allow_origin: list[str] | None = None,
        log_level: str = "info",
        debug: bool = False,
    ) -> None:
        calls.append(
            {
                "host": host,
                "port": port,
                "token": token,
                "state_dir": state_dir,
                "allowed_origins": allow_origin,
                "log_level": log_level,
                "debug": debug,
            }
        )

    def load_addon(command: str) -> addons.AddonRegistration:
        assert command == "server"
        return addons.AddonRegistration(addons.ADDON_API_VERSION, addon_app)

    monkeypatch.setattr(addons, "load_addon", load_addon)
    runner = CliRunner()
    current = runner.invoke(
        app,
        [
            "server",
            "start",
            "--host",
            "127.0.0.2",
            "--port",
            "3210",
            "--token",
            "server-token",
        ],
    )
    legacy = runner.invoke(
        app,
        [
            "serve",
            "--host",
            "127.0.0.3",
            "--port",
            "4321",
            "--token",
            "legacy-token",
            "--state-dir",
            str(tmp_path),
            "--allow-origin",
            "https://studio.example",
            "--log-level",
            "warning",
            "--debug",
        ],
    )

    assert current.exit_code == 0, current.output
    assert legacy.exit_code == 0, legacy.output
    assert calls == [
        {
            "host": "127.0.0.2",
            "port": 3210,
            "token": "server-token",
            "state_dir": None,
            "allowed_origins": None,
            "log_level": "info",
            "debug": False,
        },
        {
            "host": "127.0.0.3",
            "port": 4321,
            "token": "legacy-token",
            "state_dir": tmp_path,
            "allowed_origins": ["https://studio.example"],
            "log_level": "warning",
            "debug": True,
        },
    ]
