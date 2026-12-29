from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NewType
from urllib.parse import urlsplit

from websockets import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

ARDY_SERVICE_PROTOCOL = "ag99.ardy_motion_service.v2"
ARDY_CHUNK_SCHEMA = "ardy.motion_chunk.v1"
ARDY_CHUNK_TYPE = "motion_chunk"
ARDY_FRAME_COUNT = 40
ARDY_FPS = 20
MAX_PROMPT_LENGTH = 512
MAX_JSON_MESSAGE_BYTES = 8 * 1024 * 1024
ARDY_REQUEST_QUEUE_MAXSIZE = 16
ARDY_ANGLE_MAPPING_SCALE_DEFAULT = 1.0
ARDY_ANGLE_MAPPING_SCALE_MIN = 0.25
ARDY_ANGLE_MAPPING_SCALE_MAX = 3.0
# ``normalize_ardy_chunk`` exposes relative Core27 rotations in degrees.
# This is the shared source-space full-scale reference used before converting
# those degrees into semantic/Profile space. It is deliberately separate from
# the final ModelEngine action-strength multiplier.
ARDY_ANGLE_REFERENCE_DEGREES = 100.0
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


def _websocket_is_closed(websocket: Any) -> bool:
    closed = getattr(websocket, "closed", None)
    if closed is not None:
        return bool(closed)
    return getattr(websocket, "close_code", None) is not None


@dataclass(slots=True)
class _QueuedArdyRequest:
    prompt: str
    settings: ArdyMotionSettings
    request_id: str
    isolated: bool
    deadline: float
    future: asyncio.Future[ValidatedArdyChunk]
    disconnected: asyncio.Event


