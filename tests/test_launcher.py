from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from ttsforge import launcher


def test_launcher_invokes_lazily_imported_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        launcher,
        "import_module",
        lambda name: SimpleNamespace(cli_main=lambda: calls.append(name)),
    )

    launcher.main()

    assert calls == ["ttsforge.cli"]


def test_launcher_import_failure_is_safe_and_suggests_same_environment_repair(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail_import(name: str) -> object:
        assert name == "ttsforge.cli"
        raise ImportError("token=private /home/reader/secret")

    monkeypatch.setattr(launcher, "import_module", fail_import)
    monkeypatch.setattr(launcher.sys, "argv", ["ttsforge"])

    with pytest.raises(SystemExit) as error:
        launcher.main()

    output = capsys.readouterr().err
    assert error.value.code == 1
    assert "Exception type: ImportError" in output
    assert "A required Python module could not be imported." in output
    assert "token=private" not in output
    assert "/home/reader/secret" not in output
    assert f'"{sys.executable}" -m pip install -e .' in output
    assert f'"{sys.executable}" -m pip install --force-reinstall ttsforge' in output
    assert "same Python environment" in output
    assert "The doctor command cannot run" in output
    assert "docs/troubleshooting.md" in output
    assert "py_compile" not in output
    assert "Traceback" not in output


def test_launcher_reports_safe_missing_module_name(monkeypatch, capsys) -> None:
    def fail_import(name: str) -> object:
        del name
        raise ModuleNotFoundError("private path /home/reader/secret", name="readio.api")

    monkeypatch.setattr(launcher, "import_module", fail_import)
    monkeypatch.setattr(launcher.sys, "argv", ["ttsforge"])

    with pytest.raises(SystemExit):
        launcher.main()

    output = capsys.readouterr().err
    assert "Required Python module 'readio.api' could not be found." in output
    assert "/home/reader/secret" not in output


def test_launcher_prints_traceback_only_when_debug_is_explicit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail_import(name: str) -> object:
        del name
        raise ImportError("debug-only detail")

    monkeypatch.setattr(launcher, "import_module", fail_import)
    monkeypatch.setattr(launcher.sys, "argv", ["ttsforge", "--debug"])

    with pytest.raises(SystemExit):
        launcher.main()

    output = capsys.readouterr().err
    assert "Traceback (most recent call last)" in output
    assert "debug-only detail" in output


@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(17)])
def test_launcher_does_not_catch_base_exceptions(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
) -> None:
    def fail_import(name: str) -> object:
        del name
        raise error

    monkeypatch.setattr(launcher, "import_module", fail_import)

    with pytest.raises(type(error)) as raised:
        launcher.main()

    assert raised.value is error
    assert capsys.readouterr().err == ""
