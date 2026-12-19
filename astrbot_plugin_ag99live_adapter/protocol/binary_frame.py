"""Shared binary WebSocket frame envelope for audio and image payloads."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

MAGIC = b"AG99"
VERSION = 1
HEADER_SIZE = 12
MAX_METADATA_BYTES = 64 * 1024

FRAME_TYPE_INPUT_AUDIO = 1
FRAME_TYPE_OUTPUT_AUDIO = 2
FRAME_TYPE_DESKTOP_IMAGE = 3

FLAG_FINAL_CHUNK = 1


class BinaryFrameError(ValueError):
    pass


@dataclass(frozen=True)
class BinaryFrame:
    frame_type: int
    flags: int
    metadata: dict[str, Any]
    payload: bytes


def build_binary_frame(
    frame_type: int,
    metadata: dict[str, Any],
    payload: bytes,
    *,
    flags: int = 0,
) -> bytes:
    if type(frame_type) is not int or not 1 <= frame_type <= 255:
        raise BinaryFrameError("binary_frame_type_invalid")
    if type(flags) is not int or not 0 <= flags <= 0xFFFF:
        raise BinaryFrameError("binary_frame_flags_invalid")
    if not isinstance(metadata, dict):
        raise BinaryFrameError("binary_frame_metadata_invalid")
    if not isinstance(payload, bytes):
        raise BinaryFrameError("binary_frame_payload_invalid")

    try:
        encoded_metadata = json.dumps(
            metadata, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise BinaryFrameError("binary_frame_metadata_invalid") from exc
    if len(encoded_metadata) > MAX_METADATA_BYTES:
        raise BinaryFrameError("binary_frame_metadata_too_large")
    return (
        MAGIC
        + bytes((VERSION, frame_type))
        + flags.to_bytes(2, "little")
        + len(encoded_metadata).to_bytes(4, "little")
        + encoded_metadata
        + payload
    )


def parse_binary_frame(data: bytes) -> BinaryFrame:
    if not isinstance(data, bytes) or len(data) < HEADER_SIZE:
        raise BinaryFrameError("binary_frame_too_short")
    if data[:4] != MAGIC:
        raise BinaryFrameError("Binary frame has invalid magic.")
    if data[4] != VERSION:
        raise BinaryFrameError(f"binary_frame_version_unsupported:{data[4]}")

    flags = int.from_bytes(data[6:8], "little")
    metadata_length = int.from_bytes(data[8:12], "little")
    if metadata_length <= 0 or metadata_length > MAX_METADATA_BYTES:
        raise BinaryFrameError("binary_frame_metadata_size_invalid")
    metadata_end = HEADER_SIZE + metadata_length
    if metadata_end > len(data):
        raise BinaryFrameError("binary_frame_metadata_truncated")
    try:
        metadata = json.loads(data[HEADER_SIZE:metadata_end].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BinaryFrameError("binary_frame_metadata_invalid") from exc
    if not isinstance(metadata, dict):
        raise BinaryFrameError("binary_frame_metadata_invalid")

    return BinaryFrame(
        frame_type=data[5],
        flags=flags,
        metadata=metadata,
        payload=data[metadata_end:],
    )


__all__ = [
    "BinaryFrame",
    "BinaryFrameError",
    "FLAG_FINAL_CHUNK",
    "FRAME_TYPE_DESKTOP_IMAGE",
    "FRAME_TYPE_INPUT_AUDIO",
    "FRAME_TYPE_OUTPUT_AUDIO",
    "HEADER_SIZE",
    "MAGIC",
    "MAX_METADATA_BYTES",
    "VERSION",
    "build_binary_frame",
    "parse_binary_frame",
]
