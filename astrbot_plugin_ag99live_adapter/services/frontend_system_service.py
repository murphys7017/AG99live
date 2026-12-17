from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from astrbot.api import logger

from ..protocol.builder import (
    build_control_error,
    build_system_heartbeat_ack,
    build_system_motion_tuning_samples_state,
    build_system_motion_lab_raw_event_recorded,
)
from ..protocol.constants import (
    TYPE_SYSTEM_HEARTBEAT,
    TYPE_SYSTEM_MOTION_LAB_RAW_EVENT,
    TYPE_SYSTEM_MOTION_TUNING_SAMPLE_DELETE,
    TYPE_SYSTEM_MOTION_TUNING_SAMPLE_SAVE,
)
from ..motion.observation import record_motion_observation

SUPPORTED_SYSTEM_MESSAGE_TYPES = {
    TYPE_SYSTEM_HEARTBEAT,
    TYPE_SYSTEM_MOTION_LAB_RAW_EVENT,
    TYPE_SYSTEM_MOTION_TUNING_SAMPLE_SAVE,
    TYPE_SYSTEM_MOTION_TUNING_SAMPLE_DELETE,
}


class FrontendSystemCommandHandler:
    def __init__(
        self,
        *,
        runtime_state,
    ) -> None:
        self._runtime_state = runtime_state
        self._motion_lab_ack_tasks: set[asyncio.Task[bool]] = set()

    def _schedule_motion_lab_persisted_ack(
        self,
        *,
        event_id: str,
        turn_id: str | None,
        send_json: Callable[[dict], Awaitable[bool]],
    ) -> None:
        task = asyncio.create_task(
            send_json(
                build_system_motion_lab_raw_event_recorded(
                    event_id=event_id,
                    turn_id=turn_id,
                )
            )
        )
        self._motion_lab_ack_tasks.add(task)

        def handle_done(done_task: asyncio.Task[bool]) -> None:
            self._motion_lab_ack_tasks.discard(done_task)
            if done_task.cancelled():
                return
            error = done_task.exception()
            if error is not None:
                logger.error("MotionLab persisted acknowledgement failed: %s", error)
                return
            if not done_task.result():
                logger.error(
                    "MotionLab persisted acknowledgement send was rejected: event_id=%s",
                    event_id,
                )

        task.add_done_callback(handle_done)

    @staticmethod
    def can_handle(msg_type: str | None) -> bool:
        return msg_type in SUPPORTED_SYSTEM_MESSAGE_TYPES

    async def handle(
        self,
        message,
        *,
        send_json: Callable[[dict], Awaitable[bool]],
    ) -> None:
        msg_type = message.type
        payload = message.payload

        if msg_type == TYPE_SYSTEM_HEARTBEAT:
            await send_json(build_system_heartbeat_ack())
        elif msg_type == TYPE_SYSTEM_MOTION_LAB_RAW_EVENT:
            event_id = str(payload.get("event_id") or "").strip()
            accepted = record_motion_observation(
                getattr(self._runtime_state, "motion_lab_recorder", None),
                event_id=event_id,
                event_type=payload.get("event_type"),
                turn_id=message.turn_id,
                frontend_turn_id=message.turn_id,
                message_id=str(payload.get("message_id") or "").strip()
                or message.message_id,
                source_route=payload.get("source_route") or "frontend",
                phase=payload.get("phase") or "",
                model_name=payload.get("model_name") or "",
                profile_id=payload.get("profile_id") or "",
                profile_revision=payload.get("profile_revision"),
                assistant_text=payload.get("assistant_text") or "",
                payload_kind=payload.get("payload_kind") or "",
                raw={
                    "frontend_payload": payload,
                    "envelope": message.raw,
                },
                on_persisted=lambda: self._schedule_motion_lab_persisted_ack(
                    event_id=event_id,
                    turn_id=message.turn_id,
                    send_json=send_json,
                ),
            )
            if not accepted:
                await send_json(
                    build_control_error(
                        turn_id=message.turn_id,
                        message=f"motion_lab_event_enqueue_failed:{event_id}",
                    )
                )
        elif msg_type == TYPE_SYSTEM_MOTION_TUNING_SAMPLE_SAVE:
            sample = payload.get("sample")
            try:
                self._runtime_state.save_motion_tuning_sample(sample)
            except ValueError as exc:
                await send_json(
                    build_control_error(
                        turn_id=message.turn_id,
                        message=str(exc),
                    )
                )
                return
            await send_json(
                build_system_motion_tuning_samples_state(
                    turn_id=message.turn_id,
                    samples=self._runtime_state.list_motion_tuning_samples(),
                    root_error=self._runtime_state.get_motion_tuning_store_root_error(),
                    load_error=self._runtime_state.get_motion_tuning_samples_load_error(),
                    diagnostics=self._runtime_state.list_motion_tuning_fewshot_diagnostics(),
                    effective_examples=self._runtime_state.list_effective_motion_tuning_examples(),
                )
            )
        elif msg_type == TYPE_SYSTEM_MOTION_TUNING_SAMPLE_DELETE:
            sample_id = payload.get("sample_id")
            try:
                self._runtime_state.delete_motion_tuning_sample(sample_id)
            except ValueError as exc:
                await send_json(
                    build_control_error(
                        turn_id=message.turn_id,
                        message=str(exc),
                    )
                )
                return
            await send_json(
                build_system_motion_tuning_samples_state(
                    turn_id=message.turn_id,
                    samples=self._runtime_state.list_motion_tuning_samples(),
                    root_error=self._runtime_state.get_motion_tuning_store_root_error(),
                    load_error=self._runtime_state.get_motion_tuning_samples_load_error(),
                    diagnostics=self._runtime_state.list_motion_tuning_fewshot_diagnostics(),
                    effective_examples=self._runtime_state.list_effective_motion_tuning_examples(),
                )
            )
