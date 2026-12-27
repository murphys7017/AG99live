"""Aggregate and publish one connection's logical output segments."""

from __future__ import annotations

import asyncio
import time
import wave
from collections.abc import Mapping
from typing import Any, Awaitable, Callable
from uuid import uuid4

from astrbot.api import logger

from ..motion.motion_intent import normalize_motion_intent_payload
from ..motion.material_recipe import select_material_recipe
from ..motion.material_composer import MaterialMotionComposer
from ..motion.output_sanitizer import (
    sanitize_assistant_output_segment_text,
    sanitize_assistant_output_text,
)
from ..motion.payload_dispatch import (
    resolve_engine_motion_message_type,
    resolve_motion_payload_schema_version,
)
from ..motion.compiler import MotionPlanService
from ..motion.compiler.ardy_face import compile_ardy_face
from ..motion.resource_catalog import ModelInfoRuntimeContext
from ..protocol.ambient_action import build_ambient_action
from ..protocol.builder import (
    build_control_error,
    build_control_synth_finished,
    build_output_segment,
)
from ..protocol.constants import (
    SOURCE_ADAPTER,
    TYPE_CONTROL_SYNTH_FINISHED,
    TYPE_ENGINE_MOTION_INTENT,
    TYPE_SYSTEM_SPEECH_ONLY_MOTION_RESULT,
)
from ..protocol.parser import build_message_envelope
from ..protocol.audio_features import build_output_audio_features
from ..protocol.schema_versions import (
    MOTION_INTENT_V4_SCHEMA_VERSION,
    SPEECH_ONLY_MOTION_SCHEMA_VERSION,
)
from ..providers.contracts import (
    AvatarOutputPort,
    ControlEvent,
    OutputSegmentEnvelope,
    ProtocolError,
)
from .interaction_orchestrator import InteractionOrchestrator
from .audio_credit import AudioCredit
from .deferred_motion import DeferredMotionDelivery
from .incremental_output import IncrementalOutputSession, SendPayload
from .message_utils import (
    extract_outbound_message_parts,
    iter_platform_motion_client_objects,
    resolve_platform_segment_message_id,
)
from .motion_observation_recorder import MotionObservationRecorder
from .output_segment import (
    PendingOutputSegment,
)
from .persona_lifecycle import PersonaSegmentIdentity, PersonaTurnIdentity
from .performance_curve_coordinator import PerformanceCurveCoordinator
from ..services.audio_analysis import AudioAnalysisRuntime, AudioStreamIdentity


