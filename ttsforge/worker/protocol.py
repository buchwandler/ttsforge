"""Strict data model and session invariants for worker protocol v1."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias, cast

if TYPE_CHECKING:
    from .transport import JsonlWriter

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 1_048_576
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_METHOD = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_EVENT = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")

JsonObject: TypeAlias = dict[str, object]


class ProtocolError(ValueError):
    """A protocol error safe to return to a worker client."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class RequestFrame:
    version: int
    request_id: str
    method: str
    params: JsonObject

    def to_dict(self) -> JsonObject:
        return {
            "v": self.version,
            "type": "request",
            "id": self.request_id,
            "method": self.method,
            "params": self.params,
        }


@dataclass(frozen=True, slots=True)
class ResponseFrame:
    version: int
    request_id: str
    result: JsonObject | None = None
    error: JsonObject | None = None

    def to_dict(self) -> JsonObject:
        result: JsonObject = {
            "v": self.version,
            "type": "response",
            "id": self.request_id,
        }
        if self.error is not None:
            result["error"] = self.error
        else:
            result["result"] = self.result or {}
        return result


@dataclass(frozen=True, slots=True)
class EventFrame:
    version: int
    request_id: str
    job_id: str
    attempt_id: str
    sequence: int
    event: str
    data: JsonObject

    def to_dict(self) -> JsonObject:
        return {
            "v": self.version,
            "type": "event",
            "id": self.request_id,
            "job_id": self.job_id,
            "attempt_id": self.attempt_id,
            "seq": self.sequence,
            "event": self.event,
            "data": self.data,
        }


Frame: TypeAlias = RequestFrame | ResponseFrame | EventFrame


def parse_request(value: object) -> RequestFrame:
    data = _object(value, "request")
    _exact_fields(data, {"v", "type", "id", "method", "params"}, "request")
    version = _version(data["v"])
    if data["type"] != "request":
        raise ProtocolError("invalid_envelope", "type must be 'request'")
    request_id = _identifier(data["id"], "id")
    method = data["method"]
    if not isinstance(method, str) or _METHOD.fullmatch(method) is None:
        raise ProtocolError(
            "invalid_envelope", "method must be a lowercase method identifier"
        )
    params = _object(data["params"], "params")
    return RequestFrame(version, request_id, method, params)


def parse_response(value: object) -> ResponseFrame:
    data = _object(value, "response")
    common = {"v", "type", "id"}
    version = _version(data.get("v"))
    if data.get("type") != "response":
        raise ProtocolError("invalid_envelope", "type must be 'response'")
    request_id = _identifier(data.get("id"), "id")
    if "result" in data and "error" not in data:
        _exact_fields(data, common | {"result"}, "response")
        return ResponseFrame(
            version, request_id, result=_object(data["result"], "result")
        )
    if "error" in data and "result" not in data:
        _exact_fields(data, common | {"error"}, "response")
        return ResponseFrame(version, request_id, error=_error_object(data["error"]))
    raise ProtocolError(
        "invalid_envelope", "response must contain exactly one of result or error"
    )


def parse_event(value: object) -> EventFrame:
    data = _object(value, "event")
    _exact_fields(
        data,
        {"v", "type", "id", "job_id", "attempt_id", "seq", "event", "data"},
        "event",
    )
    version = _version(data["v"])
    if data["type"] != "event":
        raise ProtocolError("invalid_envelope", "type must be 'event'")
    request_id = _identifier(data["id"], "id")
    job_id = _identifier(data["job_id"], "job_id")
    attempt_id = _identifier(data["attempt_id"], "attempt_id")
    sequence = data["seq"]
    if type(sequence) is not int or sequence < 1:
        raise ProtocolError("invalid_envelope", "seq must be a positive integer")
    event_name = data["event"]
    if not isinstance(event_name, str) or _EVENT.fullmatch(event_name) is None:
        raise ProtocolError(
            "invalid_envelope", "event must be a valid event identifier"
        )
    return EventFrame(
        version,
        request_id,
        job_id,
        attempt_id,
        sequence,
        event_name,
        _object(data["data"], "data"),
    )


def parse_frame(value: object) -> Frame:
    data = _object(value, "frame")
    frame_type = data.get("type")
    if frame_type == "request":
        return parse_request(data)
    if frame_type == "response":
        return parse_response(data)
    if frame_type == "event":
        return parse_event(data)
    raise ProtocolError("invalid_envelope", "type must be request, response or event")


