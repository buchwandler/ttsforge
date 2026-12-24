"""Bounded JSONL transport and protocol stdout isolation."""

from __future__ import annotations

import json
import math
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO

from .protocol import MAX_FRAME_BYTES, ProtocolError, parse_frame


class JsonlReader:
    def __init__(
        self, stream: BinaryIO, *, max_frame_bytes: int = MAX_FRAME_BYTES
    ) -> None:
        if not 1 <= max_frame_bytes <= MAX_FRAME_BYTES:
            raise ValueError(f"max_frame_bytes must be between 1 and {MAX_FRAME_BYTES}")
        self._stream = stream
        self._max_frame_bytes = max_frame_bytes

    def read_frame(self) -> dict[str, object] | None:
        line = self._stream.readline(self._max_frame_bytes + 2)
        if not line:
            return None
        if not line.endswith(b"\n"):
            if len(line) > self._max_frame_bytes:
                raise ProtocolError(
                    "frame_too_large", "JSONL frame exceeds the configured byte limit"
                )
            raise ProtocolError(
                "incomplete_frame", "JSONL frame must end with a newline"
            )
        payload = line[:-1]
        if payload.endswith(b"\r"):
            payload = payload[:-1]
        if len(payload) > self._max_frame_bytes:
            raise ProtocolError(
                "frame_too_large", "JSONL frame exceeds the configured byte limit"
            )
        try:
            text = payload.decode("utf-8", errors="strict")
            value = json.loads(
                text,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
                parse_float=_finite_float,
            )
        except ProtocolError:
            raise
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            RecursionError,
            ValueError,
        ) as error:
            raise ProtocolError(
                "invalid_json", "JSONL frame is not valid strict UTF-8 JSON"
            ) from error
        frame = parse_frame(value)
        return frame.to_dict()


class JsonlWriter:
    def __init__(
        self, stream: BinaryIO, *, max_frame_bytes: int = MAX_FRAME_BYTES
    ) -> None:
        if not 1 <= max_frame_bytes <= MAX_FRAME_BYTES:
            raise ValueError(f"max_frame_bytes must be between 1 and {MAX_FRAME_BYTES}")
        self._stream = stream
        self._max_frame_bytes = max_frame_bytes

    def write_frame(self, value: object) -> None:
        frame = parse_frame(value)
        try:
            payload = json.dumps(
                frame.to_dict(),
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as error:
            raise ProtocolError(
                "invalid_json", "protocol frame cannot be encoded as JSON"
            ) from error
        if len(payload) > self._max_frame_bytes:
            raise ProtocolError(
                "frame_too_large", "JSONL frame exceeds the configured byte limit"
            )
        remaining = memoryview(payload + b"\n")
        while remaining:
            written = self._stream.write(remaining.tobytes())
            if written is None or written <= 0:
                raise OSError("protocol stream accepted no bytes")
            remaining = remaining[written:]
        self._stream.flush()


@contextmanager
def reserve_protocol_stdout() -> Iterator[BinaryIO]:
    """Keep fd 1 for protocol bytes and redirect Python stdout writes to stderr."""
    stdout_fd = sys.stdout.fileno()
    protocol_fd = os.dup(stdout_fd)
    sys.stdout.flush()
    try:
        os.dup2(sys.stderr.fileno(), stdout_fd)
    except OSError:
        os.close(protocol_fd)
        raise
    protocol_stream = os.fdopen(protocol_fd, "wb", buffering=0)
    with protocol_stream:
        yield protocol_stream


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError(
                "duplicate_json_field", "JSON object contains a duplicate field"
            )
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ProtocolError("invalid_json", f"JSON constant {value} is not permitted")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ProtocolError("invalid_json", "JSON numbers must be finite")
    return number
