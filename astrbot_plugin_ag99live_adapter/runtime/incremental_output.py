"""Connection-bound incremental output, owned by OutputSegmentCoordinator."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import perf_counter, time_ns
from typing import Any, Literal
from uuid import uuid4

from astrbot.api import logger

from ..protocol.binary_audio import MAX_OUTPUT_AUDIO_BYTES, build_output_audio_frame
from ..protocol.constants import SOURCE_ADAPTER
from ..protocol.parser import build_message_envelope
from ..protocol.schema_versions import INCREMENTAL_OUTPUT_SCHEMA_VERSION
from .audio_credit import AudioCredit

Resource = Literal["text", "audio", "motion"]
Status = Literal["completed", "failed", "cancelled"]
SendPayload = Callable[[dict[str, Any] | bytes], Awaitable[bool]]


def _identity(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("incremental_output_identity_invalid")
    return value


@dataclass(slots=True)
class _Stream:
    stream_id: str = field(default_factory=lambda: uuid4().hex)
    seq: int = 0
    status: str = "open"
    samples: int = 0
    motion_payload: dict[str, Any] | None = None
    motion_revision: int = 0


@dataclass(slots=True)
class _Segment:
    message_id: str
    streams: dict[str, _Stream] = field(default_factory=dict)
    text: str = ""
    text_units: int = 0


@dataclass(slots=True)
class _PendingMotion:
    payload: dict[str, Any] | None
    reason: str
    final: bool
    anchor: str


class IncrementalOutputSession:
    """One admitted Persona result; no socket reader, TTS or Turn lifecycle.

    The owner supplies its Turn lock, current-owner guard and a connection-bound
    sender. PCM has separate bounded desktop credit; waiting for playback
    capacity never holds the shared text/motion writer lock.
    """

    def __init__(
        self,
        *,
        turn_id: str,
        core_turn_id: str,
        persona_result_id: str,
        lock: asyncio.Lock,
        send_payload: SendPayload,
        require_open: Callable[[], None],
        require_current: Callable[[], None],
        on_text_complete: Callable[[str], None],
        on_audio_sent: Callable[[], None] | None = None,
        on_audio_stream_started: Callable[[int, str, str], None] | None = None,
        on_audio_chunk: (
            Callable[[int, str, str, int, bytes], Awaitable[bool] | bool] | None
        ) = None,
        on_audio_stream_ended: Callable[[int, str, str, str, str], None] | None = None,
        on_motion_started: Callable[[int, str], None] | None = None,
        compile_motion_payload: Callable[
            [int, str, str, bool, int | None, dict[str, Any]],
            tuple[dict[str, Any] | None, str],
        ],
        turn_audio_credit: AudioCredit | None = None,
        segment_offset: int = 0,
    ) -> None:
        self.turn_id = _identity(turn_id)
        self.core_turn_id = _identity(core_turn_id)
        self.persona_result_id = _identity(persona_result_id)
        self._lock = lock
        self._send_payload = send_payload
        self._guard_open = require_open
        self._require_current = require_current
        self._on_text_complete = on_text_complete
        self._on_audio_sent = on_audio_sent
        self._on_audio_stream_started = on_audio_stream_started
        self._on_audio_chunk = on_audio_chunk
        self._on_audio_stream_ended = on_audio_stream_ended
        self._on_motion_started = on_motion_started
        self._compile_motion_payload = compile_motion_payload
        self._segments: dict[int, _Segment] = {}
        self._text_units = 0
        self.has_output = False
        self.failure_reason: str | None = None
        # Progress/interjection streams are supplementary. The Core marks
        # those writers non-fatal so an optional media failure cannot fail the
        # owning conversational Turn.
        self.failure_fatal = True
        self._broken = False
        self._wire_activity = False
        self._audio_lock = asyncio.Lock()
        # Motion compilation is CPU-heavy and optional.  Keep it serialized
        # separately from the shared wire-state lock so it cannot stall PCM
        # admission while a streamed motion revision is being compiled.
        self._motion_lock = asyncio.Lock()
        self._audio_credit = AudioCredit(turn_audio_credit)
        self._segment_offset = segment_offset
        self._pending_motion: dict[int, _PendingMotion] = {}
        self._speech_only_motion_requests: set[int] = set()
        self._created_at = perf_counter()
        self._observed_resources: set[str] = set()

    def _observe_first(self, resource: str, index: int, message_id: str) -> None:
        if resource in self._observed_resources:
            return
        self._observed_resources.add(resource)
        logger.info(
            "DIAG latency.incremental_first_%s frontend_turn_id=%s core_turn_id=%s "
            "persona_result_id=%s segment_index=%s message_id=%s "
            "writer_elapsed_ms=%.1f timestamp_epoch_ms=%s",
            resource, self.turn_id, self.core_turn_id, self.persona_result_id,
            index, message_id, (perf_counter() - self._created_at) * 1000,
            time_ns() // 1_000_000,
        )

    @property
    def delivered_motion_segment_indexes(self) -> frozenset[int]:
        """Segments whose motion update was accepted by the bound sender."""
        return frozenset(
            index for index, segment in self._segments.items()
            if segment.streams.get("motion") is not None
            and segment.streams["motion"].motion_payload is not None
        )

    @property
    def segment_count(self) -> int:
        return len(self._segments)

    @property
    def has_wire_activity(self) -> bool:
        return self._wire_activity

    def invalidate(self) -> None:
        self._audio_credit.close()
        self._pending_motion.clear()
        self._speech_only_motion_requests.clear()

    async def claim_speech_only_motion_context(
        self,
        *,
        segment_index: int,
        message_id: str,
        core_turn_id: str,
        persona_result_id: str,
        stream_id: str,
    ) -> tuple[dict[str, Any] | None, str]:
        """Return one completed, audio-backed segment for speech-only compilation."""
        async with self._lock:
            self._require_current()
            if (
                core_turn_id != self.core_turn_id
                or persona_result_id != self.persona_result_id
            ):
                return None, "speech_only_motion_result_identity_mismatch"
            segment = self._segments.get(segment_index)
            if segment is None or segment.message_id != message_id:
                return None, "speech_only_segment_missing"
            motion = segment.streams.get("motion")
            audio = segment.streams.get("audio")
            text = segment.streams.get("text")
            if motion is None or motion.stream_id != stream_id:
                return None, "speech_only_motion_stream_identity_mismatch"
            if segment_index in self._speech_only_motion_requests:
                return None, "speech_only_motion_request_duplicate"
            if motion.status != "completed" or motion.motion_revision != 0:
                return None, "speech_only_motion_stream_not_empty_and_completed"
            if (
                audio is None
                or audio.status != "completed"
                or audio.samples <= 0
                or text is None
                or text.status != "completed"
                or not segment.text.strip()
            ):
                return None, "speech_only_segment_not_completed_with_audio"
            self._speech_only_motion_requests.add(segment_index)
            return {
                "assistant_text": segment.text,
                "target_duration_ms": max(
                    1,
                    round(audio.samples * 1000 / 32_000),
                ),
            }, ""

    def release_audio_credit(self, *, core_turn_id: str, persona_result_id: str,
                             released_bytes: int, released_frames: int) -> None:
        self._require_current()
        if core_turn_id != self.core_turn_id or persona_result_id != self.persona_result_id:
            raise ValueError("incremental_audio_credit_identity_invalid")
        self._audio_credit.release(released_bytes, released_frames)

    def _require_open(self) -> None:
        if self._broken:
            raise RuntimeError("incremental_output_failed_no_retry")
        self._guard_open()

    async def _send_once(
        self,
        payload: dict[str, Any] | bytes,
        *,
        counts_as_output: bool = True,
    ) -> None:
        try:
            self._require_open()
            self._wire_activity = True
            if not await self._send_payload(payload):
                raise RuntimeError("incremental_output_send_failed")
            self._require_open()
        except BaseException:
            # A cancelled/failed write may already have reached the client.
            # Never retry the same sequence or replay its accepted samples.
            self._broken = True
            raise
        if counts_as_output:
            self.has_output = True

    def require_complete(self) -> None:
        self._require_open()
        if not self._segments or any(
            set(segment.streams) != {"text", "audio", "motion"}
            or any(stream.status == "open" for stream in segment.streams.values())
            for segment in self._segments.values()
        ):
            raise RuntimeError("incremental_output_production_unclosed")

    async def send_final_control(self, payload: dict[str, Any]) -> bool:
        """Owner-only closure send; closing is allowed, stale owners are not."""
        try:
            if self._broken:
                raise RuntimeError("incremental_output_failed_no_retry")
            self._require_current()
            sent = await self._send_payload(payload)
            self._require_current()
            if not sent:
                self._broken = True
            return sent
        except BaseException:
            self._broken = True
            raise

    def _stream(self, resource: Resource, index: int) -> tuple[_Segment, _Stream]:
        if type(index) is not int or index not in self._segments:
            raise ValueError("incremental_output_segment_missing")
        segment = self._segments[index]
        stream = segment.streams.get(resource)
        if stream is None or stream.status != "open":
            raise RuntimeError("incremental_output_stream_not_open")
        return segment, stream

    def _payload(
        self, index: int, segment: _Segment, stream: _Stream
    ) -> dict[str, Any]:
        return {
            "schema_version": INCREMENTAL_OUTPUT_SCHEMA_VERSION,
            "core_turn_id": self.core_turn_id,
            "persona_result_id": self.persona_result_id,
            "segment_index": index,
            "segment_message_id": segment.message_id,
            "stream_id": stream.stream_id,
            "seq": stream.seq,
        }

    async def _send_event(
        self, resource: Resource, kind: str, payload: dict[str, Any]
    ) -> None:
        await self._send_once(
            build_message_envelope(
                f"output.{resource}_stream_{kind}",
                source=SOURCE_ADAPTER,
                turn_id=self.turn_id,
                payload=payload,
            ),
            counts_as_output=kind in {"delta", "update"},
        )

    async def start_stream(
        self, resource: Resource, *, segment_index: int, message_id: str
    ) -> None:
        pending_motion: _PendingMotion | None = None
        async with self._lock:
            self._require_open()
            if resource not in {"text", "audio", "motion"}:
                raise ValueError("incremental_output_resource_invalid")
            _identity(message_id)
            if type(segment_index) is not int or not 0 <= segment_index < 256 - self._segment_offset:
                raise ValueError("incremental_output_segment_order_invalid")
            segment = self._segments.get(segment_index)
            if segment is None:
                if segment_index != len(self._segments) or any(
                    prior.message_id == message_id for prior in self._segments.values()
                ):
                    raise ValueError("incremental_output_segment_order_invalid")
                segment = _Segment(message_id)
            if segment.message_id != message_id or resource in segment.streams:
                raise ValueError("incremental_output_duplicate_or_mismatched_start")
            stream = _Stream()
            payload = self._payload(segment_index, segment, stream)
            if resource == "audio":
                payload.update(encoding="pcm16le", sample_rate=32000, channels=1)
            await self._send_event(resource, "start", payload)
            stream.seq = 1
            segment.streams[resource] = stream
            self._segments[segment_index] = segment
            if resource == "motion" and self._on_motion_started is not None:
                self._on_motion_started(segment_index, segment.message_id)
            if resource == "audio" and self._on_audio_stream_started is not None:
                self._on_audio_stream_started(
                    segment_index,
                    segment.message_id,
                    stream.stream_id,
                )
            if resource == "motion":
                pending_motion = self._pending_motion.pop(segment_index, None)
        # A pending motion update may require a substantial compile.  Do it
        # after releasing the shared lock so audio/text streams can continue.
        if pending_motion is not None:
            await self._submit_motion(segment_index, pending_motion)

    async def append_text(self, segment_index: int, text: str) -> None:
        async with self._lock:
            self._require_open()
            segment, stream = self._stream("text", segment_index)
            if not isinstance(text, str) or not text:
                raise ValueError("incremental_output_text_delta_invalid")
            if len(text) > 65536:
                raise ValueError("incremental_output_text_capacity_invalid")
            units = len(text.encode("utf-16-le")) // 2
            if segment.text_units + units > 65536 or self._text_units + units > 262144:
                raise ValueError("incremental_output_text_capacity_invalid")
            payload = self._payload(segment_index, segment, stream)
            payload["text"] = text
            await self._send_event("text", "delta", payload)
            self._observe_first("text", segment_index, segment.message_id)
            segment.text += text
            segment.text_units += units
            self._text_units += units
            stream.seq += 1

    async def append_audio(
        self, segment_index: int, sample_offset: int, pcm: bytes
    ) -> None:
        async with self._audio_lock:
            self._require_open()
            segment, stream = self._stream("audio", segment_index)
            if type(sample_offset) is not int or sample_offset != stream.samples:
                raise ValueError("incremental_output_audio_offset_invalid")
            if (
                not isinstance(pcm, bytes)
                or not pcm
                or len(pcm) % 2
                or len(pcm) > 1024 * 1024
            ):
                raise ValueError("incremental_output_audio_chunk_invalid")
            for offset in range(0, len(pcm), MAX_OUTPUT_AUDIO_BYTES):
                block = pcm[offset : offset + MAX_OUTPUT_AUDIO_BYTES]
                block_sample_offset = sample_offset + offset // 2
                await self._audio_credit.reserve(len(block))
                if self._on_audio_chunk is not None:
                    accepted = self._on_audio_chunk(
                        segment_index,
                        segment.message_id,
                        stream.stream_id,
                        block_sample_offset,
                        block,
                    )
                    if inspect.isawaitable(accepted):
                        await accepted

                lock_wait_started = perf_counter()
                async with self._lock:
                    lock_wait_ms = (perf_counter() - lock_wait_started) * 1000
                    if lock_wait_ms >= 100:
                        logger.warning(
                            "DIAG incremental_audio_lock_wait frontend_turn_id=%s "
                            "persona_result_id=%s segment_index=%s wait_ms=%.1f",
                            self.turn_id,
                            self.persona_result_id,
                            segment_index,
                            lock_wait_ms,
                        )
                    self._require_open()
                    segment, stream = self._stream("audio", segment_index)
                    if stream.samples != block_sample_offset:
                        raise RuntimeError("incremental_output_audio_offset_invalid")
                    payload = self._payload(segment_index, segment, stream)
                    payload.update(
                        turn_id=self.turn_id, sample_offset=stream.samples,
                        encoding="pcm16le", sample_rate=32000, channels=1,
                    )
                    await self._send_once(build_output_audio_frame(payload, block))
                    first_pcm_frame = "pcm" not in self._observed_resources
                    self._observe_first("pcm", segment_index, segment.message_id)
                    if first_pcm_frame and self._on_audio_sent is not None:
                        self._on_audio_sent()
                    stream.samples += len(block) // 2
                    stream.seq += 1

    async def publish_motion_result(
        self,
        segment_index: int,
        motion_payload: dict[str, Any] | None,
        *,
        reason: str = "",
        final: bool = True,
        anchor: str = "segment_start",
    ) -> bool:
        should_compile = False
        async with self._lock:
            self._require_open()
            if type(segment_index) is not int or not 0 <= segment_index < 256 - self._segment_offset:
                raise ValueError("incremental_output_segment_order_invalid")
            if type(final) is not bool:
                raise ValueError("incremental_output_motion_final_invalid")
            if not isinstance(anchor, str) or anchor != "segment_start":
                raise ValueError("incremental_output_motion_anchor_invalid")
            if not isinstance(reason, str) or len(reason.encode("utf-16-le")) // 2 > 4096:
                raise ValueError("incremental_output_motion_reason_invalid")
            normalized_payload = (
                dict(motion_payload)
                if isinstance(motion_payload, dict) and motion_payload
                else None
            )
            segment = self._segments.get(segment_index)
            stream = segment.streams.get("motion") if segment is not None else None
            fact = _PendingMotion(
                payload=normalized_payload,
                reason=reason,
                final=final,
                anchor=anchor,
            )
            if stream is None:
                self._pending_motion[segment_index] = fact
                return True
            should_compile = True
        if should_compile:
            return await self._submit_motion(segment_index, fact)
        return False

    async def _submit_motion(
        self,
        segment_index: int,
        fact: _PendingMotion,
    ) -> bool:
        # Serialize motion revisions, but never hold the shared wire-state lock
        # while running the synchronous compiler.
        async with self._motion_lock:
            async with self._lock:
                self._require_open()
                segment, stream = self._stream("motion", segment_index)
                stream_id = stream.stream_id
                message_id = segment.message_id
                assistant_text = segment.text
                audio = segment.streams.get("audio")
                speech_active = audio is not None
                target_duration_ms = (
                    round(audio.samples * 1000 / 32_000)
                    if audio is not None and audio.samples > 0
                    else None
                )

            payload = fact.payload
            compile_reason = ""
            if payload is not None:
                compile_started = perf_counter()
                try:
                    payload, compile_reason = await asyncio.to_thread(
                        self._compile_motion_payload,
                        segment_index,
                        message_id,
                        assistant_text,
                        speech_active,
                        target_duration_ms,
                        payload,
                    )
                except Exception as exc:  # noqa: BLE001 - Motion compilation is optional.
                    payload = None
                    compile_reason = (
                        f"motion_compile_exception:{type(exc).__name__}:{exc}"
                    )[:4096]
                compile_elapsed_ms = (perf_counter() - compile_started) * 1000
                if compile_elapsed_ms >= 100:
                    logger.info(
                        "DIAG incremental_motion_compile turn_id=%s "
                        "persona_result_id=%s segment_index=%s elapsed_ms=%.1f",
                        self.turn_id,
                        self.persona_result_id,
                        segment_index,
                        compile_elapsed_ms,
                    )

            compiled_fact = _PendingMotion(
                payload=payload,
                reason=compile_reason if payload is None and compile_reason else fact.reason,
                final=fact.final,
                anchor=fact.anchor,
            )
            async with self._lock:
                self._require_open()
                current_segment, current_stream = self._stream("motion", segment_index)
                if current_stream.stream_id != stream_id:
                    return False
                return await self._commit_motion_locked(
                    segment_index,
                    current_segment,
                    current_stream,
                    compiled_fact,
                )

    async def _commit_motion_locked(
        self,
        segment_index: int,
        segment: _Segment,
        stream: _Stream,
        fact: _PendingMotion,
    ) -> bool:
        payload = fact.payload
        if payload is None:
            if not fact.final:
                return True
            if stream.status != "open":
                return False
            await self._end_stream_locked(
                "motion",
                segment_index,
                status="failed",
                reason=fact.reason.strip() or "motion_payload_missing",
            )
            return True

        if stream.motion_payload == payload:
            if fact.final and stream.status == "open":
                await self._end_stream_locked("motion", segment_index)
            return True
        if stream.status != "open":
            return False

        revision = stream.motion_revision + 1
        if not 1 <= revision <= 2**31 - 1:
            raise ValueError("incremental_output_motion_revision_invalid")
        event = self._payload(segment_index, segment, stream)
        event["motion_payload"] = dict(payload)
        event["motion_revision"] = revision
        event["motion_anchor"] = fact.anchor
        await self._send_event("motion", "update", event)
        stream.motion_payload = dict(payload)
        stream.motion_revision = revision
        self._observe_first("motion", segment_index, segment.message_id)
        stream.seq += 1
        if fact.final:
            await self._end_stream_locked("motion", segment_index)
        return True

    async def end_stream(
        self,
        resource: Resource,
        segment_index: int,
        *,
        status: Status = "completed",
        reason: str = "",
    ) -> None:
        if resource == "motion":
            async with self._motion_lock:
                async with self._lock:
                    await self._end_stream_locked(
                        resource, segment_index, status=status, reason=reason
                    )
            return
        if resource == "audio":
            async with self._audio_lock, self._lock:
                await self._end_stream_locked(
                    resource, segment_index, status=status, reason=reason
                )
            return
        async with self._lock:
            await self._end_stream_locked(
                resource, segment_index, status=status, reason=reason
            )

    async def _end_stream_locked(
        self,
        resource: Resource,
        segment_index: int,
        *,
        status: Status = "completed",
        reason: str = "",
    ) -> None:
        self._require_open()
        segment, stream = self._stream(resource, segment_index)
        if (
            status not in {"completed", "failed", "cancelled"}
            or not isinstance(reason, str)
            or len(reason.encode("utf-16-le")) // 2 > 4096
            or (status != "completed" and not reason.strip())
        ):
            raise ValueError("incremental_output_end_status_invalid")
        payload = self._payload(segment_index, segment, stream)
        payload.update(status=status, reason=reason)
        if resource == "text":
            payload["text_length"] = len(segment.text)
        elif resource == "audio":
            payload["total_samples"] = stream.samples
        await self._send_event(resource, "end", payload)
        stream.status = status
        stream.seq += 1
        if resource == "audio" and self._on_audio_stream_ended is not None:
            self._on_audio_stream_ended(
                segment_index,
                segment.message_id,
                stream.stream_id,
                status,
                reason,
            )
        if status != "completed" and resource != "motion":
            self.failure_reason = self.failure_reason or reason
        if resource == "text" and segment.text:
            self._on_text_complete(segment.text)
