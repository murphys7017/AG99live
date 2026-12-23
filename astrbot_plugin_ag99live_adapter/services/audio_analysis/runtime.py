"""Bounded asynchronous file and OLV PCM analysis runtime."""

from __future__ import annotations

import asyncio
import logging
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from uuid import uuid4

import numpy as np

from ...protocol.audio_features import build_output_audio_features
from ...protocol.binary_audio import MAX_OUTPUT_AUDIO_BYTES
from ...runtime.audio_credit import WINDOW_FRAMES
from .contracts import AudioFeatureFrame, AudioStreamIdentity
from .dsp import AudioDspProcessor, SpeechSignalState

SendJson = Callable[[dict[str, Any]], Awaitable[bool]]
MAX_PCM_QUEUE_CHUNKS = WINDOW_FRAMES
MAX_PCM_QUEUE_DURATION_MS = 500
MAX_PCM_STREAM_BUFFER_BYTES = MAX_OUTPUT_AUDIO_BYTES * 2
PCM_ANALYSIS_CHUNK_FRAMES = 4096
FEATURE_BATCH_SIZE = 3
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _AudioAnalysisStream:
    identity: AudioStreamIdentity
    sample_rate: int
    max_buffered_bytes: int
    processor: AudioDspProcessor
    state: SpeechSignalState
    predecessor: _AudioAnalysisStream | None = None
    # Keep one extra slot for the terminal marker after a full credit window.
    queue: asyncio.Queue[bytes | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=MAX_PCM_QUEUE_CHUNKS + 1)
    )
    buffer_space_available: asyncio.Event = field(default_factory=asyncio.Event)
    worker: asyncio.Task[None] | None = None
    producer: asyncio.Task[None] | None = None
    buffered_bytes: int = 0
    submitted_samples: int = 0
    feature_seq: int = 0
    started_at: float = field(default_factory=time.monotonic)
    frame_count: int = 0
    min_lip_sync_intensity: float | None = None
    max_lip_sync_intensity: float | None = None
    failure_reason: str = ""
    closed: bool = False