class ProtocolSession:
    """Track hello negotiation, unique request IDs and ordered attempt events."""

    def __init__(
        self,
        supported_versions: tuple[int, ...] = (PROTOCOL_VERSION,),
        *,
        max_requests: int = 10_000,
    ) -> None:
        if not supported_versions or any(
            type(version) is not int or version < 1 for version in supported_versions
        ):
            raise ValueError("supported_versions must contain positive integers")
        if len(set(supported_versions)) != len(supported_versions):
            raise ValueError("supported_versions must not contain duplicates")
        if max_requests < 1:
            raise ValueError("max_requests must be positive")
        self._supported_versions = supported_versions
        self._max_requests = max_requests
        self._negotiated_version: int | None = None
        self._seen_ids: set[str] = set()
        self._active_ids: set[str] = set()
        self._event_sequences: dict[tuple[str, str, str], int] = {}

    @property
    def negotiated_version(self) -> int | None:
        return self._negotiated_version

    @property
    def active_request_ids(self) -> frozenset[str]:
        return frozenset(self._active_ids)

    def has_seen_request_id(self, request_id: str) -> bool:
        return request_id in self._seen_ids

    def accept_request(self, value: object) -> RequestFrame:
        request = parse_request(value)
        if request.request_id in self._seen_ids:
            raise ProtocolError(
                "duplicate_request_id", "request IDs must be unique per session"
            )
        if len(self._seen_ids) >= self._max_requests:
            raise ProtocolError("session_limit", "session request limit was reached")
        if self._negotiated_version is None:
            if request.method != "hello":
                raise ProtocolError(
                    "hello_required", "hello must be negotiated before other requests"
                )
            version = self._negotiate(request.params)
            if request.version != version:
                raise ProtocolError(
                    "unsupported_protocol", "request version does not match negotiation"
                )
            self._negotiated_version = version
        elif request.version != self._negotiated_version:
            raise ProtocolError(
                "unsupported_protocol",
                "request version differs from negotiated version",
            )
        elif request.method == "hello":
            raise ProtocolError(
                "already_negotiated", "hello may only be sent once per session"
            )
        self._seen_ids.add(request.request_id)
        self._active_ids.add(request.request_id)
        return request

    def accept_event(self, value: object) -> EventFrame:
        event = parse_event(value)
        if event.version != self._negotiated_version:
            raise ProtocolError(
                "unsupported_protocol", "event version differs from negotiated version"
            )
        if event.request_id not in self._active_ids:
            raise ProtocolError(
                "unknown_request_id", "event does not match an active request"
            )
        key = (event.request_id, event.job_id, event.attempt_id)
        previous = self._event_sequences.get(key, 0)
        if event.sequence != previous + 1:
            raise ProtocolError(
                "event_sequence", "event sequence must increase by exactly one"
            )
        self._event_sequences[key] = event.sequence
        return event

    def complete_response(self, value: object) -> JsonObject:
        response = self._validated_response(value)
        self._active_ids.remove(response.request_id)
        return response.to_dict()

    def write_response(self, writer: JsonlWriter, value: object) -> None:
        response = self._validated_response(value)
        writer.write_frame(response.to_dict())
        self._active_ids.remove(response.request_id)

    def _validated_response(self, value: object) -> ResponseFrame:
        response = parse_response(value)
        if response.version != self._negotiated_version:
            raise ProtocolError(
                "unsupported_protocol",
                "response version differs from negotiated version",
            )
        if response.request_id not in self._active_ids:
            raise ProtocolError(
                "unknown_request_id", "response does not match an active request"
            )
        return response

    def write_event(self, writer: JsonlWriter, value: object) -> None:
        event = self.accept_event(value)
        writer.write_frame(event.to_dict())

    def _negotiate(self, params: JsonObject) -> int:
        _exact_fields(params, {"supported_versions"}, "hello params")
        offered = params["supported_versions"]
        if (
            not isinstance(offered, list)
            or not offered
            or len(offered) > 16
            or any(type(version) is not int or version < 1 for version in offered)
            or len(set(offered)) != len(offered)
        ):
            raise ProtocolError(
                "invalid_hello",
                "supported_versions must be a unique array of positive integers",
            )
        offered_versions = [cast(int, version) for version in offered]
        common = set(offered_versions).intersection(self._supported_versions)
        if not common:
            raise ProtocolError(
                "unsupported_protocol", "no supported protocol version was offered"
            )
        return max(common)


def _version(value: object) -> int:
    if type(value) is not int:
        raise ProtocolError("invalid_envelope", "v must be integer 1")
    if value != PROTOCOL_VERSION:
        raise ProtocolError(
            "unsupported_protocol", f"protocol version {value} is unsupported"
        )
    return value


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ProtocolError(
            "invalid_envelope",
            f"{field} must be a 1 to 128 character opaque ASCII identifier",
        )
    return value


def _error_object(value: object) -> JsonObject:
    error = _object(value, "error")
    required = {"code", "message", "category", "retryable"}
    allowed = required | {"stage", "package", "details", "remediation"}
    if not required.issubset(error) or not set(error).issubset(allowed):
        raise ProtocolError("invalid_envelope", "error has missing or unknown fields")
    for field in ("code", "message", "category"):
        if not isinstance(error[field], str) or not error[field]:
            raise ProtocolError(
                "invalid_envelope", f"error.{field} must be a non-empty string"
            )
    if type(error["retryable"]) is not bool:
        raise ProtocolError("invalid_envelope", "error.retryable must be boolean")
    for field in ("stage", "package", "remediation"):
        if field in error and not isinstance(error[field], str):
            raise ProtocolError("invalid_envelope", f"error.{field} must be a string")
    if "details" in error:
        _object(error["details"], "error.details")
    return error


def _object(value: object, field: str) -> JsonObject:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ProtocolError("invalid_envelope", f"{field} must be a JSON object")
    return value


def _exact_fields(value: JsonObject, expected: set[str], field: str) -> None:
    missing = expected.difference(value)
    unknown = set(value).difference(expected)
    if missing or unknown:
        details = []
        if missing:
            details.append("missing " + ", ".join(sorted(missing)))
        if unknown:
            details.append("unknown " + ", ".join(sorted(unknown)))
        raise ProtocolError("invalid_envelope", f"{field} fields: {'; '.join(details)}")
