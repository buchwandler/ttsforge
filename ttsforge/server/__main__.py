"""Compatibility entry point for ``python -m ttsforge.server``."""

from __future__ import annotations

import sys
from collections.abc import Sequence

from typer.main import get_command

from ..addons import AddonError, load_addon


def main(argv: Sequence[str] | None = None) -> None:
    try:
        registration = load_addon("server")
    except AddonError as error:
        print(f"Unable to start TTSForge Server: {error}", file=sys.stderr)
        raise SystemExit(1) from error

    forwarded_args = ["start", *(sys.argv[1:] if argv is None else argv)]
    get_command(registration.app).main(
        args=forwarded_args,
        prog_name="python -m ttsforge.server",
        standalone_mode=True,
    )


if __name__ == "__main__":
    main()
