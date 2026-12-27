from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass
from typing import Any, Mapping, NewType
from urllib.parse import urlsplit

from websockets import connect
from websockets.exceptions import ConnectionClosed, WebSocketException


ARDY_SERVICE_PROTOCOL = "ag99.ardy_motion_service.v1"
ARDY_CHUNK_SCHEMA = "ardy.motion_chunk.v1"
ARDY_CHUNK_TYPE = "motion_chunk"
ARDY_FRAME_COUNT = 40
ARDY_FPS = 20
MAX_PROMPT_LENGTH = 512
MAX_JSON_MESSAGE_BYTES = 8 * 1024 * 1024
ARDY_ANGLE_MAPPING_SCALE_DEFAULT = 1.0
ARDY_ANGLE_MAPPING_SCALE_MIN = 0.25
ARDY_ANGLE_MAPPING_SCALE_MAX = 3.0
ValidatedArdyChunk = NewType("ValidatedArdyChunk", dict[str, Any])
CORE27_JOINT_NAMES = (
    "Hips",
    "Spine",
    "Spine1",
    "Spine2",
    "Spine3",
    "Neck",
    "Head",
    "RightShoulder",
    "RightArm",
    "RightForeArm",
    "RightHand",
    "RightHandEnd",
    "RightHandThumb1",
    "LeftShoulder",
    "LeftArm",
    "LeftForeArm",
    "LeftHand",
    "LeftHandEnd",
    "LeftHandThumb1",
    "RightUpLeg",
    "RightLeg",
    "RightFoot",
    "RightToeBase",
    "LeftUpLeg",
    "LeftLeg",
    "LeftFoot",
    "LeftToeBase",
)


class ArdyMotionError(RuntimeError):
    pass