class ArdyMotionServiceClient:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[_QueuedArdyRequest] | None = None
        self._worker: asyncio.Task[None] | None = None
        self._websocket: Any | None = None
        self._service_url: str | None = None
        self._session: tuple[str, str] | None = None
        self._next_start_frame = 0
        self._active_request: _QueuedArdyRequest | None = None
        self._sequence_lock = asyncio.Lock()
        self._closed = False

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
        normalize_ardy_service_url(settings.service_url)
        async with self._sequence_lock:
            return await self._generate_one_locked(
                normalized_prompt,
                settings,
                request_id=request_id,
                isolated=isolated,
            )

    async def generate_sequence(
        self,
        requests: Sequence[tuple[str, str]],
        settings: ArdyMotionSettings,
    ) -> tuple[ValidatedArdyChunk | Exception, ...]:
        """Generate one ordered ARDY session without interleaving other turns.

        The first accepted body request starts an isolated CLI session. Later
        requests in this sequence use the same continuous ARDY session so the
        service can preserve the motion history between Persona segments.
        """
        if not settings.enabled:
            raise ArdyMotionError("ardy_motion_disabled")
        normalize_ardy_service_url(settings.service_url)
        normalized_requests = tuple(
            (normalize_ardy_prompt(prompt), str(request_id))
            for prompt, request_id in requests
        )
        if not normalized_requests:
            return ()

        results: list[ValidatedArdyChunk | Exception] = []
        async with self._sequence_lock:
            isolated = True
            for prompt, request_id in normalized_requests:
                try:
                    results.append(
                        await self._generate_one_locked(
                            prompt,
                            settings,
                            request_id=request_id,
                            isolated=isolated,
                        )
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - Preserve per-segment failure.
                    results.append(exc)
                    # The failed request closes the connection. The next body
                    # request must explicitly start a fresh CLI session.
                    isolated = True
                else:
                    isolated = False
        return tuple(results)

    async def _generate_one_locked(
        self,
        normalized_prompt: str,
        settings: ArdyMotionSettings,
        *,
        request_id: str,
        isolated: bool,
    ) -> ValidatedArdyChunk:
        if self._closed:
            raise ArdyMotionError("ardy_service_client_closed")
        loop = asyncio.get_running_loop()
        queue = self._ensure_worker()
        future: asyncio.Future[ValidatedArdyChunk] = loop.create_future()
        request = _QueuedArdyRequest(
            prompt=normalized_prompt,
            settings=settings,
            request_id=request_id,
            isolated=isolated,
            deadline=loop.time() + settings.timeout_seconds,
            future=future,
            disconnected=asyncio.Event(),
        )
        try:
            async with asyncio.timeout(settings.timeout_seconds):
                await queue.put(request)
                return await future
        except TimeoutError as exc:
            future.cancel()
            request.disconnected.set()
            if self._active_request is request:
                await self._close_connection()
            raise ArdyMotionError("ardy_motion_timeout") from exc
        except asyncio.CancelledError:
            future.cancel()
            request.disconnected.set()
            if self._active_request is request:
                await self._close_connection()
            raise

    def _ensure_worker(self) -> asyncio.Queue[_QueuedArdyRequest]:
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=ARDY_REQUEST_QUEUE_MAXSIZE)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(
                self._run_queue(),
                name="ag99live-ardy-service-queue",
            )
        return self._queue

    async def _run_queue(self) -> None:
        queue = self._queue
        if queue is None:
            return
        while True:
            request = await queue.get()
            self._active_request = request
            try:
                if request.future.cancelled():
                    continue
                try:
                    chunk = await self._execute_request(request)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - Settle one queue item.
                    if not request.future.done():
                        request.future.set_exception(exc)
                else:
                    if not request.future.done():
                        request.future.set_result(chunk)
            finally:
                if self._active_request is request:
                    self._active_request = None
                queue.task_done()

    async def _execute_request(
        self,
        request: _QueuedArdyRequest,
    ) -> ValidatedArdyChunk:
        remaining = request.deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ArdyMotionError("ardy_motion_timeout")
        try:
            async with asyncio.timeout(remaining):
                service_url = normalize_ardy_service_url(request.settings.service_url)
                websocket = await self._ensure_connection(request.settings)
                await websocket.send(
                    json.dumps(
                        {
                            "type": "motion.generate",
                            "protocol_version": ARDY_SERVICE_PROTOCOL,
                            "request_id": request.request_id,
                            "prompt": request.prompt,
                            "history": "isolated" if request.isolated else "continuous",
                        },
                        separators=(",", ":"),
                    )
                )

                ready = _parse_service_message(await websocket.recv())
                if ready.get("type") == "service.error":
                    raise ArdyMotionError(_service_reason(ready))
                if ready.get("type") == "motion.failed":
                    _validate_request_id(ready, request.request_id)
                    raise ArdyMotionError(_service_reason(ready))
                if ready.get("type") != "motion.ready":
                    raise ArdyMotionError("ardy_service_motion_ready_expected")
                _validate_request_id(ready, request.request_id)
                session_id, next_start_frame = _validate_motion_ready(
                    ready,
                    expected_history="isolated" if request.isolated else "continuous",
                )
                session = (service_url, session_id)
                if (
                    not request.isolated
                    and session == self._session
                    and next_start_frame < self._next_start_frame
                ):
                    raise ArdyMotionError("ardy_service_frame_progress_invalid")

                response = _parse_service_message(await websocket.recv())
                if response.get("type") == "service.error":
                    raise ArdyMotionError(_service_reason(response))
                if response.get("type") == "motion.failed":
                    _validate_request_id(response, request.request_id)
                    raise ArdyMotionError(_service_reason(response))
                if response.get("type") != "motion.chunk":
                    raise ArdyMotionError("ardy_service_chunk_expected")
                _validate_request_id(response, request.request_id)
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
                _validate_request_id(completed, request.request_id)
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
            await self._close_connection()
            raise ArdyMotionError("ardy_motion_timeout") from exc
        except ArdyMotionError:
            # A rejected or malformed response must not remain in the stream
            # and get mistaken for the next request's response.
            await self._close_connection()
            raise
        except ConnectionClosed as exc:
            await self._close_connection()
            raise ArdyMotionError("ardy_service_disconnected") from exc
        except WebSocketException as exc:
            await self._close_connection()
            raise ArdyMotionError("ardy_service_connection_failed") from exc
        except OSError as exc:
            await self._close_connection()
            raise ArdyMotionError("ardy_service_connection_failed") from exc
        except asyncio.CancelledError:
            await self._close_connection()
            raise

    async def _ensure_connection(self, settings: ArdyMotionSettings) -> Any:
        service_url = normalize_ardy_service_url(settings.service_url)
        current = self._websocket
        if (
            current is not None
            and self._service_url == service_url
            and not _websocket_is_closed(current)
        ):
            return current
        await self._close_connection()
        websocket: Any | None = None
        try:
            websocket = await connect(
                service_url,
                open_timeout=min(settings.timeout_seconds, 10),
                close_timeout=2,
                max_size=MAX_JSON_MESSAGE_BYTES,
                ping_interval=20,
                ping_timeout=20,
            )
            ready = _parse_service_message(await websocket.recv())
            _validate_service_ready(ready)
        except asyncio.CancelledError:
            if websocket is not None:
                try:
                    await websocket.close()
                except Exception:
                    pass
            raise
        except TimeoutError:
            if websocket is not None:
                await websocket.close()
            raise
        except ConnectionClosed as exc:
            if websocket is not None:
                await websocket.close()
            raise ArdyMotionError("ardy_service_disconnected") from exc
        except WebSocketException as exc:
            if websocket is not None:
                await websocket.close()
            raise ArdyMotionError("ardy_service_connection_failed") from exc
        except OSError as exc:
            if websocket is not None:
                await websocket.close()
            raise ArdyMotionError("ardy_service_connection_failed") from exc
        except Exception:
            if websocket is not None:
                try:
                    await websocket.close()
                except Exception:
                    pass
            raise
        self._websocket = websocket
        self._service_url = service_url
        return websocket

    async def _close_connection(self) -> None:
        websocket = self._websocket
        self._websocket = None
        self._service_url = None
        if websocket is not None:
            try:
                await websocket.close()
            except Exception:
                pass

    async def close(self) -> None:
        self._closed = True
        worker = self._worker
        self._worker = None
        active_request = self._active_request
        if active_request is not None:
            active_request.disconnected.set()
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        if active_request is not None and not active_request.future.done():
            active_request.future.set_exception(
                ArdyMotionError("ardy_service_client_closed")
            )
        self._active_request = None
        if self._queue is not None:
            while True:
                try:
                    request = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                try:
                    if not request.future.done():
                        request.future.set_exception(
                            ArdyMotionError("ardy_service_client_closed")
                        )
                finally:
                    self._queue.task_done()
        await self._close_connection()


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