class AudioAnalysisRuntime:
    """Analyze cached WAV and OLV PCM without holding Turn/audio locks."""

    def __init__(
        self,
        send_json: SendJson,
        *,
        max_streams: int = 32,
        max_queue_duration_ms: int = MAX_PCM_QUEUE_DURATION_MS,
    ) -> None:
        if type(max_streams) is not int or not 1 <= max_streams <= 256:
            raise ValueError("audio_analysis_stream_capacity_invalid")
        if (
            type(max_queue_duration_ms) is not int
            or not 1 <= max_queue_duration_ms <= MAX_PCM_QUEUE_DURATION_MS
        ):
            raise ValueError("audio_analysis_queue_capacity_invalid")
        self._send_json = send_json
        self._max_streams = max_streams
        self._max_queue_duration_ms = max_queue_duration_ms
        self._streams: dict[str, _AudioAnalysisStream] = {}
        self._speech_streams: dict[str, _AudioAnalysisStream] = {}
        self._closed = False

    @staticmethod
    def _stream_key(identity: AudioStreamIdentity) -> str:
        return (
            f"{len(identity.turn_id)}:{identity.turn_id}"
            f"{len(identity.message_id)}:{identity.message_id}"
            f"{identity.sequence}:{identity.stream_id}"
        )

    def start_pcm_stream(
        self,
        identity: AudioStreamIdentity,
        *,
        sample_rate: int,
    ) -> None:
        self._require_available()
        key = self._stream_key(identity)
        if key in self._streams:
            raise ValueError("audio_analysis_stream_duplicate")
        if len(self._streams) >= self._max_streams:
            raise RuntimeError("audio_analysis_stream_capacity_exhausted")
        stream = self._create_ordered_stream(identity, sample_rate)
        stream.max_buffered_bytes = max(
            stream.max_buffered_bytes,
            MAX_PCM_STREAM_BUFFER_BYTES,
        )
        self._speech_streams[identity.turn_id] = stream
        self._streams[key] = stream
        stream.worker = asyncio.create_task(
            self._run_stream(key, stream),
            name=f"ag99-audio-analysis-{identity.stream_id[:12]}",
        )

    def submit_pcm16le(
        self,
        identity: AudioStreamIdentity,
        *,
        sample_offset: int,
        pcm16le: bytes,
    ) -> bool:
        stream = self._streams.get(self._stream_key(identity))
        if stream is None or stream.closed or stream.failure_reason:
            return False
        if (
            type(sample_offset) is not int
            or sample_offset != stream.submitted_samples
            or not isinstance(pcm16le, bytes)
            or not pcm16le
            or len(pcm16le) % 2
            or len(pcm16le) > 1024 * 1024
        ):
            self._fail_without_wait(stream, "audio_analysis_input_invalid")
            return False
        if (
            stream.queue.full()
            or stream.buffered_bytes + len(pcm16le) > stream.max_buffered_bytes
        ):
            self._fail_without_wait(stream, "audio_analysis_queue_overflow")
            return False
        try:
            stream.queue.put_nowait(pcm16le)
        except asyncio.QueueFull:
            self._fail_without_wait(stream, "audio_analysis_queue_overflow")
            return False
        stream.buffered_bytes += len(pcm16le)
        stream.submitted_samples += len(pcm16le) // 2
        return True

    async def wait_for_pcm_capacity(
        self,
        identity: AudioStreamIdentity,
        *,
        pcm_bytes: int,
    ) -> bool:
        """Wait until the analysis stream can accept the next PCM block.

        Streaming audio is the source of truth for the playback clock.  If the
        DSP worker briefly falls behind, waiting here keeps the audio and
        feature timelines aligned instead of terminating the feature track with
        ``audio_analysis_queue_overflow``.
        """
        stream = self._streams.get(self._stream_key(identity))
        if stream is None or stream.closed or stream.failure_reason:
            return False
        if type(pcm_bytes) is not int or pcm_bytes <= 0 or pcm_bytes % 2:
            return False
        if pcm_bytes > stream.max_buffered_bytes:
            self._fail_without_wait(stream, "audio_analysis_queue_overflow")
            return False

        while True:
            if stream.closed or stream.failure_reason:
                return False
            if (
                not stream.queue.full()
                and stream.buffered_bytes + pcm_bytes <= stream.max_buffered_bytes
            ):
                return True
            stream.buffer_space_available.clear()
            if (
                not stream.queue.full()
                and stream.buffered_bytes + pcm_bytes <= stream.max_buffered_bytes
            ):
                return True
            await stream.buffer_space_available.wait()

    def finish_pcm_stream(self, identity: AudioStreamIdentity) -> None:
        stream = self._streams.get(self._stream_key(identity))
        if stream is None or stream.closed:
            return
        if stream.failure_reason:
            stream.buffer_space_available.set()
            self._enqueue_terminal(stream)
            return
        stream.closed = True
        stream.buffer_space_available.set()
        self._enqueue_terminal(stream)

    async def start_cached_wav(
        self,
        *,
        turn_id: str,
        message_id: str,
        sequence: int,
        cached_path: str | Path,
    ) -> tuple[str, str, AudioStreamIdentity | None]:
        """Start streaming a cached WAV without delaying audio publication.

        Feature analysis is an optional side channel. The caller must be able to
        publish and play the cached audio while the first analysis batch is
        still being produced.
        """
        self._require_available()
        path = Path(cached_path)
        try:
            metadata = await asyncio.to_thread(_read_wav_metadata, path)
        except Exception as exc:  # noqa: BLE001 - Audio may still play without features.
            return "unavailable", f"audio_analysis_wav_invalid:{type(exc).__name__}", None
        if metadata is None:
            return "unavailable", "audio_analysis_wav_format_unsupported", None
        sample_rate, channel_count, sample_width, frame_count = metadata
        identity = AudioStreamIdentity(
            turn_id=turn_id,
            message_id=message_id,
            sequence=sequence,
            stream_id=uuid4().hex,
        )
        key = self._stream_key(identity)
        if key in self._streams or len(self._streams) >= self._max_streams:
            return "unavailable", "audio_analysis_stream_capacity_exhausted", None
        stream = self._create_ordered_stream(identity, sample_rate)
        self._speech_streams[turn_id] = stream
        stream.worker = asyncio.create_task(
            self._run_stream(key, stream),
            name=f"ag99-audio-analysis-{identity.stream_id[:12]}",
        )
        stream.producer = asyncio.create_task(
            self._feed_wav(
                key,
                stream,
                path,
                channel_count=channel_count,
                sample_width=sample_width,
                frame_count=frame_count,
            ),
            name=f"ag99-audio-file-feed-{identity.stream_id[:12]}",
        )
        return "pending", "", identity

    def cancel_stream(self, identity: AudioStreamIdentity, reason: str) -> None:
        key = self._stream_key(identity)
        stream = self._streams.pop(key, None)
        if stream is None:
            return
        stream.failure_reason = reason
        stream.closed = True
        stream.buffer_space_available.set()
        if self._speech_streams.get(identity.turn_id) is stream:
            self._speech_streams.pop(identity.turn_id, None)
        for task in (stream.producer, stream.worker):
            if task is not None and not task.done():
                task.cancel()

    def cancel_turn(self, turn_id: str) -> None:
        for key, stream in tuple(self._streams.items()):
            if stream.identity.turn_id == turn_id:
                self.cancel_stream(stream.identity, "audio_analysis_turn_cancelled")
        self._speech_streams.pop(turn_id, None)

    def reset(self) -> None:
        for stream in tuple(self._streams.values()):
            self.cancel_stream(stream.identity, "audio_analysis_runtime_reset")
        self._speech_streams.clear()

    async def close(self) -> None:
        self._closed = True
        tasks: list[asyncio.Task[None]] = []
        for stream in tuple(self._streams.values()):
            self.cancel_stream(stream.identity, "audio_analysis_runtime_closed")
            tasks.extend(
                task for task in (stream.producer, stream.worker)
                if task is not None
            )
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._streams.clear()
        self._speech_streams.clear()

    def _create_ordered_stream(
        self,
        identity: AudioStreamIdentity,
        sample_rate: int,
    ) -> _AudioAnalysisStream:
        predecessor = self._speech_streams.get(identity.turn_id)
        if (
            predecessor is None
            or identity.sequence != predecessor.identity.sequence + 1
        ):
            predecessor = None
            speech_state = SpeechSignalState()
        else:
            speech_state = predecessor.state
        stream = _AudioAnalysisStream(
            identity=identity,
            sample_rate=sample_rate,
            max_buffered_bytes=max(
                2,
                sample_rate * 2 * self._max_queue_duration_ms // 1000,
            ),
            processor=AudioDspProcessor(sample_rate, state=speech_state),
            state=speech_state,
            predecessor=predecessor,
        )
        return stream

    async def _feed_wav(
        self,
        key: str,
        stream: _AudioAnalysisStream,
        path: Path,
        *,
        channel_count: int,
        sample_width: int,
        frame_count: int,
    ) -> None:
        try:
            wav_file = await asyncio.to_thread(wave.open, str(path), "rb")
            try:
                remaining = frame_count
                while remaining > 0 and not stream.failure_reason:
                    frames_to_read = min(
                        PCM_ANALYSIS_CHUNK_FRAMES,
                        max(1, stream.sample_rate * MAX_PCM_QUEUE_DURATION_MS // 1000),
                        remaining,
                    )
                    raw = await asyncio.to_thread(wav_file.readframes, frames_to_read)
                    if not raw:
                        break
                    pcm16le = await asyncio.to_thread(
                        _decode_wav_chunk_to_mono_pcm16le,
                        raw,
                        channel_count=channel_count,
                        sample_width=sample_width,
                    )
                    if not await self._enqueue_file_chunk(stream, pcm16le):
                        break
                    remaining -= frames_to_read
                if remaining != 0 and not stream.failure_reason:
                    stream.failure_reason = "audio_analysis_wav_truncated"
            finally:
                await asyncio.to_thread(wav_file.close)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            stream.failure_reason = f"audio_analysis_file_read_failed:{type(exc).__name__}"
        finally:
            stream.closed = True
            if stream.failure_reason:
                self._enqueue_terminal(stream)
            else:
                await stream.queue.put(None)

    async def _enqueue_file_chunk(
        self,
        stream: _AudioAnalysisStream,
        pcm16le: bytes,
    ) -> bool:
        if len(pcm16le) > stream.max_buffered_bytes:
            stream.failure_reason = "audio_analysis_queue_overflow"
            return False

        while not stream.failure_reason:
            if stream.buffered_bytes + len(pcm16le) <= stream.max_buffered_bytes:
                break
            stream.buffer_space_available.clear()
            if stream.buffered_bytes + len(pcm16le) <= stream.max_buffered_bytes:
                continue
            await stream.buffer_space_available.wait()
        if stream.failure_reason:
            return False

        stream.buffered_bytes += len(pcm16le)
        try:
            await stream.queue.put(pcm16le)
        except BaseException:
            stream.buffered_bytes = max(0, stream.buffered_bytes - len(pcm16le))
            stream.buffer_space_available.set()
            raise
        stream.submitted_samples += len(pcm16le) // 2
        return True

    async def _run_stream(
        self,
        key: str,
        stream: _AudioAnalysisStream,
    ) -> None:
        pending_frames: list[AudioFeatureFrame] = []
        try:
            if stream.predecessor is not None:
                predecessor_worker = stream.predecessor.worker
                if predecessor_worker is not None:
                    await asyncio.gather(predecessor_worker, return_exceptions=True)
                if stream.predecessor.failure_reason:
                    stream.state.reset()
            while True:
                if stream.failure_reason:
                    await self._publish_unavailable(stream, stream.failure_reason)
                    return
                chunk = await stream.queue.get()
                if chunk is None:
                    if stream.failure_reason:
                        await self._publish_unavailable(stream, stream.failure_reason)
                        return
                    frames = await asyncio.to_thread(
                        stream.processor.append_pcm16le,
                        b"",
                        sample_offset=stream.processor.received_samples,
                        final=True,
                    )
                    pending_frames.extend(frames)
                    if pending_frames:
                        if not await self._publish_frames(stream, pending_frames, final=True):
                            return
                        pending_frames = []
                    elif stream.feature_seq == 0:
                        if not await self._publish_frames(stream, [], final=True):
                            return
                    else:
                        if not await self._publish_frames(stream, [], final=True):
                            return
                    return
                frames = await asyncio.to_thread(
                    stream.processor.append_pcm16le,
                    chunk,
                    sample_offset=stream.processor.received_samples,
                )
                stream.buffered_bytes = max(0, stream.buffered_bytes - len(chunk))
                stream.buffer_space_available.set()
                pending_frames.extend(frames)
                if stream.feature_seq == 0 and pending_frames:
                    if not await self._publish_frames(stream, pending_frames, final=False):
                        return
                    pending_frames = []
                while len(pending_frames) >= FEATURE_BATCH_SIZE:
                    batch = pending_frames[:FEATURE_BATCH_SIZE]
                    del pending_frames[:FEATURE_BATCH_SIZE]
                    if not await self._publish_frames(stream, batch, final=False):
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - Audio output is independent of analysis.
            stream.failure_reason = f"audio_analysis_failed:{type(exc).__name__}"
            await self._publish_unavailable(stream, stream.failure_reason)
        finally:
            stream.buffer_space_available.set()
            if stream.failure_reason:
                stream.state.reset()
                if stream.producer is not None and not stream.producer.done():
                    stream.producer.cancel()
            if self._streams.get(key) is stream:
                self._streams.pop(key, None)

    async def _publish_frames(
        self,
        stream: _AudioAnalysisStream,
        frames: list[AudioFeatureFrame],
        *,
        final: bool,
    ) -> bool:
        envelope = build_output_audio_features(
            turn_id=stream.identity.turn_id,
            message_id=stream.identity.message_id,
            sequence=stream.identity.sequence,
            stream_id=stream.identity.stream_id,
            feature_seq=stream.feature_seq,
            frames=[frame.to_payload() for frame in frames],
            final=final,
        )
        try:
            sent = await self._send_json(envelope)
        except Exception:  # noqa: BLE001 - The output transport can close mid-stream.
            sent = False
        if not sent:
            stream.failure_reason = "audio_analysis_feature_send_failed"
            return False
        if frames:
            intensities = [frame.lip_sync_intensity for frame in frames]
            batch_min = min(intensities)
            batch_max = max(intensities)
            stream.frame_count += len(frames)
            stream.min_lip_sync_intensity = (
                batch_min
                if stream.min_lip_sync_intensity is None
                else min(stream.min_lip_sync_intensity, batch_min)
            )
            stream.max_lip_sync_intensity = (
                batch_max
                if stream.max_lip_sync_intensity is None
                else max(stream.max_lip_sync_intensity, batch_max)
            )
        if stream.feature_seq == 0:
            logger.info(
                "Audio analysis first feature batch: turn_id=%s message_id=%s "
                "sequence=%s stream_id=%s frame_count=%s first_t_ms=%s "
                "lip_sync_min=%s lip_sync_max=%s first_ready_ms=%.1f",
                stream.identity.turn_id,
                stream.identity.message_id,
                stream.identity.sequence,
                stream.identity.stream_id,
                len(frames),
                frames[0].t_ms if frames else None,
                min(frame.lip_sync_intensity for frame in frames) if frames else None,
                max(frame.lip_sync_intensity for frame in frames) if frames else None,
                (time.monotonic() - stream.started_at) * 1000,
            )
        stream.feature_seq += 1
        if final:
            logger.info(
                "Audio analysis completed: turn_id=%s message_id=%s sequence=%s "
                "stream_id=%s feature_batches=%s frame_count=%s "
                "lip_sync_min=%s lip_sync_max=%s",
                stream.identity.turn_id,
                stream.identity.message_id,
                stream.identity.sequence,
                stream.identity.stream_id,
                stream.feature_seq,
                stream.frame_count,
                stream.min_lip_sync_intensity,
                stream.max_lip_sync_intensity,
            )
        return True

    async def _publish_unavailable(
        self,
        stream: _AudioAnalysisStream,
        reason: str,
    ) -> None:
        logger.warning(
            "Audio analysis unavailable: turn_id=%s message_id=%s sequence=%s "
            "stream_id=%s reason=%s feature_batches=%s frame_count=%s "
            "lip_sync_min=%s lip_sync_max=%s",
            stream.identity.turn_id,
            stream.identity.message_id,
            stream.identity.sequence,
            stream.identity.stream_id,
            reason[:128],
            stream.feature_seq,
            stream.frame_count,
            stream.min_lip_sync_intensity,
            stream.max_lip_sync_intensity,
        )
        envelope = build_output_audio_features(
            turn_id=stream.identity.turn_id,
            message_id=stream.identity.message_id,
            sequence=stream.identity.sequence,
            stream_id=stream.identity.stream_id,
            feature_seq=stream.feature_seq,
            frames=[],
            final=True,
            status="unavailable",
            reason=reason[:128],
        )
        try:
            await self._send_json(envelope)
        except Exception:  # noqa: BLE001
            pass

    def _enqueue_terminal(self, stream: _AudioAnalysisStream) -> None:
        try:
            stream.queue.put_nowait(None)
        except asyncio.QueueFull:
            stream.failure_reason = stream.failure_reason or "audio_analysis_queue_overflow"
            self._fail_without_wait(stream, stream.failure_reason)

    def _fail_without_wait(
        self,
        stream: _AudioAnalysisStream,
        reason: str,
    ) -> None:
        stream.failure_reason = reason
        while True:
            try:
                queued = stream.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if queued is not None:
                stream.buffered_bytes = max(0, stream.buffered_bytes - len(queued))
        stream.buffer_space_available.set()
        self._enqueue_terminal(stream)

    def _require_available(self) -> None:
        if self._closed:
            raise RuntimeError("audio_analysis_runtime_closed")


def _read_wav_metadata(
    path: Path,
) -> tuple[int, int, int, int] | None:
    with wave.open(str(path), "rb") as wav_file:
        if wav_file.getcomptype() != "NONE":
            return None
        sample_rate = wav_file.getframerate()
        channel_count = wav_file.getnchannels()
        sample_width = wav_file.getsampwidth()
        frame_count = wav_file.getnframes()
    if (
        not 8_000 <= sample_rate <= 192_000
        or not 1 <= channel_count <= 8
        or sample_width not in {1, 2, 3, 4}
        or frame_count < 0
    ):
        return None
    return sample_rate, channel_count, sample_width, frame_count


def _decode_wav_chunk_to_mono_pcm16le(
    raw: bytes,
    *,
    channel_count: int,
    sample_width: int,
) -> bytes:
    bytes_per_frame = channel_count * sample_width
    if not raw or len(raw) % bytes_per_frame:
        raise ValueError("audio_analysis_wav_frame_alignment_invalid")
    if sample_width == 1:
        values = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
        values = (values - 128.0) / 128.0
    elif sample_width == 2:
        values = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sample_width == 3:
        packed = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        integers = (
            packed[:, 0].astype(np.int32)
            | (packed[:, 1].astype(np.int32) << 8)
            | (packed[:, 2].astype(np.int32) << 16)
        )
        integers = np.where(integers & 0x800000, integers - 0x1000000, integers)
        values = integers.astype(np.float32) / 8_388_608.0
    else:
        values = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2_147_483_648.0
    mono = values.reshape(-1, channel_count).mean(axis=1)
    if not np.all(np.isfinite(mono)):
        raise ValueError("audio_analysis_wav_samples_invalid")
    pcm16 = np.clip(np.rint(mono * 32767.0), -32768, 32767).astype("<i2")
    return pcm16.tobytes()