class OutputSegmentCoordinator:
    """Own logical output segments without owning Turn lifecycle."""

    def __init__(
        self,
        *,
        runtime_state: ModelInfoRuntimeContext,
        motion_plan_service: MotionPlanService,
        material_composer: MaterialMotionComposer,
        media_service: Any,
        chat_buffer: Any,
        speaker_name: str,
        send_json: Callable[[dict[str, Any]], Awaitable[bool]],
        output_port: AvatarOutputPort | None = None,
        interaction_orchestrator: InteractionOrchestrator | None = None,
        performance_curves: PerformanceCurveCoordinator,
        observations: MotionObservationRecorder,
        is_turn_terminal: Callable[[str], bool],
        finish_turn: Callable[..., Awaitable[None]],
        mark_turn_timing: Callable[[str, str], None],
    ) -> None:
        self.runtime_state = runtime_state
        self.motion_plan_service = motion_plan_service
        self.material_composer = material_composer
        self._material_tasks: dict[asyncio.Task[None], tuple[str, str]] = {}
        self.media_service = media_service
        self.chat_buffer = chat_buffer
        self.speaker_name = speaker_name
        self._send_json = send_json
        self._output_port = output_port
        self._interaction_orchestrator = interaction_orchestrator
        self.performance_curves = performance_curves
        self.observations = observations
        self._is_turn_terminal = is_turn_terminal
        self._finish_turn = finish_turn
        self._mark_turn_timing = mark_turn_timing
        self._pending_segments: dict[str, PendingOutputSegment] = {}
        self._cached_audio_duration_ms: dict[tuple[str, str], int | None] = {}
        self._cached_audio_duration_waiters: dict[
            tuple[str, str], asyncio.Event
        ] = {}
        self._segment_sequences: dict[str, dict[int, str]] = {}
        self._next_sequence_by_turn: dict[str, int] = {}
        self._flushed_segment_keys: set[str] = set()
        self._turn_locks: dict[str, asyncio.Lock] = {}
        self._segment_flush_locks: dict[str, asyncio.Lock] = {}
        self._closing_turn_ids: set[str] = set()
        self._closed_turn_ids: set[str] = set()
        self._emitted_turn_ids: set[str] = set()
        self._output_failures: dict[str, str] = {}
        self._turn_level_motion_consumed: set[str] = set()
        self._incremental_outputs: dict[str, dict[str, IncrementalOutputSession]] = {}
        self._turn_audio_credit: dict[str, AudioCredit] = {}
        self.audio_analysis = AudioAnalysisRuntime(send_json)
        self.deferred_motion = DeferredMotionDelivery(
            send_json=send_json, is_turn_terminal=is_turn_terminal,
        )

    def reset(self) -> None:
        for task in self._material_tasks:
            task.cancel()
        self.audio_analysis.reset()
        self.deferred_motion.clear()
        for writers in self._incremental_outputs.values():
            for writer in writers.values():
                writer.invalidate()
        for credit in self._turn_audio_credit.values():
            credit.close()
        self._turn_audio_credit.clear()
        self._incremental_outputs.clear()
        self._pending_segments.clear()
        self._cached_audio_duration_ms.clear()
        for event in self._cached_audio_duration_waiters.values():
            event.set()
        self._cached_audio_duration_waiters.clear()
        self._segment_sequences.clear()
        self._next_sequence_by_turn.clear()
        self._flushed_segment_keys.clear()
        self._turn_locks.clear()
        self._segment_flush_locks.clear()
        self._closing_turn_ids.clear()
        self._closed_turn_ids.clear()
        self._emitted_turn_ids.clear()
        self._output_failures.clear()
        self._turn_level_motion_consumed.clear()

    def set_interaction_orchestrator(
        self,
        orchestrator: InteractionOrchestrator | None,
    ) -> None:
        self._interaction_orchestrator = orchestrator

    def tracked_turn_ids(self) -> set[str]:
        return (
            set(self._incremental_outputs)
            | set(self._closing_turn_ids)
            | set(self._closed_turn_ids)
            | set(self._emitted_turn_ids)
            | {segment.turn_id for segment in self._pending_segments.values()}
        )

    def has_pending_persona_segment(self, *, turn_id: str, message_id: str) -> bool:
        segment = self._pending_segments.get(self._segment_key(turn_id, message_id))
        return bool(segment is not None and segment.persona_segment_index is not None)

    def clear_turn(self, turn_id: str) -> None:
        for task, (owner, _message_id) in self._material_tasks.items():
            if owner == turn_id:
                task.cancel()
        self.audio_analysis.cancel_turn(turn_id)
        self.deferred_motion.clear(turn_id)
        for writer in self._incremental_outputs.pop(turn_id, {}).values():
            writer.invalidate()
        credit = self._turn_audio_credit.pop(turn_id, None)
        if credit is not None:
            credit.close()
        self._output_failures.pop(turn_id, None)
        prefix = f"{turn_id}|"
        for key in tuple(self._pending_segments):
            if key.startswith(prefix):
                self._pending_segments.pop(key, None)
        for key in tuple(self._cached_audio_duration_ms):
            if key[0] == turn_id:
                self._cached_audio_duration_ms.pop(key, None)
        for key in tuple(self._cached_audio_duration_waiters):
            if key[0] == turn_id:
                event = self._cached_audio_duration_waiters.pop(key)
                event.set()
        flushed_keys_for_turn = tuple(
            key for key in self._flushed_segment_keys if key.startswith(prefix)
        )
        self._flushed_segment_keys.difference_update(flushed_keys_for_turn)
        self._segment_sequences.pop(turn_id, None)
        self._next_sequence_by_turn.pop(turn_id, None)
        self._turn_locks.pop(turn_id, None)
        self._closing_turn_ids.discard(turn_id)
        self._closed_turn_ids.discard(turn_id)
        self._emitted_turn_ids.discard(turn_id)
        self._turn_level_motion_consumed.discard(turn_id)

    def release_audio_credit(self, *, turn_id: str, payload: dict[str, Any]) -> None:
        writers = self._incremental_outputs.get(turn_id, {})
        persona_result_id = str(payload.get("persona_result_id") or "").strip()
        writer = writers.get(persona_result_id) if persona_result_id else None
        if writer is None and not persona_result_id and len(writers) == 1:
            # Older desktop clients scoped credit only by Turn. Keep that
            # protocol compatible while still rejecting ambiguous late credit.
            writer = next(iter(writers.values()))
        if writer is None:
            return  # Late credit for an already retired Turn grants nothing.
        writer.release_audio_credit(
            core_turn_id=payload["core_turn_id"], persona_result_id=payload["persona_result_id"],
            released_bytes=payload["released_bytes"], released_frames=payload["released_frames"],
        )

    async def handle_speech_only_motion_request(self, message: Any) -> None:
        payload = message.payload
        identity = {
            "schema_version": SPEECH_ONLY_MOTION_SCHEMA_VERSION,
            "request_id": payload["request_id"],
            "core_turn_id": payload["core_turn_id"],
            "persona_result_id": payload["persona_result_id"],
            "segment_index": payload["segment_index"],
            "stream_id": payload["stream_id"],
            "model_id": payload["model_id"],
            "profile_id": payload["profile_id"],
            "profile_revision": payload["profile_revision"],
        }
        response: dict[str, Any] = {**identity, "state": "failed"}
        reason = "speech_only_motion_writer_unavailable"
        turn_id = message.turn_id
        message_id = message.message_id
        writers = self._incremental_outputs.get(turn_id or "", {})
        writer = writers.get(payload["persona_result_id"])
        if writer is not None:
            context, reason = await writer.claim_speech_only_motion_context(
                segment_index=payload["segment_index"],
                message_id=message_id,
                core_turn_id=payload["core_turn_id"],
                persona_result_id=payload["persona_result_id"],
                stream_id=payload["stream_id"],
            )
            if context is not None:
                result = self.motion_plan_service.compile_speech_only(
                    assistant_text=context["assistant_text"],
                    target_duration_ms=context["target_duration_ms"],
                    sampling_identity={
                        "turn_id": turn_id,
                        "message_id": message_id,
                    },
                    expected_model_id=payload["model_id"],
                    expected_profile_id=payload["profile_id"],
                    expected_profile_revision=payload["profile_revision"],
                )
                if result.ok and result.plan is not None:
                    response = {**identity, "state": "present", "plan": result.plan}
                else:
                    reason = result.reason or "speech_only_motion_compile_failed"
        if response["state"] == "failed":
            response["reason"] = reason[:256] or "speech_only_motion_failed"
        sent = await self._send_json(
            build_message_envelope(
                TYPE_SYSTEM_SPEECH_ONLY_MOTION_RESULT,
                source=SOURCE_ADAPTER,
                turn_id=turn_id,
                message_id=message_id,
                payload=response,
            )
        )
        if not sent:
            logger.warning(
                "WIRING speech_only_motion_result_send_failed turn_id=%s "
                "message_id=%s request_id=%s",
                turn_id,
                message_id,
                payload["request_id"],
            )

    async def open_incremental_output(
        self, *, turn_id: str, core_turn_id: str, persona_result_id: str,
        send_payload: SendPayload, require_turn_active: Callable[[], None],
    ) -> IncrementalOutputSession:
        async with self._get_turn_lock(turn_id):
            require_turn_active()
            self._require_output_queue_open(turn_id, incremental=True)
            writers = self._incremental_outputs.setdefault(turn_id, {})
            if persona_result_id in writers:
                raise RuntimeError("incremental_output_duplicate_result")
            for prior in writers.values():
                if prior.core_turn_id != core_turn_id:
                    raise RuntimeError("incremental_output_core_turn_mismatch")
                prior.require_complete()
            segment_offset = sum(prior.segment_count for prior in writers.values())
            if segment_offset >= 256 or len(writers) >= 256:
                raise RuntimeError("incremental_output_segment_capacity_invalid")
            if self._first_pending_segment(turn_id) is not None or turn_id in self._emitted_turn_ids:
                raise RuntimeError("incremental_output_mixed_delivery")

            def require_current() -> None:
                require_turn_active()
                if self._incremental_outputs.get(turn_id, {}).get(persona_result_id) is not writer:
                    raise RuntimeError("incremental_output_owner_stale")

            def require_open() -> None:
                require_current()
                self._require_output_queue_open(turn_id, incremental=True)

            def mark_motion_started(index: int, message_id: str) -> None:
                result_state = self.runtime_state.persona_sessions.get_result(
                    PersonaTurnIdentity(core_turn_id),
                    persona_result_id,
                )
                if result_state is None:
                    raise RuntimeError("persona_incremental_result_state_missing")
                result_state.segment(
                    PersonaSegmentIdentity(
                        turn=result_state.turn,
                        persona_result_id=persona_result_id,
                        segment_index=index,
                        segment_message_id=message_id,
                    )
                )

            def compile_motion_payload(
                index: int,
                message_id: str,
                assistant_text: str,
                speech_active: bool,
                target_duration_ms: int | None,
                payload: dict[str, Any],
            ) -> tuple[dict[str, Any] | None, str]:
                if payload.get("motion_resource_id"):
                    return payload, ""
                expression_intensity = payload.get("expression_intensity")
                result = self.motion_plan_service.compile_motion_intent(
                    payload,
                    source="provider",
                    motion_source="incremental_output",
                    assistant_text=assistant_text,
                    target_duration_ms=target_duration_ms,
                    speech_active=speech_active,
                    expression_intensity=(
                        expression_intensity
                        if isinstance(expression_intensity, Mapping)
                        else None
                    ),
                    sampling_identity={
                        "turn_id": turn_id,
                        "message_id": message_id,
                    },
                )
                if not result.ok or result.plan is None:
                    return None, result.reason or "motion_compile_failed"
                return dict(result.plan), ""

            async def submit_audio_chunk(
                index: int,
                message_id: str,
                stream_id: str,
                sample_offset: int,
                pcm: bytes,
            ) -> bool:
                identity = AudioStreamIdentity(
                    turn_id=turn_id,
                    message_id=message_id,
                    sequence=index,
                    stream_id=stream_id,
                )
                await self.audio_analysis.wait_for_pcm_capacity(
                    identity,
                    pcm_bytes=len(pcm),
                )
                return self.audio_analysis.submit_pcm16le(
                    identity,
                    sample_offset=sample_offset,
                    pcm16le=pcm,
                )

            writer = IncrementalOutputSession(
                turn_id=turn_id, core_turn_id=core_turn_id,
                persona_result_id=persona_result_id, lock=self._get_turn_lock(turn_id),
                send_payload=send_payload, require_open=require_open,
                require_current=require_current,
                turn_audio_credit=self._turn_audio_credit.setdefault(turn_id, AudioCredit()),
                segment_offset=segment_offset,
                on_text_complete=lambda text: self.chat_buffer.add("assistant", text),
                on_audio_sent=lambda: self._mark_turn_timing(
                    turn_id,
                    "audio_payload_sent_at",
                ),
                on_audio_stream_started=lambda index, message_id, stream_id: (
                    self._start_audio_analysis_stream(
                        turn_id=turn_id,
                        message_id=message_id,
                        sequence=index,
                        stream_id=stream_id,
                    )
                ),
                on_audio_chunk=submit_audio_chunk,
                on_audio_stream_ended=lambda index, message_id, stream_id, status, reason: (
                    self._end_audio_analysis_stream(
                        turn_id=turn_id,
                        message_id=message_id,
                        sequence=index,
                        stream_id=stream_id,
                        status=status,
                        reason=reason,
                    )
                ),
                on_motion_started=mark_motion_started,
                compile_motion_payload=compile_motion_payload,
            )
            writers[persona_result_id] = writer
            return writer

    def _start_audio_analysis_stream(
        self,
        *,
        turn_id: str,
        message_id: str,
        sequence: int,
        stream_id: str,
    ) -> None:
        identity = AudioStreamIdentity(turn_id, message_id, sequence, stream_id)
        try:
            self.audio_analysis.start_pcm_stream(identity, sample_rate=32_000)
        except Exception as exc:  # noqa: BLE001 - Analysis never blocks PCM output.
            logger.warning(
                "WIRING audio_analysis_stream_unavailable turn_id=%s "
                "message_id=%s sequence=%s reason=%s",
                turn_id,
                message_id,
                sequence,
                type(exc).__name__,
            )
            asyncio.create_task(
                self._send_audio_analysis_unavailable(
                    identity,
                    f"audio_analysis_stream_unavailable:{type(exc).__name__}",
                )
            )

    def _end_audio_analysis_stream(
        self,
        *,
        turn_id: str,
        message_id: str,
        sequence: int,
        stream_id: str,
        status: str,
        reason: str,
    ) -> None:
        identity = AudioStreamIdentity(turn_id, message_id, sequence, stream_id)
        if status == "completed":
            self.audio_analysis.finish_pcm_stream(identity)
        else:
            self.audio_analysis.cancel_stream(
                identity,
                reason or f"audio_analysis_stream_{status}",
            )

    async def _send_audio_analysis_unavailable(
        self,
        identity: AudioStreamIdentity,
        reason: str,
    ) -> None:
        try:
            await self._send_json(
                build_output_audio_features(
                    turn_id=identity.turn_id,
                    message_id=identity.message_id,
                    sequence=identity.sequence,
                    stream_id=identity.stream_id,
                    feature_seq=0,
                    frames=[],
                    final=True,
                    status="unavailable",
                    reason=reason[:128],
                )
            )
        except Exception:  # noqa: BLE001 - Audio output remains independent.
            logger.debug(
                "WIRING audio_analysis_unavailable_send_failed turn_id=%s "
                "message_id=%s",
                identity.turn_id,
                identity.message_id,
                exc_info=True,
            )

    async def close(self) -> None:
        tasks = tuple(self._material_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.audio_analysis.close()

    async def discard_incremental_output(
        self, *, turn_id: str, persona_result_id: str
    ) -> bool:
        """Release a current writer before it attempts any wire sends."""
        normalized_turn_id = _require_turn_id_value(turn_id)
        normalized_result_id = str(persona_result_id or "").strip()
        if not normalized_result_id:
            raise ValueError("persona_result_identity_invalid")
        async with self._get_turn_lock(normalized_turn_id):
            writers = self._incremental_outputs.get(normalized_turn_id)
            if not writers:
                return False
            writer = writers.get(normalized_result_id)
            if writer is None:
                return False
            try:
                self._require_output_queue_open(normalized_turn_id, incremental=True)
            except RuntimeError:
                return False
            if writer.has_output or writer.has_wire_activity or writer.segment_count:
                return False
            writers.pop(normalized_result_id, None)
            if not writers:
                self._incremental_outputs.pop(normalized_turn_id, None)
                credit = self._turn_audio_credit.pop(normalized_turn_id, None)
                if credit is not None:
                    credit.close()
            writer.invalidate()
            return True

    async def emit_message_chain(
        self,
        message_chain: Any,
        *,
        turn_id: str,
        unified_msg_origin: str | None = None,
        raw_reply_text_override: str | None = None,
        platform_extras: dict[str, Any] | None = None,
    ) -> None:
        del unified_msg_origin

        normalized_turn_id = _require_turn_id_value(turn_id)
        extras = dict(platform_extras) if isinstance(platform_extras, dict) else {}
        segment_message_id = resolve_platform_segment_message_id(extras)
        async with self._get_turn_lock(normalized_turn_id):
            self._require_output_queue_open(normalized_turn_id)
            key = self._segment_key(normalized_turn_id, segment_message_id)
            if key in self._flushed_segment_keys:
                logger.debug(
                    "WIRING output_segment_duplicate_ignored turn_id=%s message_id=%s",
                    normalized_turn_id,
                    segment_message_id,
                )
                return
            segment_sequence = _require_segment_sequence(
                extras.get("logical_segment_index")
            )
            self._register_segment_sequence(
                turn_id=normalized_turn_id,
                message_id=segment_message_id,
                sequence=segment_sequence,
            )
            self._mark_turn_timing(normalized_turn_id, "emit_started_at")
            persona_segment = _extract_persona_segment(extras)
            texts, picture_paths, record_paths, record_texts = extract_outbound_message_parts(
                message_chain,
                preserve_text_whitespace=persona_segment is not None,
            )
            logger.debug(
                "WIRING output_parts turn_id=%s message_id=%s text_count=%s "
                "image_count=%s record_count=%s",
                normalized_turn_id,
                segment_message_id,
                len(texts),
                len(picture_paths),
                len(record_paths),
            )
            raw_reply_text = (
                str(raw_reply_text_override or "").strip()
                or "\n".join(texts).strip()
            )
            if persona_segment is not None:
                record_text = sanitize_assistant_output_segment_text(
                    "\n".join(record_texts)
                )
                reply_text = sanitize_assistant_output_segment_text(
                    "\n".join(texts)
                )
                semantic_text = str(extras.get("semantic_text") or "")
            else:
                record_text = sanitize_assistant_output_text(
                    "\n".join(record_texts).strip()
                )
                reply_text = sanitize_assistant_output_text("\n".join(texts).strip())
                semantic_text = str(extras.get("semantic_text") or "").strip()
            segment = self._get_pending_segment(normalized_turn_id, segment_message_id)
            if segment.finalized:
                raise RuntimeError(
                    f"output_segment_already_finalized:{segment_message_id}"
                )
            persona_plain_echo = (
                persona_segment is None
                and segment.persona_segment_index is not None
                and bool(reply_text)
                and not record_text
            )
            if persona_segment is not None:
                canonical_text = record_text if record_paths else reply_text
            elif persona_plain_echo:
                # tts_dual_output adds one merged Plain after the indexed
                # Records. It shares the first Record's logical ID, so it is
                # a text echo, not another output segment.
                canonical_text = ""
            else:
                canonical_text = _resolve_canonical_assistant_text(
                    semantic_text=semantic_text,
                    plain_text=reply_text,
                    record_text=record_text,
                    raw_reply_text=raw_reply_text,
                )
            segment.merge_sequence(segment_sequence)
            segment.merge_text(
                canonical_text,
                preserve_whitespace=persona_segment is not None,
            )
            segment.merge_semantic_text(
                canonical_text,
                preserve_whitespace=persona_segment is not None,
            )
            if persona_segment is not None:
                segment.merge_persona_segment(
                    index=persona_segment[0],
                    count=persona_segment[1],
                )
            segment.merge_images(picture_paths)
            if len(record_paths) > 1:
                raise ValueError(
                    f"output_segment_multiple_audio_files:{segment_message_id}"
                )
            tts_state, audio_attachment = _extract_platform_tts_delivery_state(
                extras,
                expected_turn_id=normalized_turn_id,
                expected_message_id=segment_message_id,
            )
            if audio_attachment == "present" and not record_paths:
                raise ValueError(
                    f"output_segment_audio_attachment_missing:{segment_message_id}"
                )
            if audio_attachment == "absent" and record_paths:
                raise ValueError(
                    f"output_segment_unexpected_audio_attachment:{segment_message_id}"
                )
            if record_paths:
                segment.merge_audio(path=record_paths[0])
            if tts_state is not None:
                segment.merge_tts_terminal_state(**tts_state)
                if self.performance_curves.owns_request(
                    turn_id=normalized_turn_id,
                    request_id=tts_state["request_id"],
                ):
                    segment.bind_performance_curve_request(tts_state["request_id"])

            if extras.pop("_ag99live_ardy_body_expected", False) is True:
                segment.require_ardy_body()
            ardy_body = extras.pop("_ag99live_ardy_body", None)
            if ardy_body is not None:
                if not isinstance(ardy_body, dict):
                    raise ValueError("output_segment_ardy_body_invalid")
                segment.merge_ardy_body(ardy_body)
            ardy_dialogue = extras.pop("_ag99live_ardy_dialogue", None)
            if ardy_dialogue is not None:
                segment.merge_ardy_dialogue(ardy_dialogue)

            motion_expected, motion_failure_reason = _resolve_motion_schedule(extras)
            motion_disabled = bool(extras.pop("_ag99live_motion_disabled", False))
            schedule = _extract_motion_schedule(extras)
            turn_level_independent_motion = (
                persona_segment is not None
                and isinstance(schedule, dict)
                and str(schedule.get("source") or "").strip()
                == "independent_provider"
                and schedule.get("persona_segmented") is not True
            )
            if persona_plain_echo or motion_disabled or segment.ardy_dialogue_mode:
                motion_candidate, motion_resolution_failure = None, ""
            else:
                motion_candidate, motion_resolution_failure = self._resolve_motion(
                    platform_extras=extras,
                )
            if turn_level_independent_motion and not motion_disabled and not persona_plain_echo:
                if normalized_turn_id in self._turn_level_motion_consumed:
                    motion_candidate = None
                    motion_expected = False
                    motion_failure_reason = ""
                else:
                    if motion_candidate is not None or motion_expected:
                        self._turn_level_motion_consumed.add(normalized_turn_id)
            if persona_plain_echo or motion_disabled or segment.ardy_dialogue_mode:
                # An unindexed Plain echo only contributes visible text. The
                # indexed TTS delivery owns this logical segment's motion state.
                motion_expected = False
                motion_failure_reason = ""
            if self.deferred_motion.contains(normalized_turn_id, segment_message_id):
                motion_expected = False
                motion_failure_reason = ""
                motion_resolution_failure = ""
            logger.debug(
                "WIRING output_motion_resolved turn_id=%s message_id=%s "
                "client_object_count=%s candidate_present=%s expected=%s "
                "failure=%s schedule_failure=%s",
                normalized_turn_id,
                segment_message_id,
                len(iter_platform_motion_client_objects(extras)),
                motion_candidate is not None,
                motion_expected,
                motion_resolution_failure or "<none>",
                motion_failure_reason or "<none>",
            )
            if motion_expected:
                segment.require_motion()
            if motion_resolution_failure:
                segment.merge_motion_failure(motion_resolution_failure)
            elif motion_failure_reason:
                segment.merge_motion_failure(motion_failure_reason)
            if motion_candidate is not None:
                segment.merge_motion(**motion_candidate)

    async def finalize_output_segment(self, *, turn_id: str, message_id: str) -> None:
        """Publish a completed logical message without closing its Turn."""
        normalized_turn_id = _require_turn_id_value(turn_id)
        normalized_message_id = _require_message_id_value(message_id)
        async with self._get_turn_lock(normalized_turn_id):
            self._require_output_queue_open(normalized_turn_id)
            key = self._segment_key(normalized_turn_id, normalized_message_id)
            if key in self._flushed_segment_keys:
                return
            segment = self._pending_segments.get(key)
            if segment is None:
                raise ValueError(
                    f"output_segment_missing:{normalized_turn_id}:{normalized_message_id}"
                )
            segment.finalize()
        await self._flush_finalized_segments_in_order(normalized_turn_id)

    def output_failure_reason(self, turn_id: str) -> str | None:
        return self._output_failures.get(turn_id)

    async def require_playback_queue_closed(self, turn_id: str) -> None:
        # An immediate client acknowledgement may race the awaited closure send.
        # Observe closure only after its owner releases the same Turn lock.
        async with self._get_turn_lock(turn_id):
            if turn_id in self._incremental_outputs and turn_id not in self._closed_turn_ids:
                raise RuntimeError("incremental_output_playback_before_synth_finished")

    async def close_turn_output_queue(
        self, *, turn_id: str, failure_reason: str | None = None
    ) -> None:
        normalized_turn_id = _require_turn_id_value(turn_id)
        # Deferred motion is an optional side channel.  Waiting for its model
        # result here makes synth_finished depend on a slow action provider and
        # can keep the whole Turn open for its 30 second timeout.  The pending
        # segment already advertises `motion: pending`; the delivery task may
        # publish the eventual result while the Turn is still playable.
        if self._is_turn_terminal(normalized_turn_id):
            return
        await self._flush_finalized_segments_in_order(normalized_turn_id)
        async with self._get_turn_lock(normalized_turn_id):
            if normalized_turn_id in self._closed_turn_ids:
                return
            if normalized_turn_id in self._closing_turn_ids:
                return
            writers = self._incremental_outputs.get(normalized_turn_id, {})
            incremental = next(reversed(writers.values()), None)
            for result_writer in writers.values():
                # A writer opened from a Persona header may have no segment if
                # generation failed before its first segment_start. Let the
                # no-output branch below fail that Turn with a control error.
                if result_writer.segment_count:
                    # All resources must explicitly close; text/audio EOF alone
                    # cannot settle a still-pending optional motion producer.
                    result_writer.require_complete()
                if result_writer.has_output:
                    self._emitted_turn_ids.add(normalized_turn_id)
                if result_writer.failure_reason and getattr(
                    result_writer, "failure_fatal", True
                ):
                    self._output_failures[normalized_turn_id] = result_writer.failure_reason
            self._closing_turn_ids.add(normalized_turn_id)
            if failure_reason:
                self._output_failures[normalized_turn_id] = failure_reason
            try:
                pending_segment = self._first_pending_segment(normalized_turn_id)
                if pending_segment is not None:
                    reason = (
                        "output_segment_not_finalized:"
                        f"{normalized_turn_id}:{pending_segment.message_id}"
                    )
                    error_sent = await self._publish_output_error(
                        turn_id=normalized_turn_id,
                        message=reason,
                    )
                    if not error_sent:
                        raise RuntimeError(f"control_error_send_failed:{normalized_turn_id}")
                    await self._finish_turn(
                        turn_id=normalized_turn_id,
                        success=False,
                        reason=reason,
                    )
                    return
                if normalized_turn_id not in self._emitted_turn_ids:
                    reason = self._output_failures.get(normalized_turn_id) or (
                        f"output_segment_missing:{normalized_turn_id}"
                    )
                    error_sent = await self._publish_output_error(
                        turn_id=normalized_turn_id,
                        message=reason,
                    )
                    if not error_sent:
                        raise RuntimeError(
                            f"control_error_send_failed:{normalized_turn_id}"
                        )
                    await self._finish_turn(
                        turn_id=normalized_turn_id,
                        success=False,
                        reason=reason,
                    )
                    return
                success = normalized_turn_id not in self._output_failures
                reason = self._output_failures.get(normalized_turn_id)
                if incremental is not None:
                    sent = await incremental.send_final_control(
                        build_control_synth_finished(
                            turn_id=normalized_turn_id,
                            success=success,
                            reason=reason,
                        )
                    )
                elif self._output_port is not None:
                    try:
                        await self._output_port.publish_control(
                            ControlEvent(
                                type=TYPE_CONTROL_SYNTH_FINISHED,
                                turn_id=normalized_turn_id,
                                payload={
                                    "success": success,
                                    "reason": reason or "",
                                },
                            )
                        )
                    except Exception as exc:
                        raise RuntimeError(
                            f"synth_finished_send_failed:{normalized_turn_id}"
                        ) from exc
                    sent = True
                else:
                    sent = await self._send_json(
                        build_control_synth_finished(
                            turn_id=normalized_turn_id,
                            success=success,
                            reason=reason,
                        )
                    )
                if not sent:
                    raise RuntimeError(f"synth_finished_send_failed:{normalized_turn_id}")
                self._closed_turn_ids.add(normalized_turn_id)
                try:
                    self.performance_curves.cancel_turn(normalized_turn_id)
                except Exception:  # noqa: BLE001 - optional cleanup must not reopen output.
                    logger.exception(
                        "Failed to cancel performance curve after output closure: turn_id=%s",
                        normalized_turn_id,
                    )
            finally:
                self._closing_turn_ids.discard(normalized_turn_id)

    def _get_pending_segment(self, turn_id: str, message_id: str) -> PendingOutputSegment:
        key = f"{turn_id}|{message_id}"
        segment = self._pending_segments.get(key)
        if segment is None:
            segment = PendingOutputSegment(turn_id=turn_id, message_id=message_id)
            self._pending_segments[key] = segment
        return segment

    async def _publish_output_error(self, *, turn_id: str, message: str) -> bool:
        if self._output_port is None:
            return await self._send_json(
                build_control_error(turn_id=turn_id, message=message)
            )
        try:
            await self._output_port.publish_error(
                ProtocolError(
                    code="output_segment_error",
                    message=message,
                    turn_id=turn_id,
                )
            )
        except Exception as exc:
            raise RuntimeError(f"control_error_send_failed:{turn_id}") from exc
        return True

    def _require_output_queue_open(self, turn_id: str, *, incremental: bool = False) -> None:
        if turn_id in self._incremental_outputs and not incremental:
            raise RuntimeError("output_segment_mixed_incremental_delivery")
        if (
            turn_id in self._closing_turn_ids
            or turn_id in self._closed_turn_ids
            or self._is_turn_terminal(turn_id)
        ):
            raise RuntimeError(f"output_segment_queue_closed:{turn_id}")

    def _resolve_motion(
        self,
        *,
        platform_extras: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        candidates = iter_platform_motion_client_objects(platform_extras)
        persona_segment = _extract_persona_segment(platform_extras)
        schedule = _extract_motion_schedule(platform_extras)
        persona_segmented = bool(
            isinstance(schedule, dict) and schedule.get("persona_segmented") is True
        )
        if persona_segment is not None:
            persona_segmented = persona_segmented or any(
                "persona_segment_index" in candidate
                or "persona_segment_count" in candidate
                for candidate in candidates
            )
        logger.debug(
            "WIRING output_motion_candidates count=%s persona_segment_index=%s",
            len(candidates),
            persona_segment[0] if persona_segment is not None else "<missing>",
        )
        if persona_segmented:
            if persona_segment is None:
                # The merged dual-output Plain has no Persona index. It is
                # visible text only and must not consume any segment action.
                return None, "persona_segment_index_missing"
            matching: list[dict[str, Any]] = []
            persona_streaming = platform_extras.get("persona_streaming") is True
            for candidate in candidates:
                candidate_index = candidate.get("persona_segment_index")
                candidate_count = candidate.get("persona_segment_count")
                if (
                    isinstance(candidate_index, bool)
                    or not isinstance(candidate_index, int)
                    or candidate_index < 0
                    or (
                        candidate_count is None
                        and not persona_streaming
                    )
                    or (
                        candidate_count is not None
                        and (
                            isinstance(candidate_count, bool)
                            or not isinstance(candidate_count, int)
                            or candidate_count <= 0
                            or candidate_index >= candidate_count
                        )
                    )
                ):
                    return None, "output_segment_persona_motion_index_invalid"
                if (
                    persona_segment[1] is not None
                    and candidate_count != persona_segment[1]
                ):
                    return None, "output_segment_persona_motion_count_mismatch"
                if candidate_index == persona_segment[0]:
                    matching.append(candidate)
            if len(matching) > 1:
                return None, "output_segment_persona_multiple_motion_objects"
            if not matching:
                reason = _resolve_persona_segment_failure_reason(
                    schedule,
                    segment_index=persona_segment[0],
                )
                return None, f"motion_schedule_failed:{reason}"
            candidates = matching
        elif candidates:
            # An indexed action without matching segment metadata is invalid;
            # it must not be treated as a turn-level action.
            unindexed_candidates = [
                candidate
                for candidate in candidates
                if "persona_segment_index" not in candidate
                and "persona_segment_count" not in candidate
            ]
            if len(unindexed_candidates) != len(candidates):
                candidates = unindexed_candidates
            if persona_segment is not None:
                # The independent provider produces one turn-level result.
                # It is consumed once, by the first delivered Persona TTS
                # segment, without pretending it contains a Persona index.
                turn_level = [
                    candidate
                    for candidate in candidates
                    if str(candidate.get("source") or "").strip()
                    == "independent_provider"
                ]
                if turn_level:
                    candidates = turn_level
        if len(candidates) > 1:
            return None, "output_segment_multiple_motion_objects"
        if candidates:
            motion_object = candidates[0]
            payload = motion_object.get("motion_payload")
            if not isinstance(payload, dict):
                payload = motion_object.get("intent")
            if not isinstance(payload, dict):
                payload = motion_object.get("plan")
            if not isinstance(payload, dict):
                return None, "output_segment_motion_payload_missing"
            return {
                "payload": payload,
                "mode": str(motion_object.get("mode") or "preview"),
                "source": str(motion_object.get("source") or "platform_extras"),
            }, ""
        return None, ""

    async def _flush_segment(self, segment: PendingOutputSegment) -> bool:
        if segment.sequence is None:
            raise RuntimeError(f"output_segment_sequence_missing:{segment.message_id}")
        if self._is_turn_terminal(segment.turn_id):
            return False
        audio_slot: dict[str, Any] = {"state": "absent"}
        cached_path: str | None = None
        if segment.audio_path:
            try:
                cached_path, audio_url = await asyncio.to_thread(
                    self.media_service.cache_audio_file,
                    segment.audio_path,
                )
                audio_slot = {"state": "present", "url": audio_url}
                segment.cached_audio_path = cached_path
                segment.cached_audio_duration_ms = self._read_audio_duration_ms(
                    cached_path
                )
            except Exception as exc:  # noqa: BLE001
                failure_reason = f"audio_cache_failed:{type(exc).__name__}"
                if not segment.audio_failure_reason:
                    segment.audio_failure_reason = failure_reason
                logger.warning(
                    "WIRING output_audio_cache_failed turn_id=%s message_id=%s "
                    "path=%s reason=%s",
                    segment.turn_id,
                    segment.message_id,
                    segment.audio_path,
                    failure_reason,
                    exc_info=True,
                )
                audio_slot = {
                    "state": "failed",
                    "reason": segment.audio_failure_reason,
                }

        self._publish_cached_audio_duration(
            segment.turn_id,
            segment.message_id,
            segment.cached_audio_duration_ms,
        )

        if cached_path is not None:
            try:
                status, reason, identity = await self.audio_analysis.start_cached_wav(
                    turn_id=segment.turn_id,
                    message_id=segment.message_id,
                    sequence=segment.sequence,
                    cached_path=cached_path,
                )
                if status in {"unavailable", "failed"}:
                    if identity is None:
                        identity = AudioStreamIdentity(
                            segment.turn_id,
                            segment.message_id,
                            segment.sequence,
                            uuid4().hex,
                        )
                        await self._send_audio_analysis_unavailable(
                            identity,
                            reason or "audio_analysis_unavailable",
                        )
                    logger.debug(
                        "WIRING audio_analysis_unavailable turn_id=%s "
                        "message_id=%s reason=%s",
                        segment.turn_id,
                        segment.message_id,
                        reason or "audio_analysis_unavailable",
                    )
            except Exception as exc:  # noqa: BLE001 - Analysis never fails the audio.
                identity = AudioStreamIdentity(
                    segment.turn_id,
                    segment.message_id,
                    segment.sequence,
                    uuid4().hex,
                )
                await self._send_audio_analysis_unavailable(
                    identity,
                    f"audio_analysis_unavailable:{type(exc).__name__}",
                )
                logger.debug(
                    "WIRING audio_analysis_start_failed turn_id=%s message_id=%s "
                    "reason=%s",
                    segment.turn_id,
                    segment.message_id,
                    type(exc).__name__,
                )

        async with self._get_turn_lock(segment.turn_id):
            key = self._segment_key(segment.turn_id, segment.message_id)
            if (
                self._pending_segments.get(key) is not segment
                or self._is_turn_terminal(segment.turn_id)
            ):
                return False
            self._require_output_queue_open(segment.turn_id)
            await self._publish_segment_locked(segment, audio_slot)
        return True

    async def _publish_segment_locked(
        self,
        segment: PendingOutputSegment,
        audio_slot: dict[str, Any],
    ) -> None:
        if segment.ardy_dialogue_mode:
            source_motion_slot = {"state": "absent"}
            motion_slot = self.compile_ardy_face_slot(segment, audio_slot)
        else:
            source_motion_slot = self.build_motion_slot(segment)
            motion_slot = source_motion_slot
            motion_slot = self.compile_motion_slot(segment, motion_slot, audio_slot)
            if self.deferred_motion.contains(segment.turn_id, segment.message_id):
                ready_slot = await self.deferred_motion.wait_ready(
                    segment.turn_id,
                    segment.message_id,
                    timeout_seconds=0.25,
                )
                if ready_slot is not None:
                    motion_slot = ready_slot
                    self.deferred_motion.mark_inline(
                        segment.turn_id,
                        segment.message_id,
                    )
        logger.debug(
            "WIRING output_motion_slot_built turn_id=%s message_id=%s "
            "state=%s source=%s schema=%s",
            segment.turn_id,
            segment.message_id,
            motion_slot.get("state"),
            motion_slot.get("source") or "<none>",
            (
                str(
                    (motion_slot.get("payload") or {}).get("schema_version")
                    or ""
                )
                if isinstance(motion_slot.get("payload"), dict)
                else ""
            ),
        )
        speech_slot = {"state": "absent"}
        if segment.audio_failure_reason:
            audio_slot = {"state": "failed", "reason": segment.audio_failure_reason}
        text_slot = (
            {"state": "present", "content": segment.text}
            if segment.text
            else {"state": "absent"}
        )
        segment_payload = {
            "text": text_slot,
            "audio": audio_slot,
            "motion": motion_slot,
            "speech": speech_slot,
            "images": list(segment.images),
            "speaker_name": self.speaker_name,
            "avatar": "",
        }
        if segment.ardy_body is not None:
            segment_payload["ardy_body"] = segment.ardy_body
        if self._output_port is not None:
            try:
                await self._output_port.publish_segment(
                    OutputSegmentEnvelope(
                        turn_id=segment.turn_id,
                        message_id=segment.message_id,
                        sequence=segment.sequence,
                        payload=segment_payload,
                    )
                )
            except Exception as exc:
                raise RuntimeError(
                    f"output_segment_send_failed:{segment.message_id}"
                ) from exc
        else:
            sent = await self._send_json(
                build_output_segment(
                    turn_id=segment.turn_id,
                    message_id=segment.message_id,
                    sequence=segment.sequence,
                    text=text_slot,
                    audio=audio_slot,
                    motion=motion_slot,
                    speech=speech_slot,
                    images=segment.images,
                    speaker_name=self.speaker_name,
                    avatar="",
                    ardy_body=segment.ardy_body,
                )
            )
            if not sent:
                raise RuntimeError(f"output_segment_send_failed:{segment.message_id}")
        if self._interaction_orchestrator is not None:
            self._interaction_orchestrator.register_segment(
                turn_id=segment.turn_id,
                message_id=segment.message_id,
                sequence=segment.sequence,
                published=True,
            )
        logger.info(
            "WIRING output_segment_sent turn_id=%s message_id=%s sequence=%s "
            "motion_state=%s motion_source=%s timestamp_epoch_ms=%s",
            segment.turn_id,
            segment.message_id,
            segment.sequence,
            motion_slot.get("state"),
            motion_slot.get("source") or "<none>",
            time.time_ns() // 1_000_000,
        )

        key = self._segment_key(segment.turn_id, segment.message_id)
        self._pending_segments.pop(key, None)
        self._flushed_segment_keys.add(key)
        self.deferred_motion.mark_sent(segment.turn_id, segment.message_id)
        if (
            len(self._material_tasks) < 8
            and audio_slot["state"] == "present"
            and not segment.ardy_dialogue_mode
        ):
            task = asyncio.create_task(
                self._publish_material_action(segment),
                name=f"ag99live-material-action:{segment.message_id}",
            )
            self._material_tasks[task] = (segment.turn_id, segment.message_id)
            task.add_done_callback(lambda done: self._material_tasks.pop(done, None))
        self._emitted_turn_ids.add(segment.turn_id)

        self.performance_curves.commit_output_side_effects(
            segment,
            source_motion_slot,
        )
        self.observations.record_motion_slot(
            motion_slot,
            source=segment.motion_source,
        )
        if segment.text:
            self.chat_buffer.add("assistant", segment.text)
        self.observations.record_motion_lab_raw_event(
            event_type="turn.assistant_output",
            turn_id=segment.turn_id,
            message_id=segment.message_id,
            source_route="output.segment",
            phase="assistant_output",
            assistant_text=segment.semantic_text,
            raw={
                "reply_text": segment.text,
                "images": list(segment.images),
                "motion": motion_slot,
                "chat_context": self.observations.motion_lab_chat_context(),
            },
        )
        if audio_slot["state"] == "present":
            self._mark_turn_timing(segment.turn_id, "audio_payload_sent_at")

    async def _publish_material_action(
        self,
        segment: PendingOutputSegment,
    ) -> None:
        if self._is_turn_terminal(segment.turn_id):
            return

        motion_payload = segment.motion_payload
        recipe_id = select_material_recipe(
            motion_payload=motion_payload if isinstance(motion_payload, dict) else None,
            assistant_text=segment.semantic_text or segment.text,
        )
        action_id = uuid4().hex
        expiry_ms = time.time_ns() // 1_000_000 + 15_000
        task = asyncio.current_task()
        try:
            composition = await self.material_composer.compile_recipe_async(
                recipe_id=recipe_id,
                seed=f"interaction-material:{segment.turn_id}:{segment.message_id}",
                action_id=action_id,
                pacing="interaction",
                sampling_identity={
                    "turn_id": segment.turn_id,
                    "message_id": segment.message_id,
                },
            )
        except Exception as exc:  # noqa: BLE001 - Optional material motion cannot fail output.
            logger.debug(
                "WIRING output_material_action_compile_failed turn_id=%s "
                "message_id=%s error=%s",
                segment.turn_id,
                segment.message_id,
                exc,
            )
            return
        if task is not None and self._material_tasks.get(task) != (
            segment.turn_id,
            segment.message_id,
        ):
            return
        if composition is None or self._is_turn_terminal(segment.turn_id):
            return
        if time.time_ns() // 1_000_000 >= expiry_ms:
            return
        envelope = build_ambient_action(
            turn_id=segment.turn_id,
            message_id=segment.message_id,
            action_id=action_id,
            expires_at_epoch_ms=expiry_ms,
            plan=composition["plan"],
            composition=composition,
        )
        try:
            sent = await self._send_json(envelope)
        except Exception as exc:  # noqa: BLE001 - optional selection cannot block the segment.
            logger.debug(
                "WIRING output_material_action_send_failed turn_id=%s message_id=%s error=%s",
                segment.turn_id,
                segment.message_id,
                exc,
            )
            return
        if not sent:
            logger.debug(
                "WIRING output_material_action_send_rejected turn_id=%s message_id=%s",
                segment.turn_id,
                segment.message_id,
            )
            return
        logger.debug(
            "WIRING output_material_action_sent turn_id=%s message_id=%s "
            "action_id=%s recipe_id=%s",
            segment.turn_id,
            segment.message_id,
            action_id,
            recipe_id,
        )

    async def _flush_finalized_segments_in_order(self, turn_id: str) -> None:
        async with self._get_segment_flush_lock(turn_id):
            while True:
                async with self._get_turn_lock(turn_id):
                    next_sequence = self._next_sequence_by_turn.setdefault(turn_id, 0)
                    message_id = self._segment_sequences.get(turn_id, {}).get(next_sequence)
                    if message_id is None:
                        return
                    segment = self._pending_segments.get(
                        self._segment_key(turn_id, message_id)
                    )
                    if segment is None:
                        raise RuntimeError(
                            f"output_segment_sequence_state_missing:{turn_id}:{next_sequence}"
                        )
                    if not segment.finalized:
                        return
                flushed = await self._flush_segment(segment)
                if not flushed:
                    return
                async with self._get_turn_lock(turn_id):
                    if self._next_sequence_by_turn.get(turn_id, 0) != next_sequence:
                        raise RuntimeError("output_segment_flush_sequence_changed")
                    self._next_sequence_by_turn[turn_id] = next_sequence + 1

    def _register_segment_sequence(
        self,
        *,
        turn_id: str,
        message_id: str,
        sequence: int,
    ) -> None:
        sequences = self._segment_sequences.setdefault(turn_id, {})
        existing_message_id = sequences.get(sequence)
        if existing_message_id is not None and existing_message_id != message_id:
            raise ValueError(
                f"output_segment_sequence_conflict:{turn_id}:{sequence}"
            )
        sequences[sequence] = message_id

    def _get_turn_lock(self, turn_id: str) -> asyncio.Lock:
        return self._turn_locks.setdefault(turn_id, asyncio.Lock())

    def _get_segment_flush_lock(self, turn_id: str) -> asyncio.Lock:
        return self._segment_flush_locks.setdefault(turn_id, asyncio.Lock())

    @staticmethod
    def _segment_key(turn_id: str, message_id: str) -> str:
        return f"{turn_id}|{message_id}"

    def _first_pending_segment(self, turn_id: str) -> PendingOutputSegment | None:
        return next(
            (
                segment
                for segment in self._pending_segments.values()
                if segment.turn_id == turn_id
            ),
            None,
        )
    def build_motion_slot(self, segment: PendingOutputSegment) -> dict[str, Any]:
        if segment.motion_payload is None:
            if segment.motion_failure_reason:
                logger.warning(
                    "WIRING output_motion_slot_failed turn_id=%s message_id=%s "
                    "reason=%s",
                    segment.turn_id,
                    segment.message_id,
                    segment.motion_failure_reason,
                )
                return {"state": "failed", "reason": segment.motion_failure_reason}
            if segment.motion_expected:
                logger.warning(
                    "WIRING output_motion_slot_failed turn_id=%s message_id=%s "
                    "reason=motion_schedule_payload_missing",
                    segment.turn_id,
                    segment.message_id,
                )
                return {"state": "failed", "reason": "motion_schedule_payload_missing"}
            return {"state": "absent"}
        payload = segment.motion_payload
        expression_intensity = payload.get("expression_intensity")
        if resolve_motion_payload_schema_version(payload) == MOTION_INTENT_V4_SCHEMA_VERSION:
            payload = normalize_motion_intent_payload(payload)
            if isinstance(expression_intensity, dict):
                payload["expression_intensity"] = dict(expression_intensity)
        message_type = resolve_engine_motion_message_type(payload)
        if message_type != TYPE_ENGINE_MOTION_INTENT:
            raise ValueError("output_segment_motion_type_invalid")
        payload = self.performance_curves.attach_ready_hint(
            motion_payload=payload,
            turn_id=segment.turn_id,
            message_id=segment.message_id,
            request_id=segment.performance_curve_request_id,
        )
        slot = {
            "state": "present",
            "message_type": message_type,
            "mode": str(payload.get("mode") or ""),
            "source": segment.motion_source or "provider",
            "payload": payload,
        }
        logger.debug(
            "WIRING output_motion_slot_present turn_id=%s message_id=%s "
            "source=%s schema=%s",
            segment.turn_id,
            segment.message_id,
            segment.motion_source or "<none>",
            str(payload.get("schema_version") or ""),
        )
        return slot

    def compile_motion_slot(
        self,
        segment: PendingOutputSegment,
        slot: dict[str, Any],
        audio_slot: dict[str, Any],
    ) -> dict[str, Any]:
        if slot.get("state") == "absent":
            return self.compile_speech_only_slot(segment, slot, audio_slot)
        if slot.get("state") != "present":
            return slot
        payload = slot.get("payload")
        if not isinstance(payload, dict):
            return {"state": "failed", "reason": "motion_payload_not_object"}
        if resolve_motion_payload_schema_version(payload) != MOTION_INTENT_V4_SCHEMA_VERSION:
            return slot
        if payload.get("motion_resource_id"):
            return {
                **slot,
                "message_type": TYPE_ENGINE_MOTION_INTENT,
            }

        target_duration_ms = segment.cached_audio_duration_ms
        if target_duration_ms is None and segment.cached_audio_path:
            target_duration_ms = self._read_audio_duration_ms(
                segment.cached_audio_path
            )
        if audio_slot.get("state") == "present" and target_duration_ms is None:
            return {
                "state": "failed",
                "reason": "motion_audio_duration_unavailable",
            }
        try:
            result = self.motion_plan_service.compile_motion_intent(
                payload,
                source=str(slot.get("source") or "provider"),
                motion_source=segment.motion_source,
                assistant_text=segment.semantic_text or segment.text,
                target_duration_ms=target_duration_ms,
                speech_active=audio_slot.get("state") == "present",
                expression_intensity=(
                    payload.get("expression_intensity")
                    if isinstance(payload.get("expression_intensity"), dict)
                    else None
                ),
                sampling_identity={
                    "turn_id": segment.turn_id,
                    "message_id": segment.message_id,
                },
            )
        except Exception as exc:  # noqa: BLE001 - A motion failure cannot fail output.
            logger.exception(
                "WIRING output_motion_compile_exception turn_id=%s message_id=%s",
                segment.turn_id,
                segment.message_id,
            )
            return {
                "state": "failed",
                "reason": f"motion_compile_exception:{type(exc).__name__}",
            }
        if not result.ok or result.plan is None:
            reason = result.reason or "motion_compile_failed"
            logger.warning(
                "WIRING output_motion_compile_failed turn_id=%s message_id=%s "
                "stage=%s reason=%s",
                segment.turn_id,
                segment.message_id,
                result.stage,
                reason,
            )
            return {"state": "failed", "reason": reason[:256]}
        plan = dict(result.plan)
        plan_diagnostics = plan.get("diagnostics")
        normalized_diagnostics = (
            dict(plan_diagnostics) if isinstance(plan_diagnostics, Mapping) else {}
        )
        existing_warnings = normalized_diagnostics.get("warnings")
        warnings = (
            [warning for warning in existing_warnings if isinstance(warning, str)]
            if isinstance(existing_warnings, list)
            else []
        )
        performance_diagnostics = result.diagnostics.get("performance_governor")
        performance_warnings = (
            performance_diagnostics.get("warnings")
            if isinstance(performance_diagnostics, Mapping)
            else None
        )
        if isinstance(performance_warnings, list):
            warnings.extend(
                warning
                for warning in performance_warnings
                if isinstance(warning, str)
            )
        normalized_diagnostics["warnings"] = list(dict.fromkeys(warnings))
        plan["diagnostics"] = normalized_diagnostics
        return {
            "state": "present",
            "message_type": "engine.parameter_plan",
            "mode": plan["mode"],
            "source": str(slot.get("source") or "provider"),
            "payload": plan,
        }

    def compile_ardy_face_slot(
        self,
        segment: PendingOutputSegment,
        audio_slot: dict[str, Any],
    ) -> dict[str, Any]:
        material = segment.ardy_face
        face = material.get("face") if isinstance(material, dict) else None
        if not isinstance(face, dict):
            return {"state": "failed", "reason": "ardy_face_material_missing"}
        if face.get("state") == "absent":
            return {"state": "absent"}
        if face.get("state") == "failed":
            reason = str(face.get("reason") or "ardy_face_generation_failed").strip()
            return {"state": "failed", "reason": reason[:256]}
        if face.get("state") != "present":
            return {"state": "failed", "reason": "ardy_face_state_invalid"}
        if audio_slot.get("state") != "present":
            return {
                "state": "failed",
                "reason": f"ardy_face_audio_unavailable:{audio_slot.get('state', 'unknown')}",
            }
        profile = material.get("profile")
        settings_snapshot = material.get("settings_snapshot")
        if not isinstance(profile, Mapping) or not isinstance(settings_snapshot, Mapping):
            return {"state": "failed", "reason": "ardy_face_compile_context_missing"}
        target_duration_ms = segment.cached_audio_duration_ms
        if target_duration_ms is None and segment.cached_audio_path:
            target_duration_ms = self._read_audio_duration_ms(segment.cached_audio_path)
        if target_duration_ms is None:
            return {"state": "failed", "reason": "ardy_face_audio_duration_unavailable"}
        try:
            result = compile_ardy_face(
                face_steps=face["steps"],
                profile=profile,
                settings_snapshot=settings_snapshot,
                assistant_text=segment.semantic_text or segment.text,
                target_duration_ms=target_duration_ms,
                segment_intent={"tendency": face.get("tendency", {})},
                expression_intensity_settings=getattr(
                    self.runtime_state,
                    "expression_intensity_settings",
                    None,
                ),
            )
        except Exception as exc:  # noqa: BLE001 - Face motion never fails the segment.
            logger.warning(
                "ARDY face compile failed turn_id=%s message_id=%s error=%s",
                segment.turn_id,
                segment.message_id,
                exc,
                exc_info=True,
            )
            return {
                "state": "failed",
                "reason": f"ardy_face_compile_exception:{type(exc).__name__}",
            }
        if not result.ok or result.plan is None:
            reason = str(result.reason or "ardy_face_compile_failed")
            logger.warning(
                "ARDY face compile rejected turn_id=%s message_id=%s stage=%s reason=%s",
                segment.turn_id,
                segment.message_id,
                result.stage,
                reason,
            )
            return {"state": "failed", "reason": reason[:256]}
        return {
            "state": "present",
            "message_type": "engine.parameter_plan",
            "mode": result.plan["mode"],
            "source": "ardy_face",
            "payload": result.plan,
        }

    def compile_speech_only_slot(
        self,
        segment: PendingOutputSegment,
        slot: dict[str, Any],
        audio_slot: dict[str, Any],
    ) -> dict[str, Any]:
        if (
            slot.get("state") != "absent"
            or audio_slot.get("state") != "present"
            or not (segment.semantic_text or segment.text).strip()
        ):
            return slot
        target_duration_ms = segment.cached_audio_duration_ms
        if target_duration_ms is None and segment.cached_audio_path:
            target_duration_ms = self._read_audio_duration_ms(
                segment.cached_audio_path
            )
        if target_duration_ms is None:
            return {
                "state": "failed",
                "reason": "speech_only_audio_duration_unavailable",
            }
        try:
            result = self.motion_plan_service.compile_speech_only(
                assistant_text=segment.semantic_text or segment.text,
                target_duration_ms=target_duration_ms,
                sampling_identity={
                    "turn_id": segment.turn_id,
                    "message_id": segment.message_id,
                },
            )
        except Exception as exc:  # noqa: BLE001 - Motion cannot fail audio output.
            logger.exception(
                "WIRING output_speech_only_compile_exception turn_id=%s message_id=%s",
                segment.turn_id,
                segment.message_id,
            )
            return {
                "state": "failed",
                "reason": f"speech_only_compile_exception:{type(exc).__name__}",
            }
        if not result.ok or result.plan is None:
            reason = result.reason or "speech_only_motion_compile_failed"
            if reason in {
                "voice_following_profile_unavailable",
                "voice_following_axes_unavailable",
            }:
                return slot
            logger.warning(
                "WIRING output_speech_only_compile_failed turn_id=%s message_id=%s "
                "stage=%s reason=%s",
                segment.turn_id,
                segment.message_id,
                result.stage,
                reason,
            )
            return {"state": "failed", "reason": reason[:256]}
        return {
            "state": "present",
            "message_type": "engine.parameter_plan",
            "mode": result.plan["mode"],
            "source": "speech_only",
            "payload": result.plan,
        }

    @staticmethod
    def _read_audio_duration_ms(path: str) -> int | None:
        if not path:
            return None
        try:
            with wave.open(path, "rb") as wav_file:
                sample_rate = wav_file.getframerate()
                frame_count = wav_file.getnframes()
            if sample_rate <= 0 or frame_count <= 0:
                return None
            return round(frame_count * 1000 / sample_rate)
        except (OSError, EOFError, wave.Error):
            return None

    def _publish_cached_audio_duration(
        self,
        turn_id: str,
        message_id: str,
        duration_ms: int | None,
    ) -> None:
        key = (turn_id, message_id)
        normalized_duration = (
            duration_ms
            if isinstance(duration_ms, int)
            and not isinstance(duration_ms, bool)
            and duration_ms > 0
            else None
        )
        self._cached_audio_duration_ms[key] = normalized_duration
        waiter = self._cached_audio_duration_waiters.pop(key, None)
        if waiter is not None:
            waiter.set()
        while len(self._cached_audio_duration_ms) > 512:
            oldest_key = next(iter(self._cached_audio_duration_ms))
            self._cached_audio_duration_ms.pop(oldest_key, None)

    async def wait_cached_audio_duration_ms(
        self,
        turn_id: str,
        message_id: str,
    ) -> int | None:
        key = (turn_id, message_id)
        if key not in self._cached_audio_duration_ms:
            waiter = self._cached_audio_duration_waiters.get(key)
            if waiter is None:
                waiter = asyncio.Event()
                self._cached_audio_duration_waiters[key] = waiter
            await waiter.wait()
        return self._cached_audio_duration_ms.get(key)


def _require_segment_sequence(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("output_segment_sequence_missing_or_invalid")
    return value


def _require_turn_id_value(turn_id: str | None) -> str:
    normalized = str(turn_id or "").strip()
    if not normalized:
        raise ValueError("Interactive protocol messages require a non-empty turn_id.")
    return normalized


def _require_message_id_value(message_id: str | None) -> str:
    normalized = str(message_id or "").strip()
    if not normalized:
        raise ValueError("Output segments require a non-empty message_id.")
    return normalized


def _resolve_canonical_assistant_text(
    *,
    semantic_text: str,
    plain_text: str,
    record_text: str,
    raw_reply_text: str,
) -> str:
    candidates = [
        ("semantic_text", sanitize_assistant_output_text(semantic_text)),
        ("plain_text", sanitize_assistant_output_text(plain_text)),
        ("record_text", sanitize_assistant_output_text(record_text)),
    ]
    populated = [(source, value) for source, value in candidates if value]
    distinct_values = {value for _source, value in populated}
    if len(distinct_values) > 1:
        sources = ",".join(source for source, _value in populated)
        raise ValueError(f"output_segment_canonical_text_conflict:{sources}")
    if populated:
        return populated[0][1]
    return sanitize_assistant_output_text(raw_reply_text)


def _extract_persona_segment(
    platform_extras: dict[str, Any],
) -> tuple[int, int | None] | None:
    if "persona_segment_index" not in platform_extras and "persona_segment_count" not in platform_extras:
        return None
    index = platform_extras.get("persona_segment_index")
    count = platform_extras.get("persona_segment_count")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise ValueError("output_segment_persona_index_invalid")
    if count is None and platform_extras.get("persona_streaming") is True:
        return index, None
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise ValueError("output_segment_persona_count_invalid")
    if index >= count:
        raise ValueError("output_segment_persona_index_out_of_range")
    return index, count


def _extract_motion_schedule(platform_extras: dict[str, Any]) -> dict[str, Any] | None:
    metadata = platform_extras.get("metadata")
    if not isinstance(metadata, dict):
        return None
    schedule = metadata.get("ag99live_motion_schedule")
    return schedule if isinstance(schedule, dict) else None


def _resolve_persona_segment_failure_reason(
    schedule: dict[str, Any] | None,
    *,
    segment_index: int,
) -> str:
    if not isinstance(schedule, dict):
        return "persona_motion_payload_missing"
    failure_reasons = schedule.get("persona_motion_failure_reasons")
    if isinstance(failure_reasons, dict):
        segment_reason = str(failure_reasons.get(str(segment_index)) or "").strip()
        if segment_reason:
            return segment_reason
    return (
        str(schedule.get("motion_resolution_reason") or "").strip()
        or "persona_motion_payload_missing"
    )


def _extract_platform_tts_delivery_state(
    platform_extras: dict[str, Any],
    *,
    expected_turn_id: str,
    expected_message_id: str,
) -> tuple[dict[str, str] | None, str]:
    if "output_segment" not in platform_extras:
        if "audio_attachment" in platform_extras:
            raise ValueError("output_segment_metadata_missing")
        return None, ""
    output_segment = platform_extras.get("output_segment")
    if not isinstance(output_segment, dict):
        raise ValueError("output_segment_metadata_invalid")
    tts = output_segment.get("tts")
    if not isinstance(tts, dict):
        raise ValueError("output_segment_tts_metadata_missing")

    segment_turn_id = str(output_segment.get("turn_id") or "").strip()
    segment_message_id = str(output_segment.get("message_id") or "").strip()
    external_correlation_id = str(
        output_segment.get("external_correlation_id") or ""
    ).strip()
    tts_turn_id = str(tts.get("turn_id") or "").strip()
    tts_message_id = str(tts.get("message_id") or "").strip()
    tts_external_correlation_id = str(
        tts.get("external_correlation_id") or ""
    ).strip()
    if segment_turn_id != tts_turn_id:
        raise ValueError("output_segment_tts_turn_id_mismatch")
    if segment_message_id != expected_message_id or tts_message_id != expected_message_id:
        raise ValueError("output_segment_tts_message_id_mismatch")
    if external_correlation_id != expected_turn_id:
        raise ValueError("output_segment_external_correlation_id_mismatch")
    if tts_external_correlation_id != external_correlation_id:
        raise ValueError("output_segment_tts_external_correlation_id_mismatch")

    audio_attachment = str(platform_extras.get("audio_attachment") or "").strip()
    if audio_attachment not in {"present", "absent"}:
        raise ValueError(f"output_segment_audio_attachment_invalid:{audio_attachment}")
    return {
        "request_id": str(tts.get("tts_request_id") or "").strip(),
        "status": str(tts.get("status") or "").strip(),
        "failure_code": str(tts.get("failure_code") or "").strip(),
    }, audio_attachment


def _resolve_motion_schedule(platform_extras: dict[str, Any]) -> tuple[bool, str]:
    metadata = platform_extras.get("metadata")
    if not isinstance(metadata, dict):
        return False, ""
    schedule = metadata.get("ag99live_motion_schedule")
    if not isinstance(schedule, dict):
        return False, ""
    scheduled = schedule.get("scheduled")
    if not isinstance(scheduled, bool):
        return True, "motion_schedule_metadata_invalid"
    source = str(schedule.get("source") or "").strip()
    reason = str(schedule.get("reason") or "").strip()
    resolution_reason = str(schedule.get("motion_resolution_reason") or "").strip()
    if scheduled:
        if not source:
            return True, "motion_schedule_source_missing"
        return True, ""
    if reason == "motion_payload_missing":
        return True, f"motion_schedule_failed:{resolution_reason or reason}"
    return False, ""