def normalize_ardy_angle_mapping_scale(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ArdyMotionError("ardy_settings_angle_mapping_scale_invalid")
    try:
        normalized = float(value)
    except OverflowError as exc:
        raise ArdyMotionError(
            "ardy_settings_angle_mapping_scale_invalid"
        ) from exc
    if (
        not math.isfinite(normalized)
        or not ARDY_ANGLE_MAPPING_SCALE_MIN
        <= normalized
        <= ARDY_ANGLE_MAPPING_SCALE_MAX
    ):
        raise ArdyMotionError("ardy_settings_angle_mapping_scale_invalid")
    return normalized


def normalize_ardy_prompt(prompt: Any) -> str:
    if not isinstance(prompt, str):
        raise ArdyMotionError("ardy_prompt_invalid")
    normalized = prompt.strip()
    if (
        not normalized
        or normalized in {"quit", "exit"}
        or len(normalized) > MAX_PROMPT_LENGTH
        or "\n" in normalized
        or "\r" in normalized
    ):
        raise ArdyMotionError("ardy_prompt_invalid")
    return normalized


def normalize_ardy_service_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ArdyMotionError("ardy_service_url_invalid")
    url = value.strip()
    if not url or len(url) > 2048 or any(c.isspace() for c in url):
        raise ArdyMotionError("ardy_service_url_invalid")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ArdyMotionError("ardy_service_url_invalid") from exc
    if (
        parts.scheme not in {"ws", "wss"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path not in {"", "/"}
        or parts.netloc.endswith(":")
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ArdyMotionError("ardy_service_url_invalid")
    return url


@dataclass(frozen=True)
class ArdyMotionSettings:
    enabled: bool
    service_url: str
    timeout_seconds: int
    angle_mapping_scale: float

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> ArdyMotionSettings:
        values = raw if isinstance(raw, Mapping) else {}
        enabled = values.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ArdyMotionError("ardy_settings_enabled_invalid")

        service_url_raw = values.get("service_url", "")
        if not isinstance(service_url_raw, str):
            raise ArdyMotionError("ardy_settings_service_url_invalid")
        service_url = service_url_raw.strip()
        if enabled and service_url:
            service_url = normalize_ardy_service_url(service_url)

        timeout = values.get("timeout_seconds", 120)
        if type(timeout) is not int or not 10 <= timeout <= 300:
            raise ArdyMotionError("ardy_settings_timeout_invalid")
        angle_mapping_scale = normalize_ardy_angle_mapping_scale(
            values.get(
                "angle_mapping_scale",
                ARDY_ANGLE_MAPPING_SCALE_DEFAULT,
            )
        )
        if enabled and not service_url:
            raise ArdyMotionError("ardy_service_url_required")
        return cls(
            enabled=enabled,
            service_url=service_url,
            timeout_seconds=timeout,
            angle_mapping_scale=angle_mapping_scale,
        )


def validate_ardy_motion_chunk(
    record: Any,
    *,
    expected_start_frame: int,
) -> ValidatedArdyChunk:
    if not isinstance(record, dict):
        raise ArdyMotionError("ardy_chunk_not_object")
    if record.get("type") != ARDY_CHUNK_TYPE:
        raise ArdyMotionError("ardy_chunk_type_invalid")
    if record.get("schema_version") != ARDY_CHUNK_SCHEMA:
        raise ArdyMotionError("ardy_chunk_schema_invalid")
    if (
        type(record.get("start_frame")) is not int
        or record["start_frame"] != expected_start_frame
    ):
        raise ArdyMotionError("ardy_chunk_start_frame_invalid")
    if (
        type(record.get("frame_count")) is not int
        or record["frame_count"] != ARDY_FRAME_COUNT
    ):
        raise ArdyMotionError("ardy_chunk_frame_count_invalid")
    if type(record.get("fps")) is not int or record["fps"] != ARDY_FPS:
        raise ArdyMotionError("ardy_chunk_fps_invalid")

    joint_names = record.get("joint_names")
    if (
        type(record.get("joint_count")) is not int
        or record["joint_count"] != len(CORE27_JOINT_NAMES)
        or not isinstance(joint_names, list)
        or len(joint_names) != len(CORE27_JOINT_NAMES)
        or any(not isinstance(name, str) for name in joint_names)
        or len(set(joint_names)) != len(joint_names)
        or set(joint_names) != set(CORE27_JOINT_NAMES)
    ):
        raise ArdyMotionError("ardy_chunk_joint_layout_invalid")

    expected_lengths = {
        "posed_joints": ARDY_FRAME_COUNT * len(CORE27_JOINT_NAMES) * 3,
        "local_rotations": ARDY_FRAME_COUNT * len(CORE27_JOINT_NAMES) * 9,
        "root_positions": ARDY_FRAME_COUNT * 3,
        "foot_contacts": ARDY_FRAME_COUNT * 4,
    }
    for field, expected_length in expected_lengths.items():
        values = record.get(field)
        if not isinstance(values, list) or len(values) != expected_length:
            raise ArdyMotionError(f"ardy_chunk_{field}_invalid")
        if any(not _is_finite_number(value) for value in values):
            raise ArdyMotionError(f"ardy_chunk_{field}_non_finite")
    if any(value not in (0, 1) for value in record["foot_contacts"]):
        raise ArdyMotionError("ardy_chunk_foot_contacts_invalid")
    return ValidatedArdyChunk(record)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


class ArdyMotionServiceClient:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._session: tuple[str, str] | None = None
        self._next_start_frame = 0

    async def generate_one(
        self,
        prompt: str,
        settings: ArdyMotionSettings,
        *,
        request_id: str,
        isolated: bool = False,
    ) -> ValidatedArdyChunk:
        normalized_prompt = normalize_ardy_prompt(prompt)
        if not settings.enabled:
            raise ArdyMotionError("ardy_motion_disabled")
        service_url = normalize_ardy_service_url(settings.service_url)

        async with self._lock:
            try:
                async with asyncio.timeout(settings.timeout_seconds):
                    async with connect(
                        service_url,
                        additional_headers={"X-Ardy-History": "isolated"} if isolated else None,
                        open_timeout=min(settings.timeout_seconds, 10),
                        close_timeout=2,
                        max_size=MAX_JSON_MESSAGE_BYTES,
                        ping_interval=20,
                        ping_timeout=20,
                    ) as websocket:
                        ready = _parse_service_message(await websocket.recv())
                        session_id, next_start_frame = _validate_ready(ready)
                        if isolated and (
                            ready.get("history") != "isolated" or next_start_frame != 0
                        ):
                            raise ArdyMotionError("ardy_service_isolation_unavailable")
                        # A resident CLI can already have served other clients.
                        # Only a backwards jump in the same session is invalid.
                        session = (service_url, session_id)
                        if session == self._session and next_start_frame < self._next_start_frame:
                            raise ArdyMotionError("ardy_service_frame_progress_invalid")
                        await websocket.send(
                            json.dumps(
                                {
                                    "type": "motion.generate",
                                    "protocol_version": ARDY_SERVICE_PROTOCOL,
                                    "request_id": request_id,
                                    "prompt": normalized_prompt,
                                },
                                separators=(",", ":"),
                            )
                        )

                        response = _parse_service_message(await websocket.recv())
                        if response.get("type") == "service.error":
                            raise ArdyMotionError(_service_reason(response))
                        if response.get("type") == "motion.failed":
                            _validate_request_id(response, request_id)
                            raise ArdyMotionError(_service_reason(response))
                        if response.get("type") != "motion.chunk":
                            raise ArdyMotionError("ardy_service_chunk_expected")
                        _validate_request_id(response, request_id)
                        if response.get("service_session_id") != session_id:
                            raise ArdyMotionError("ardy_service_session_mismatch")
                        chunk = validate_ardy_motion_chunk(
                            response.get("chunk"),
                            expected_start_frame=next_start_frame,
                        )

                        completed = _parse_service_message(await websocket.recv())
                        if completed.get("type") == "service.error":
                            raise ArdyMotionError(_service_reason(completed))
                        if completed.get("type") != "motion.completed":
                            raise ArdyMotionError("ardy_service_completion_expected")
                        _validate_request_id(completed, request_id)
                        if (
                            completed.get("service_session_id") != session_id
                            or type(completed.get("start_frame")) is not int
                            or completed["start_frame"] != next_start_frame
                            or type(completed.get("frame_count")) is not int
                            or completed["frame_count"] != ARDY_FRAME_COUNT
                        ):
                            raise ArdyMotionError("ardy_service_completion_invalid")

                self._session = session
                self._next_start_frame = next_start_frame + ARDY_FRAME_COUNT
                return chunk
            except TimeoutError as exc:
                raise ArdyMotionError("ardy_motion_timeout") from exc
            except ConnectionClosed as exc:
                raise ArdyMotionError("ardy_service_disconnected") from exc
            except WebSocketException as exc:
                raise ArdyMotionError("ardy_service_connection_failed") from exc
            except OSError as exc:
                raise ArdyMotionError("ardy_service_connection_failed") from exc


def _parse_service_message(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, str):
        raise ArdyMotionError("ardy_service_text_message_required")
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ArdyMotionError("ardy_service_json_invalid") from exc
    if not isinstance(value, dict):
        raise ArdyMotionError("ardy_service_message_invalid")
    if value.get("protocol_version") != ARDY_SERVICE_PROTOCOL:
        raise ArdyMotionError("ardy_service_protocol_mismatch")
    return value


def _validate_ready(message: Mapping[str, Any]) -> tuple[str, int]:
    if message.get("type") != "service.ready":
        if message.get("type") == "service.error":
            raise ArdyMotionError(_service_reason(message))
        raise ArdyMotionError("ardy_service_ready_expected")
    if message.get("motion_schema") != ARDY_CHUNK_SCHEMA:
        raise ArdyMotionError("ardy_service_motion_schema_mismatch")
    session_id = message.get("service_session_id")
    start_frame = message.get("next_start_frame")
    if (
        not isinstance(session_id, str)
        or not session_id
        or len(session_id) > 128
        or type(start_frame) is not int
        or start_frame < 0
        or start_frame % ARDY_FRAME_COUNT != 0
    ):
        raise ArdyMotionError("ardy_service_ready_invalid")
    return session_id, start_frame


def _validate_request_id(message: Mapping[str, Any], expected: str) -> None:
    if message.get("request_id") != expected:
        raise ArdyMotionError("ardy_service_request_id_mismatch")


def _service_reason(message: Mapping[str, Any]) -> str:
    reason = message.get("reason")
    if not isinstance(reason, str) or not reason:
        return "ardy_service_rejected"
    return reason[:160]
