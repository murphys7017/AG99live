"""Desktop screenshot transport and Core state ingress."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

from ..protocol.desktop_observation import (
    MAX_IMAGE_BYTES,
    REQUEST_TYPE,
    SCHEMA,
    parse_image_chunk,
    validate_frame_result,
)
from ..protocol.parser import build_message_envelope
from .desktop_state import DesktopStateStore


class DesktopFrameBroker:
    """Own one connection's screenshot request/result exchange."""

    def __init__(self, send_json: Any, state_store: DesktopStateStore) -> None:
        self._send_json = send_json
        self.state_store = state_store
        self._pending: tuple[str, asyncio.Future[bytes], bool] | None = None
        self._pending_chunks: list[bytes] = []
        self._pending_total_bytes: int | None = None
        self._pending_next_seq = 0
        self.generation = 0
        self.supported = False

    def disconnect(self) -> None:
        self.generation += 1
        self.supported = False
        self.state_store.disconnect()
        if self._pending is not None:
            self._pending[1].cancel()
            self._pending = None
        self._reset_pending_image()

    async def capture(self, *, publish_to_state: bool = True) -> bytes:
        pending = self._pending
        if not self.supported or (pending is not None and publish_to_state):
            raise RuntimeError("desktop_capture_unavailable")
        owns_request = pending is None
        if pending is None:
            pending = (uuid4().hex, asyncio.get_running_loop().create_future(), publish_to_state)
            self._pending = pending
            self._reset_pending_image()
        request_id, future, _ = pending
        try:
            async with asyncio.timeout(12):
                if not owns_request:
                    return await asyncio.shield(future)
                sent = await self._send_json(
                    build_message_envelope(
                        REQUEST_TYPE,
                        source="adapter",
                        payload={"schema_version": SCHEMA, "request_id": request_id},
                    )
                )
                if not sent:
                    raise RuntimeError("desktop_capture_send_failed")
                return await future
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if future.cancelled() and task is not None and not task.cancelling():
                raise RuntimeError("desktop_capture_disconnected") from None
            raise
        finally:
            if owns_request:
                if self._pending is pending:
                    self._pending = None
                    self._reset_pending_image()
                if not future.done():
                    future.cancel()

    def resolve(self, payload: dict[str, Any]) -> None:
        validate_frame_result(payload)
        if self._pending is None or self._pending[0] != payload["request_id"]:
            return
        future = self._pending[1]
        if future.done():
            return
        self._reset_pending_image()
        future.set_exception(RuntimeError(payload["error"]))

    def resolve_binary(self, data: bytes) -> None:
        request_id, seq, total_bytes, final, payload = parse_image_chunk(data)
        pending = self._pending
        if pending is None or pending[0] != request_id:
            return
        future = pending[1]
        if future.done():
            return
        if seq != self._pending_next_seq:
            self._fail_pending("desktop_observation_sequence_invalid")
            return
        if seq == 0:
            self._pending_total_bytes = total_bytes
        elif total_bytes is not None:
            self._fail_pending("desktop_observation_size_invalid")
            return

        self._pending_chunks.append(payload)
        self._pending_next_seq += 1
        received_bytes = sum(map(len, self._pending_chunks))
        expected_bytes = self._pending_total_bytes
        if received_bytes > MAX_IMAGE_BYTES or (
            expected_bytes is not None and received_bytes > expected_bytes
        ):
            self._fail_pending("desktop_observation_size_invalid")
            return
        if not final:
            if expected_bytes is not None and received_bytes >= expected_bytes:
                self._fail_pending("desktop_observation_final_chunk_missing")
            return
        if expected_bytes is None or received_bytes != expected_bytes:
            self._fail_pending("desktop_observation_size_invalid")
            return

        image = b"".join(self._pending_chunks)
        self._reset_pending_image()
        if not image.startswith(b"\xff\xd8\xff"):
            future.set_exception(RuntimeError("desktop_observation_jpeg_invalid"))
            return
        if pending[2]:
            self.state_store.update_frame(image)
        future.set_result(image)

    def _fail_pending(self, reason: str) -> None:
        if self._pending is not None and not self._pending[1].done():
            self._pending[1].set_exception(ValueError(reason))
        self._reset_pending_image()

    def _reset_pending_image(self) -> None:
        self._pending_chunks = []
        self._pending_total_bytes = None
        self._pending_next_seq = 0


__all__ = ["DesktopFrameBroker", "SCHEMA"]
