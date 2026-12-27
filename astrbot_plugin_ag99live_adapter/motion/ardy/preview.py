"""One independently cancellable Web Motion Lab preview, including desktop ACK."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from astrbot.api import logger

from ...protocol.constants import TYPE_SYSTEM_BODY_MOTION_PREVIEW
from ...protocol.parser import build_message_envelope
from .retargeter import retarget_ardy_chunk
from .service_client import ArdyMotionError, ArdyMotionServiceClient, ArdyMotionSettings


@dataclass(frozen=True)
class ArdyPreviewTarget:
    model_id: str
    profile_id: str
    revision: int
    source_hash: str

    @classmethod
    def from_mapping(cls, value: Any) -> ArdyPreviewTarget:
        if not isinstance(value, Mapping):
            raise ArdyMotionError("ardy_preview_target_invalid")
        fields = ("model_id", "profile_id", "source_hash")
        if not all(isinstance(value.get(key), str) and value[key].strip() for key in fields):
            raise ArdyMotionError("ardy_preview_target_invalid")
        revision = value.get("revision")
        if type(revision) is not int or revision < 1:
            raise ArdyMotionError("ardy_preview_target_invalid")
        return cls(value["model_id"], value["profile_id"], revision, value["source_hash"])


class ArdyPreview:
    def __init__(self, target: ArdyPreviewTarget, settings: ArdyMotionSettings, turn_index: int) -> None:
        self.request_id = uuid4().hex
        self.target = target
        self.settings = settings
        self.turn_index = turn_index
        self._ack: asyncio.Future[str] | None = None
        self._work: asyncio.Task[str] | None = None
        self._cancel_reason = ""

    def cancel(self, reason: str) -> None:
        if self._work is not None and not self._work.done() and not self._cancel_reason:
            self._cancel_reason = reason
            self._work.cancel()

    def acknowledge(self, request_id: str, reason: str) -> None:
        if request_id == self.request_id and self._ack is not None and not self._ack.done():
            self._ack.set_result(reason)

    async def run(
        self,
        client: ArdyMotionServiceClient,
        prompt: str,
        resolve_current_profile: Callable[[], dict[str, Any]],
        send: Callable[[dict[str, Any]], Awaitable[bool]],
    ) -> str:
        started = time.monotonic()

        async def generate_and_deliver() -> str:
            chunk = await client.generate_one(
                prompt, self.settings, request_id=self.request_id
            )
            profile = resolve_current_profile()
            track = retarget_ardy_chunk(
                chunk,
                profile,
                angle_mapping_scale=self.settings.angle_mapping_scale,
            )
            logger.info(
                "ARDY preview generated request_id=%s model=%s revision=%s "
                "start_frame=%d channels=%d elapsed_ms=%.1f",
                self.request_id, self.target.model_id, self.target.revision,
                chunk["start_frame"], len(track["channels"]), (time.monotonic() - started) * 1000,
            )
            self._ack = asyncio.get_running_loop().create_future()
            async with asyncio.timeout(3):
                if not await send(build_message_envelope(
                    TYPE_SYSTEM_BODY_MOTION_PREVIEW,
                    source="adapter",
                    turn_id=None,
                    message_id=self.request_id,
                    payload={
                        "expires_at_epoch_ms": int(time.time() * 1000) + 3000,
                        "track": track,
                    },
                )):
                    return "desktop_client_send_failed"
                return await self._ack

        # The desktop or settings can invalidate work without cancelling the
        # dashboard's HTTP handler. External cancellation still propagates.
        self._work = asyncio.create_task(generate_and_deliver(), name=f"ardy-{self.request_id}")
        try:
            return await self._work
        except asyncio.CancelledError:
            parent = asyncio.current_task()
            if not self._cancel_reason or (parent is not None and parent.cancelling()):
                raise
            return self._cancel_reason
        except TimeoutError:
            return "motion_preview_timeout"
        finally:
            self._work = None