def _validate_service_ready(message: Mapping[str, Any]) -> None:
    if message.get("type") != "service.ready":
        if message.get("type") == "service.error":
            raise ArdyMotionError(_service_reason(message))
        raise ArdyMotionError("ardy_service_ready_expected")
    if message.get("motion_schema") != ARDY_CHUNK_SCHEMA:
        raise ArdyMotionError("ardy_service_motion_schema_mismatch")
    queue_capacity = message.get("queue_capacity")
    if type(queue_capacity) is not int or queue_capacity < 1:
        raise ArdyMotionError("ardy_service_ready_invalid")


def _validate_motion_ready(
    message: Mapping[str, Any],
    *,
    expected_history: str,
) -> tuple[str, int]:
    if message.get("history") != expected_history:
        raise ArdyMotionError("ardy_service_history_mismatch")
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
        raise ArdyMotionError("ardy_service_motion_ready_invalid")
    return session_id, start_frame


def _validate_request_id(message: Mapping[str, Any], expected: str) -> None:
    if message.get("request_id") != expected:
        raise ArdyMotionError("ardy_service_request_id_mismatch")


def _service_reason(message: Mapping[str, Any]) -> str:
    reason = message.get("reason")
    if not isinstance(reason, str) or not reason:
        return "ardy_service_rejected"
    return reason[:160]
