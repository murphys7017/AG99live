"""Bounded binary desktop screenshot wire contract."""

from typing import Any

from .constants import (
    TYPE_SYSTEM_DESKTOP_OBSERVATION_REQUEST as REQUEST_TYPE,
    TYPE_SYSTEM_DESKTOP_OBSERVATION_RESULT as RESULT_TYPE,
)
from .binary_frame import (
    BinaryFrameError,
    FLAG_FINAL_CHUNK,
    FRAME_TYPE_DESKTOP_IMAGE,
    build_binary_frame,
    parse_binary_frame,
)

SCHEMA = "ag99live.desktop_observation.v2"
MAX_IMAGE_BYTES = 750_000
IMAGE_CHUNK_BYTES = 32 * 1024
MAX_IMAGE_CHUNKS = (MAX_IMAGE_BYTES + IMAGE_CHUNK_BYTES - 1) // IMAGE_CHUNK_BYTES


def validate_frame_result(payload: dict[str, Any]) -> None:
    if payload.get("schema_version") != SCHEMA:
        raise ValueError("desktop_observation_schema_invalid")
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ValueError("desktop_observation_request_id_invalid")
    if type(payload.get("ok")) is not bool:
        raise ValueError("desktop_observation_ok_invalid")
    if payload["ok"]:
        raise ValueError("desktop_observation_success_must_use_binary_frame")
    if not isinstance(payload.get("error"), str) or not 1 <= len(payload["error"]) <= 128:
        raise ValueError("desktop_observation_error_invalid")


def parse_image_chunk(data: bytes) -> tuple[str, int, int | None, bool, bytes]:
    try:
        frame = parse_binary_frame(data)
    except BinaryFrameError as exc:
        raise ValueError(str(exc)) from exc
    if frame.frame_type != FRAME_TYPE_DESKTOP_IMAGE:
        raise ValueError("desktop_observation_frame_type_invalid")
    if frame.flags & ~FLAG_FINAL_CHUNK:
        raise ValueError("desktop_observation_frame_flags_invalid")
    metadata = frame.metadata
    if metadata.get("schema_version") != SCHEMA:
        raise ValueError("desktop_observation_schema_invalid")
    request_id = metadata.get("request_id")
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ValueError("desktop_observation_request_id_invalid")
    seq = metadata.get("seq")
    if type(seq) is not int or not 0 <= seq < MAX_IMAGE_CHUNKS:
        raise ValueError("desktop_observation_sequence_invalid")
    total_bytes = metadata.get("total_bytes")
    if seq == 0:
        if type(total_bytes) is not int or not 3 <= total_bytes <= MAX_IMAGE_BYTES:
            raise ValueError("desktop_observation_size_invalid")
    elif total_bytes is not None:
        raise ValueError("desktop_observation_size_invalid")
    if not frame.payload or len(frame.payload) > IMAGE_CHUNK_BYTES:
        raise ValueError("desktop_observation_chunk_size_invalid")
    return (
        request_id,
        seq,
        total_bytes,
        bool(frame.flags & FLAG_FINAL_CHUNK),
        frame.payload,
    )


def build_image_chunk(
    request_id: str,
    seq: int,
    total_bytes: int,
    payload: bytes,
    *,
    final: bool,
) -> bytes:
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ValueError("desktop_observation_request_id_invalid")
    if not 3 <= total_bytes <= MAX_IMAGE_BYTES or not 0 <= seq < MAX_IMAGE_CHUNKS:
        raise ValueError("desktop_observation_size_invalid")
    if not payload or len(payload) > IMAGE_CHUNK_BYTES:
        raise ValueError("desktop_observation_chunk_size_invalid")
    metadata: dict[str, Any] = {
        "schema_version": SCHEMA,
        "request_id": request_id,
        "seq": seq,
    }
    if seq == 0:
        metadata["total_bytes"] = total_bytes
    return build_binary_frame(
        FRAME_TYPE_DESKTOP_IMAGE,
        metadata,
        payload,
        flags=FLAG_FINAL_CHUNK if final else 0,
    )


__all__ = [
    "IMAGE_CHUNK_BYTES",
    "MAX_IMAGE_BYTES",
    "SCHEMA",
    "REQUEST_TYPE",
    "RESULT_TYPE",
    "build_image_chunk",
    "parse_image_chunk",
    "validate_frame_result",
]
