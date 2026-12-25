"""后端前端协议编排器。

TurnCoordinator 把"前端协议消息 ↔ AstrBot 事件总线 ↔ 出站回放"接在一起，
负责连接级协议路由、输入接纳和输出回执。业务侧 Turn 生命周期状态由已经挂载的
InteractionOrchestrator 统一持有；生命周期操作要求中枢已挂接。

入站
    1. 接收 transport 解码出的 JSON dict / 二进制帧，并在本层完成协议解析。
    2. handle_msg 按 message.type 路由：
         - system.*                                        → _handle_frontend_system
         - control.playback_finished                       → finalize_turn
         - control.interrupt                               → _handle_interrupt_signal
         - input.audio_stream_*                            → SpeechIngressService
         - input.text                                      → _commit_inbound_message
    3. 除 system.* 外，交互类 message.type 都要求 turn_id 非空
       （_require_interactive_turn_id）；前端 turn_id 通过 turn_identity_map 与
       后端 turn_id 互相绑定。

出站
    4. emit_message_chain 把输出交给 OutputSegmentCoordinator 合并为 logical output segment。
    5. finalize_output_segment 在 Core 确认一个 logical message 的物理发送全部完成后，立即发送该段。
    6. close_turn_output_queue 确认没有 pending segment 后，再发 control.synth_finished。
    7. finalize_turn → _finish_turn 在收到前端 control.playback_finished（或被打断）
       后发 control.turn_finished 并把 session_state 切回 idle。

边界
    - 不直接读写 WebSocket：所有出站都走注入的 send_json 回调。
    - 信封形状解析集中交给 protocol/parser.py，由本层在入口调用。
    - 出站信封交给 protocol/builder.py；动作作为 output.segment 的一个原子槽位发送。
    - 不感知动作语义内部细节：动作 payload 的提取、规范化在 motion/* 与 middleware/*，
      本中枢只决定"何时把动作 payload 广播给前端"。
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping
from math import isfinite
from time import monotonic
from typing import Any, Awaitable, Callable
from uuid import uuid4

from astrbot.api import logger

from ..protocol.binary_audio import parse_binary_audio_frame
from ..protocol.constants import (
    TYPE_INPUT_AUDIO_STREAM_START,
    TYPE_INPUT_TEXT,
    SOURCE_ADAPTER,
    SOURCE_FRONTEND,
)
from ..protocol.parser import build_message_envelope
from ..features.contracts import FEATURE_PROMPT_MESSAGES_EXTRA_KEY
from ..motion.material_composer import MaterialMotionComposer
from ..providers.contracts import (
    AvatarOutputPort,
    ControlEvent,
    ConversationEvent,
    ConversationEventKind,
    ConversationInput,
    SegmentBoundary,
)
from ..services.speech_service import SpeechIngressService
from .pre_action import PreActionRuntime
from .adapter_event_context import resolve_adapter_event_context
from .persona_lifecycle import PersonaTurnIdentity
from .conversation_observation_window import ConversationObservationWindow
from .image_diagnostics import (
    emit_image_input_diagnostics,
)
from .motion_observation_recorder import MotionObservationRecorder
from .output_segment_coordinator import OutputSegmentCoordinator
from .performance_curve_coordinator import PerformanceCurveCoordinator
from .incremental_output import IncrementalOutputSession, SendPayload
from .interaction_orchestrator import (
    FrontendMessageHandlers,
    InteractionOrchestrator,
)

_FEATURE_MESSAGE_QUEUE_LIMIT = 16
_FEATURE_MESSAGE_TTL_LIMIT_SECONDS = 15 * 60
_FEATURE_MESSAGE_TEXT_LIMIT = 4000


def _resolve_motion_work_turn_id(event: Any, fallback_turn_id: str) -> str:
    try:
        runtime_turn_id = resolve_adapter_event_context(event).core_turn_id
    except Exception:  # noqa: BLE001 - cleanup must retain its fallback.
        runtime_turn_id = ""
    if runtime_turn_id:
        return runtime_turn_id
    return str(fallback_turn_id or "").strip()


class TurnCoordinator:
    """后端单连接的协议+轮次编排器。

    一个 WebSocket 会话对应一个 TurnCoordinator 实例：内部以 _turn_lock 串行化协议侧
    轮次操作，避免"上一轮没收口就被下一轮覆盖"。InteractionOrchestrator 持有业务
    Turn 的终态、活动事件和计时；输出段、观察与可选曲线状态由各自协调器持有，跨连接
    不共享。
    """

    def __init__(
        self,
        *,
        session_state,
        turn_identity_map,
        runtime_state,
        motion_plan_service,
        material_composer: MaterialMotionComposer,
        media_service,
        chat_buffer,
        speaker_name: str,
        convert_message: Callable[[dict[str, Any]], Any],
        build_message_object: Callable[..., Any],
        handle_frontend_system: Callable[[Any], Awaitable[None]],
        refresh_runtime_settings: Callable[[], None],
        send_current_model_and_conf: Callable[[], Awaitable[None]],
        send_json: Callable[[dict[str, Any]], Awaitable[bool]],
        output_port: AvatarOutputPort | None = None,
        build_platform_event: Callable[[Any], Any],
        resolve_pre_action_persona_prompt: Callable[[], Awaitable[str]],
        commit_event: Callable[[Any], None],
        create_vad_engine: Callable[[], Any],
    ) -> None:
        self.session_state = session_state
        self.turn_identity_map = turn_identity_map
        self.runtime_state = runtime_state
        self.motion_plan_service = motion_plan_service
        self.media_service = media_service
        self.chat_buffer = chat_buffer
        self.speaker_name = speaker_name
        self._convert_message = convert_message
        self._build_message_object = build_message_object
        self._handle_frontend_system = handle_frontend_system
        self._refresh_runtime_settings = refresh_runtime_settings
        self._send_current_model_and_conf = send_current_model_and_conf
        self._send_json = send_json
        self._output_port = output_port
        self._interaction_orchestrator: InteractionOrchestrator | None = None
        self._build_platform_event = build_platform_event
        self._commit_event = commit_event
        self._create_vad_engine = create_vad_engine
        self._active_speech_capture_turns: set[str] = set()
        self._pre_action_input_id: str | None = None
        self.pre_action = PreActionRuntime(
            runtime_state=self.runtime_state,
            motion_plan_service=self.motion_plan_service,
            send_json=self._send_json,
            resolve_persona_prompt=resolve_pre_action_persona_prompt,
        )
        self._passive_behavior_interrupt_handler: (
            Callable[[], Awaitable[None]] | None
        ) = None
        self._feature_input_context_provider: (
            Callable[[str, str], Awaitable[list[str]]] | None
        ) = None
        self._feature_input_context_acknowledger: (
            Callable[[str], Awaitable[None]] | None
        ) = None
        self._feature_input_context_rollback: (
            Callable[[str], Awaitable[None]] | None
        ) = None
        self.speech_ingress = SpeechIngressService(
            media_service=self.media_service,
            runtime_state=self.runtime_state,
            create_vad_engine=self._create_vad_engine,
            send_json=self._send_json,
            build_message_object=self._build_message_object,
            on_vad_speech_started=self._handle_vad_speech_started,
            on_vad_speech_ended=self._handle_vad_speech_ended,
            on_capture_abandoned=self._handle_capture_abandoned,
            on_valid_transcription=self._handle_pre_action_text,
        )

        self._turn_lock = asyncio.Lock()
        self._feature_message_queue: deque[tuple[str, float, int, Callable[[], bool]]] = deque()
        self._feature_message_drain_task: asyncio.Task[None] | None = None
        self._feature_message_is_connected: Callable[[], bool] | None = None
        self._feature_message_can_admit: Callable[[], bool] | None = None
        self.motion_observations = MotionObservationRecorder(
            runtime_state=self.runtime_state,
            session_state=self.session_state,
            chat_buffer=self.chat_buffer,
        )
        self.performance_curves = PerformanceCurveCoordinator(
            runtime=self.runtime_state.performance_curve_runtime,
            is_enabled=lambda: self.runtime_state.enable_performance_curve,
            observations=self.motion_observations,
        )
        self._active_vad_turn_by_capture_turn: dict[str, str] = {}
        self._preparing_inputs: set[str] = set()
        self.observation_window = ConversationObservationWindow(
            lambda: bool(
                self._active_speech_capture_turns
                or self._events_by_turn_id
                or self._turn_timings
                or self._preparing_inputs
                or self._turn_lock.locked()
            )
        )
        self.output_segments = OutputSegmentCoordinator(
            runtime_state=self.runtime_state,
            motion_plan_service=self.motion_plan_service,
            material_composer=material_composer,
            media_service=self.media_service,
            chat_buffer=self.chat_buffer,
            speaker_name=self.speaker_name,
            send_json=self._send_json,
            output_port=self._output_port,
            interaction_orchestrator=self._interaction_orchestrator,
            performance_curves=self.performance_curves,
            observations=self.motion_observations,
            is_turn_terminal=lambda turn_id: turn_id in self._turn_terminal_results,
            finish_turn=self._finish_turn,
            mark_turn_timing=self._mark_turn_timing,
        )

    def attach_interaction_orchestrator(
        self,
        orchestrator: InteractionOrchestrator,
    ) -> None:
        """Attach the sole owner of Turn lifecycle state."""

        self._interaction_orchestrator = orchestrator
        self.output_segments.set_interaction_orchestrator(orchestrator)
        orchestrator.attach_turn_lifecycle(
            cleanup_terminal_turn=self._cleanup_after_terminal,
            mark_event_stop_requested=self._mark_event_stop_requested,
            control_sender=self._send_control_event,
        )

    def configure_feature_message_delivery(
        self,
        *,
        is_connected: Callable[[], bool],
        can_admit: Callable[[], bool],
    ) -> None:
        self._feature_message_is_connected = is_connected
        self._feature_message_can_admit = can_admit

    async def send_feature_message(
        self,
        text: str,
        ttl_seconds: float,
        priority: int,
        current: Callable[[], bool],
    ) -> bool:
        content = str(text or "").strip()
        if (
            not content
            or len(content) > _FEATURE_MESSAGE_TEXT_LIMIT
            or isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, int | float)
            or not isfinite(ttl_seconds)
            or ttl_seconds <= 0
        ):
            return False
        is_connected = self._feature_message_is_connected
        if is_connected is None or not is_connected():
            return False
        self._prune_expired_feature_messages()
        if len(self._feature_message_queue) >= _FEATURE_MESSAGE_QUEUE_LIMIT:
            logger.warning(
                "Feature message queue full; dropping message: client_uid=%s limit=%s",
                self.session_state.client_uid,
                _FEATURE_MESSAGE_QUEUE_LIMIT,
            )
            return False
        expires_at = monotonic() + min(
            float(ttl_seconds),
            _FEATURE_MESSAGE_TTL_LIMIT_SECONDS,
        )
        queue = self._feature_message_queue
        # Never overtake an item already being admitted under the turn lock.
        draining = self._feature_message_drain_task
        first = int(bool(draining and not draining.done() and queue))
        index = next((i for i, item in enumerate(queue) if i >= first and item[2] < priority), len(queue))
        queue.insert(index, (content, expires_at, priority, current))
        self._schedule_feature_message_drain()
        return True

    def _prune_expired_feature_messages(self) -> None:
        task = self._feature_message_drain_task
        if task is not None and not task.done():
            return
        now = monotonic()
        self._feature_message_queue = deque(
            item for item in self._feature_message_queue if item[1] > now and item[3]()
        )

    def _schedule_feature_message_drain(self) -> None:
        if not self._feature_message_queue:
            return
        task = self._feature_message_drain_task
        if task is not None and not task.done():
            return
        task = asyncio.create_task(
            self._drain_feature_message_queue(),
            name="ag99live-feature-message-drain",
        )
        self._feature_message_drain_task = task
        task.add_done_callback(self._feature_message_drain_finished)

    def _feature_message_drain_finished(
        self,
        task: asyncio.Task[None],
    ) -> None:
        if self._feature_message_drain_task is task:
            self._feature_message_drain_task = None
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "Feature message queue drain failed: client_uid=%s",
                self.session_state.client_uid,
                exc_info=(type(error), error, error.__traceback__),
            )
            return
        is_connected = self._feature_message_is_connected
        can_admit = self._feature_message_can_admit
        if not self._feature_message_queue or is_connected is None or can_admit is None:
            return
        try:
            should_resume = is_connected() and can_admit()
        except Exception:  # noqa: BLE001 - Keep callback failures inside queue lifecycle.
            logger.exception(
                "Feature message queue readiness check failed: client_uid=%s",
                self.session_state.client_uid,
            )
            return
        if should_resume:
            self._schedule_feature_message_drain()

    async def _drain_feature_message_queue(self) -> None:
        is_connected = self._feature_message_is_connected
        can_admit = self._feature_message_can_admit
        if is_connected is None or can_admit is None:
            return
        while self._feature_message_queue:
            text, expires_at, _, current = self._feature_message_queue[0]
            if expires_at <= monotonic() or not current():
                self._feature_message_queue.popleft()
                continue
            if not is_connected() or not can_admit():
                return
            try:
                message_obj = self._build_message_object(
                    text=text,
                    raw_message={},
                )
                admitted = await self._commit_inbound_message(
                    message_obj,
                    turn_id=f"feature:{uuid4().hex}",
                    can_admit=lambda guard=current: guard() and can_admit(),
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - Drop one failed item and keep FIFO moving.
                self._feature_message_queue.popleft()
                logger.exception(
                    "Feature message admission failed: client_uid=%s",
                    self.session_state.client_uid,
                )
                continue
            if not admitted:
                return
            self._feature_message_queue.popleft()
            return

    def _require_interaction_orchestrator(self) -> InteractionOrchestrator:
        owner = self._interaction_orchestrator
        if owner is None:
            raise RuntimeError("turn_coordinator_interaction_orchestrator_missing")
        return owner

    @property
    def _turn_timings(self) -> dict[str, dict[str, Any]]:
        return self._require_interaction_orchestrator().turn_timings

    @property
    def _events_by_turn_id(self) -> dict[str, Any]:
        return self._require_interaction_orchestrator().active_events

    @property
    def _turn_terminal_results(
        self,
    ) -> dict[str, tuple[bool, str | None] | None]:
        return self._require_interaction_orchestrator().terminal_results

    @property
    def _turn_terminal_waiters(
        self,
    ) -> dict[str, list[asyncio.Future[tuple[bool, str | None]]]]:
        return self._require_interaction_orchestrator().terminal_waiters

    @property
    def _terminating_turn_ids(self) -> set[str]:
        return self._require_interaction_orchestrator().terminating_turn_ids

    @staticmethod
    def _mark_event_stop_requested(event: Any) -> None:
        resolve_adapter_event_context(event).set_agent_stop_requested(event)

    async def _send_control_event(self, event: ControlEvent) -> bool:
        return await self._send_json(
            build_message_envelope(
                event.type,
                source=SOURCE_ADAPTER,
                turn_id=event.turn_id,
                payload=dict(event.payload),
            )
        )

    async def _cleanup_after_terminal(
        self,
        turn_id: str,
        event: Any | None,
    ) -> None:
        """Release AstrBot/runtime-owned resources after neutral terminal commit."""

        terminal_result = self._turn_terminal_results[turn_id]
        self.observation_window.note_output_finished(turn_id, terminal_result)
        retire = getattr(event, "retire_segment_presentations", None)
        if callable(retire):
            retire(interrupted=not terminal_result[0])
        self._prune_turn_terminal_results()
        self.turn_identity_map.clear_frontend_turn(turn_id)
        if self.session_state.current_turn_id == turn_id:
            self.session_state.reset_to_idle()
        self.output_segments.clear_turn(turn_id)
        try:
            self.performance_curves.cancel_turn(turn_id)
        except Exception:  # noqa: BLE001 - optional cleanup cannot reopen a terminal turn.
            logger.exception(
                "Failed to cancel performance curve after Turn termination: turn_id=%s",
                turn_id,
            )
        self._clear_active_vad_turn(turn_id)
        self._turn_timings.pop(turn_id, None)
        motion_work_turn_id = _resolve_motion_work_turn_id(event, turn_id)
        self.runtime_state.persona_sessions.clear_turn(
            PersonaTurnIdentity(motion_work_turn_id)
        )
        self._schedule_feature_message_drain()

    async def submit_provider_message(self, request: ConversationInput) -> None:
        """Submit a neutral ConversationProvider message through the current path.

        This is the first text vertical slice. It builds the same normalized
        ``input.text`` envelope used by the desktop client, then reuses the
        existing message conversion, Turn admission, AstrBot event creation,
        and output aggregation path. No alternate output or protocol path is
        introduced.
        """

        metadata = request.metadata
        images = metadata.get("images", []) if isinstance(metadata, Mapping) else []
        if not isinstance(images, list):
            raise ValueError("conversation_provider_images_invalid")
        raw_message = build_message_envelope(
            TYPE_INPUT_TEXT,
            source=SOURCE_FRONTEND,
            turn_id=request.turn_id,
            message_id=request.message_id,
            payload={"text": request.text, "images": list(images)},
        )
        message_obj = self._convert_message(raw_message)
        await self._commit_inbound_message(message_obj, turn_id=request.turn_id)

    def _frontend_message_handlers(self) -> FrontendMessageHandlers:
        """Bind AstrBot-specific operations to the neutral message dispatcher."""

        return FrontendMessageHandlers(
            require_turn_id=self._require_interactive_turn_id,
            handle_system=self._dispatch_system_message,
            handle_audio_credit=self._dispatch_audio_credit,
            handle_playback_finished=self._dispatch_playback_finished,
            handle_interrupt=self._dispatch_interrupt,
            handle_audio_start=self._dispatch_audio_start,
            handle_audio_seal=self._dispatch_audio_seal,
            handle_audio_end=self._dispatch_audio_end,
            handle_text=self._dispatch_text,
            handle_unhandled=self._dispatch_unhandled,
            handle_error=self._dispatch_error,
            handle_finally=self._dispatch_finally,
        )

    async def _dispatch_system_message(self, message: Any) -> None:
        if message.type == "system.segment_presented":
            if message.turn_id and message.turn_id == self.session_state.current_turn_id:
                self.observation_window.note_presentation(message.turn_id, message.payload["kind"])
                observe = getattr(self._events_by_turn_id.get(message.turn_id), "segment_presented", None)
                if callable(observe):
                    observe(message.payload["segment_id"])
            return
        await self._handle_frontend_system(message)

    def _dispatch_audio_credit(
        self,
        turn_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        self.output_segments.release_audio_credit(
            turn_id=turn_id,
            payload=payload,
        )

    async def _dispatch_playback_finished(
        self,
        turn_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        success_raw = payload.get("success", True)
        success = success_raw if isinstance(success_raw, bool) else True
        reason_raw = payload.get("reason")
        reason = (
            reason_raw.strip()
            if isinstance(reason_raw, str) and reason_raw.strip()
            else None
        )
        await self.finalize_turn(turn_id=turn_id, success=success, reason=reason)

    async def _dispatch_interrupt(self, turn_id: str) -> None:
        await self._handle_interrupt_signal(turn_id)

    async def _dispatch_audio_start(self, message: Any, turn_id: str) -> None:
        self._active_vad_turn_by_capture_turn.pop(turn_id, None)
        self._active_speech_capture_turns.discard(turn_id)
        is_ptt = message.payload.get("capture_mode", "ptt") == "ptt"
        if is_ptt:
            self.observation_window.note_input()
            self._preparing_inputs.add(turn_id)
        await self.speech_ingress.handle_audio_stream_start(message)
        self._pre_action_input_id = turn_id
        await self.pre_action.begin(turn_id)
        if is_ptt:
            self._active_speech_capture_turns.add(turn_id)
            async with self._turn_lock:
                await self._interrupt_passive_work()

    async def _dispatch_audio_seal(self, message: Any) -> None:
        await self.speech_ingress.handle_audio_stream_seal(message)

    async def _dispatch_audio_end(self, message: Any, turn_id: str) -> None:
        message_obj = None
        try:
            message_obj = await self.speech_ingress.handle_audio_stream_end(message)
            if message_obj is not None:
                await self._commit_inbound_message(message_obj, turn_id=turn_id)
        finally:
            if message_obj is None:
                await self.pre_action.cancel(turn_id)
            self._active_vad_turn_by_capture_turn.pop(turn_id, None)
            self._active_speech_capture_turns.discard(turn_id)

    async def _dispatch_text(self, message: Any, turn_id: str) -> None:
        self.observation_window.note_input()
        self._preparing_inputs.add(turn_id)
        message_obj = self._convert_message(message.raw)
        self._pre_action_input_id = turn_id
        await self.pre_action.begin(turn_id)
        self.pre_action.trigger(message_obj.message_str, turn_id)
        await self._commit_inbound_message(message_obj, turn_id=turn_id)

    async def _dispatch_unhandled(self, message_type: str, turn_id: str) -> None:
        message = f"Unhandled message type: {message_type}"
        await self._require_interaction_orchestrator().publish_protocol_error(
            turn_id=turn_id,
            code="unhandled_message_type",
            message=message,
        )

    async def _dispatch_error(self, turn_id: str, message: Any) -> None:
        await self.pre_action.cancel(turn_id)
        logger.exception(
            "Inbound turn message failed: type=%s turn_id=%s",
            message.type,
            turn_id,
        )

    def _dispatch_finally(self, message: Any, turn_id: str) -> None:
        if message.type in {TYPE_INPUT_TEXT, TYPE_INPUT_AUDIO_STREAM_START}:
            self._preparing_inputs.discard(turn_id)
        self._schedule_feature_message_drain()

    async def handle_msg(self, raw_message: dict[str, Any]) -> None:
        """入站文本协议消息的顶层路由。

        先经 parse_inbound_message 做协议校验，再按 message.type 分发到各个处理分支
        （详见模块 docstring 的入站表）。未识别类型回一条 control.error。
        system.* 与 engine preview 入口不要求 turn_id；其余交互类消息要求 turn_id 非空。
        """
        await self._require_interaction_orchestrator().route_frontend_message(
            raw_message,
            self._frontend_message_handlers(),
        )

    def reset_turn_tracking(self) -> None:
        """Stop active AstrBot events before discarding connection-scoped state."""
        self._feature_message_queue.clear()
        drain_task = self._feature_message_drain_task
        self._feature_message_drain_task = None
        if drain_task is not None and not drain_task.done():
            drain_task.cancel()
        self.observation_window.reset()
        self._preparing_inputs.clear()
        self.pre_action.reset()
        self._pre_action_input_id = None
        cleanup_failures: list[str] = []
        orchestrator = self._require_interaction_orchestrator()
        tracked_turn_ids = set(self._turn_timings)
        tracked_turn_ids.update(self.output_segments.tracked_turn_ids())
        tracked_turn_ids.update(self._turn_terminal_results)
        tracked_turn_ids.update(self._events_by_turn_id)
        try:
            cleanup_failures.extend(orchestrator.reset_active_events())
            cleanup_failures.extend(
                self.performance_curves.cancel_turns(tracked_turn_ids)
            )
        finally:
            self.output_segments.reset()
            orchestrator.clear_lifecycle_state()
            self._active_vad_turn_by_capture_turn.clear()
            self._active_speech_capture_turns.clear()
            self.motion_observations.reset()
            persona_sessions = getattr(self.runtime_state, "persona_sessions", None)
            reset_persona_sessions = getattr(persona_sessions, "reset", None)
            if callable(reset_persona_sessions):
                reset_persona_sessions()

        if cleanup_failures:
            raise RuntimeError(
                "turn_tracking_cleanup_incomplete:" + ",".join(cleanup_failures)
            )

    async def handle_binary_msg(self, raw_message: bytes) -> None:
        """WebSocket 二进制帧入口：解析 AG99 麦克风音频帧并交给语音入口。

        二进制路径只用于麦克风采集的 PCM16LE chunk（见 protocol/binary_audio.py）。
        持续收音的根 turn_id 只标识采集会话；每个 VAD 语音段必须使用
        SpeechIngressService 生成的 `:vad:N` 子轮次，避免多个用户输入重用同一
        播放会话身份。
        """
        frame = parse_binary_audio_frame(raw_message)
        message_obj = await self.speech_ingress.handle_audio_stream_binary_chunk(frame)
        if message_obj is not None:
            capture_turn_id = self._require_turn_id_value(frame.turn_id)
            turn_id = self._require_vad_child_turn_id(
                message_obj,
                capture_turn_id=capture_turn_id,
            )
            try:
                await self._commit_inbound_message(message_obj, turn_id=turn_id)
            finally:
                self._active_speech_capture_turns.discard(capture_turn_id)
            self._active_vad_turn_by_capture_turn[capture_turn_id] = turn_id

    async def open_incremental_output(
        self,
        *,
        turn_id: str,
        core_turn_id: str,
        persona_result_id: str,
        send_payload: SendPayload,
    ) -> IncrementalOutputSession:
        return await self._require_interaction_orchestrator().open_incremental_output(
            turn_id=turn_id,
            core_turn_id=core_turn_id,
            persona_result_id=persona_result_id,
            send_payload=send_payload,
            require_turn_active=lambda: self.require_incremental_turn_active(
                turn_id=turn_id,
                core_turn_id=core_turn_id,
            ),
        )

    def require_incremental_turn_active(
        self,
        *,
        turn_id: str,
        core_turn_id: str,
    ) -> None:
        if (
            turn_id in self._turn_terminal_results
            or turn_id in self._terminating_turn_ids
            or self.turn_identity_map.resolve_astrbot_turn(turn_id) != core_turn_id
        ):
            raise RuntimeError("incremental_output_turn_binding_invalid")

    async def discard_incremental_output(
        self, *, turn_id: str, persona_result_id: str
    ) -> bool:
        """Release an admitted writer that has not produced a segment."""
        return await self._require_interaction_orchestrator().discard_incremental_output(
            turn_id=turn_id,
            persona_result_id=persona_result_id,
        )

    async def emit_message_chain(
        self,
        message_chain,
        turn_id: str,
        unified_msg_origin: str | None = None,
        raw_reply_text_override: str | None = None,
        platform_extras: dict[str, Any] | None = None,
    ) -> None:
        """Forward AstrBot's output callback to the segment owner."""
        await self._require_interaction_orchestrator().emit_message_chain(
            message_chain,
            turn_id=turn_id,
            unified_msg_origin=unified_msg_origin,
            raw_reply_text_override=raw_reply_text_override,
            platform_extras=platform_extras,
        )

    async def begin_proactive_output_turn(
        self, *, turn_id: str | None = None, event: Any | None = None,
        can_present: Callable[[], bool] | None = None,
    ) -> str:
        """Create and announce a frontend turn for an AstrBot proactive send."""
        core_id = self._require_turn_id_value(turn_id) if event is not None else turn_id
        async with self._turn_lock:
            if can_present is not None and not can_present():
                raise RuntimeError("proactive_output_target_busy")
            if event is not None and event.session_id != self.session_state.client_uid:
                raise RuntimeError("presentation_session_mismatch")
            if core_id and (
                self.session_state.current_turn_id or self.has_active_speech_input
            ):
                raise RuntimeError("proactive_output_target_busy")
            delivery_id = await self._begin_proactive_output_turn_locked(
                "proactive", turn_id=core_id
            )
            if event is not None and core_id is not None:
                self.turn_identity_map.bind_astrbot_turn(
                    frontend_turn_id=delivery_id, astrbot_turn_id=core_id,
                )
                resolve_adapter_event_context(event).set_turn_identity(
                    event, core_turn_id=core_id, delivery_turn_id=delivery_id,
                )
                self._require_interaction_orchestrator().register_active_event(
                    delivery_id,
                    event,
                )
            return delivery_id

    @property
    def has_active_speech_input(self) -> bool:
        return bool(self._active_speech_capture_turns)

    @property
    def has_pending_user_input(self) -> bool:
        return bool(self._preparing_inputs or self._active_speech_capture_turns)

    def set_passive_behavior_interrupt_handler(
        self,
        handler: Callable[[], Awaitable[None]] | None,
    ) -> None:
        self._passive_behavior_interrupt_handler = handler

    def set_feature_input_context_provider(
        self,
        provider: Callable[[str, str], Awaitable[list[str]]] | None,
    ) -> None:
        self._feature_input_context_provider = provider

    def set_feature_input_context_settlers(
        self,
        *,
        acknowledge: Callable[[str], Awaitable[None]] | None,
        rollback: Callable[[str], Awaitable[None]] | None,
    ) -> None:
        self._feature_input_context_acknowledger = acknowledge
        self._feature_input_context_rollback = rollback

    async def _acknowledge_feature_input_context(self, turn_id: str) -> None:
        handler = self._feature_input_context_acknowledger
        if handler is not None:
            await handler(turn_id)

    async def _rollback_feature_input_context(self, turn_id: str) -> None:
        handler = self._feature_input_context_rollback
        if handler is not None:
            await handler(turn_id)

    async def _begin_proactive_output_turn_locked(
        self, prefix: str, *, turn_id: str | None = None
    ) -> str:
        turn_id = turn_id or f"{prefix}:{uuid4().hex}"
        orchestrator = self._require_interaction_orchestrator()
        current_turn_id = self.session_state.begin_turn("", turn_id=turn_id)
        self.turn_identity_map.register_frontend_turn(current_turn_id)
        orchestrator.admit_turn(current_turn_id, "")
        self._begin_turn_timing(current_turn_id, "")
        try:
            await orchestrator.publish_turn_started(current_turn_id)
            sent = True
        except asyncio.CancelledError:
            self.turn_identity_map.clear_frontend_turn(current_turn_id)
            self._turn_timings.pop(current_turn_id, None)
            orchestrator.discard_turn(current_turn_id)
            if self.session_state.current_turn_id == current_turn_id:
                self.session_state.reset_to_idle()
            raise
        except Exception as exc:
            sent = False
            logger.debug(
                "Proactive turn start publication failed: turn_id=%s error=%s",
                current_turn_id,
                exc,
            )
        if sent:
            return current_turn_id

        self.turn_identity_map.clear_frontend_turn(current_turn_id)
        self._turn_timings.pop(current_turn_id, None)
        orchestrator.discard_turn(current_turn_id)
        if self.session_state.current_turn_id == current_turn_id:
            self.session_state.reset_to_idle()
        raise RuntimeError(f"turn_started_send_failed:{current_turn_id}")

    async def fail_proactive_output_turn(self, *, turn_id: str, reason: str) -> None:
        """Publish a failed proactive turn and discard its connection-owned state."""
        await self._finish_turn(
            turn_id=turn_id,
            success=False,
            reason=reason,
        )

    async def close_turn_output_queue(
        self, *, turn_id: str, failure_reason: str | None = None
    ) -> None:
        """Forward output closure to the segment owner."""
        await self._require_interaction_orchestrator().close_turn_output_queue(
            turn_id=turn_id,
            failure_reason=failure_reason,
        )

    async def finalize_output_segment(
        self,
        *,
        turn_id: str,
        message_id: str,
    ) -> None:
        """Forward one completed logical output to the segment owner."""
        orchestrator = self._require_interaction_orchestrator()
        await orchestrator.finalize_output_segment(
            turn_id=turn_id,
            message_id=message_id,
        )
        await orchestrator.publish_conversation_event(
            ConversationEvent(
                kind=ConversationEventKind.SEGMENT_BOUNDARY,
                turn_id=turn_id,
                provider_event_id=f"segment-boundary:{message_id}",
                boundary=SegmentBoundary(
                    provider_boundary_id=message_id,
                    reason="output_segment_finalized",
                ),
                metadata={"message_id": message_id},
            )
        )

    def has_pending_persona_segment(self, *, turn_id: str, message_id: str) -> bool:
        """Return whether a physical output segment already carries Persona metadata."""
        return self._require_interaction_orchestrator().has_pending_persona_segment(
            turn_id=turn_id,
            message_id=message_id,
        )

    async def finalize_turn(
        self,
        *,
        turn_id: str | None,
        success: bool = True,
        reason: str | None = None,
    ) -> None:
        """收到 control.playback_finished 后收口本轮。

        播放完成信号按自身 turn_id 收口，不依赖最新输入轮次。这样 AstrBot 队列可以
        继续接收后续输入，而较早轮次仍能独立完成前端播放生命周期。
        """
        resolved_turn_id = self._normalize_optional_turn_value(turn_id)
        if not resolved_turn_id:
            raise ValueError("playback_finished_turn_id_missing")

        await self.output_segments.require_playback_queue_closed(resolved_turn_id)

        output_failure = self.output_segments.output_failure_reason(resolved_turn_id)
        if output_failure:
            success = False
            reason = output_failure

        self._mark_turn_timing(resolved_turn_id, "playback_completed_at")
        playback_ms = self._elapsed_ms(
            resolved_turn_id,
            "audio_payload_sent_at",
            "playback_completed_at",
        )
        total_ms = self._elapsed_ms(
            resolved_turn_id,
            "received_at",
            "playback_completed_at",
        )
        await self._finish_turn(
            turn_id=resolved_turn_id,
            success=success,
            reason=reason,
        )
        logger.debug(
            "Turn timing playback: turn_id=%s playback_ms=%.1f total_ms=%.1f success=%s reason=%s",
            resolved_turn_id,
            playback_ms,
            total_ms,
            success,
            reason or "",
        )

    async def wait_for_turn_finished(
        self,
        *,
        turn_id: str,
        timeout_seconds: float,
    ) -> tuple[bool, str | None]:
        """Wait for the frontend's terminal result after playback settles."""

        return await self._require_interaction_orchestrator().wait_for_turn_finished(
            turn_id=turn_id,
            timeout_seconds=timeout_seconds,
        )

    @staticmethod
    def _is_user_context_input(message_obj: Any, turn_id: str) -> bool:
        if str(turn_id or "").startswith("feature:"):
            return False
        raw_message = getattr(message_obj, "raw_message", None)
        if not isinstance(raw_message, Mapping):
            return False
        message_type = str(raw_message.get("type") or "")
        if message_type == TYPE_INPUT_TEXT:
            return bool(str(getattr(message_obj, "message_str", "") or "").strip())
        if message_type.startswith("input.audio_stream_"):
            return bool(str(getattr(message_obj, "message_str", "") or "").strip())
        return False

    async def _commit_inbound_message(
        self,
        message_obj,
        *,
        turn_id: str | None = None,
        event: Any | None = None,
        commit_event: Callable[[Any], None] | None = None,
        can_admit: Callable[[], bool] | None = None,
    ) -> bool:
        if can_admit is None:
            self.observation_window.note_input()
        async with self._turn_lock:
            if can_admit is not None and not can_admit():
                return False
            normalized_turn_id = self._require_turn_id_value(turn_id)
            await self._interrupt_passive_work()
            if can_admit is None:
                await self._abort_active_frontend_turn_before_new_input(
                    next_turn_id=normalized_turn_id,
                )
            else:
                # Passive cleanup can yield. Recheck before reserving playback.
                if not can_admit():
                    return False
                self.observation_window.note_input()
            backend_turn_id = self._resolve_backend_turn_id(
                message_obj,
                frontend_turn_id=normalized_turn_id,
            )
            turn_identity_map = self.turn_identity_map
            turn_identity_map.register_bound_turn(
                frontend_turn_id=normalized_turn_id,
                backend_turn_id=backend_turn_id,
            )
            try:
                await self._require_interaction_orchestrator().publish_turn_started(
                    normalized_turn_id
                )
                sent = True
            except Exception as exc:
                turn_identity_map.clear_frontend_turn(normalized_turn_id)
                raise RuntimeError(
                    f"turn_started_send_failed:{normalized_turn_id}"
                ) from exc
            if not sent:
                turn_identity_map.clear_frontend_turn(normalized_turn_id)
                raise RuntimeError(f"turn_started_send_failed:{normalized_turn_id}")

            current_turn_id = normalized_turn_id
            try:
                current_turn_id = self.session_state.begin_turn(
                    message_obj.message_str,
                    turn_id=normalized_turn_id,
                )
                orchestrator = self._require_interaction_orchestrator()
                orchestrator.admit_turn(current_turn_id, message_obj.message_str)
                self._begin_turn_timing(current_turn_id, message_obj.message_str)
                await self._emit_image_input_diagnostics(
                    message_obj,
                    turn_id=current_turn_id,
                )

                if event is None:
                    event = self._build_platform_event(message_obj)
                set_extra = getattr(event, "set_extra", None)
                if callable(set_extra):
                    event_context = resolve_adapter_event_context(event)
                    existing_core_id = event_context.core_turn_id
                    if existing_core_id and existing_core_id != backend_turn_id:
                        raise RuntimeError("input_event_turn_identity_conflict")
                    # Core's PlatformTurnContextFactory explicitly adopts this
                    # server-created input identity. The map and admitted Turn
                    # must not independently mint different IDs for one input.
                    event_context.set_turn_identity(
                        event,
                        core_turn_id=backend_turn_id,
                        delivery_turn_id=current_turn_id,
                    )
                    set_extra("enable_streaming", False)
                    logger.debug(
                        "DIAG input.turn_bound: frontend_turn_id=%s core_turn_id=%s",
                        current_turn_id,
                        backend_turn_id,
                    )
                if callable(set_extra) and self._is_user_context_input(
                    message_obj,
                    normalized_turn_id,
                ):
                    provider = self._feature_input_context_provider
                    if provider is not None:
                        try:
                            prompt_messages = await provider(
                                message_obj.message_str,
                                current_turn_id,
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            logger.exception(
                                "Feature input context collection failed: turn_id=%s",
                                current_turn_id,
                            )
                            prompt_messages = []
                        if prompt_messages:
                            set_extra(
                                FEATURE_PROMPT_MESSAGES_EXTRA_KEY,
                                prompt_messages,
                            )
                orchestrator.register_active_event(current_turn_id, event)
                submit_event = (
                    commit_event if commit_event is not None else self._commit_event
                )
                submit_event(event)
                await self._acknowledge_feature_input_context(current_turn_id)
                await orchestrator.publish_conversation_event(
                    ConversationEvent(
                        kind=ConversationEventKind.TURN_STARTED,
                        turn_id=current_turn_id,
                        provider_event_id=f"turn-started:{current_turn_id}",
                        metadata={
                            "frontend_turn_id": normalized_turn_id,
                            "backend_turn_id": backend_turn_id,
                        },
                    )
                )
            except asyncio.CancelledError:
                await self._rollback_feature_input_context(current_turn_id)
                self._require_interaction_orchestrator().remove_active_event(
                    current_turn_id
                )
                await self._finish_turn(
                    turn_id=current_turn_id,
                    success=False,
                    reason="event_commit_cancelled",
                )
                raise
            except Exception:
                await self._rollback_feature_input_context(current_turn_id)
                self._require_interaction_orchestrator().remove_active_event(
                    current_turn_id
                )
                await self._finish_turn(
                    turn_id=current_turn_id,
                    success=False,
                    reason="event_commit_failed",
                )
                raise
            self.chat_buffer.add("user", message_obj.message_str)
            self.motion_observations.record_motion_lab_raw_event(
                event_type="turn.input_received",
                turn_id=current_turn_id,
                frontend_turn_id=normalized_turn_id,
                message_id=getattr(message_obj, "message_id", None),
                source_route="input.text",
                phase="input",
                user_text=message_obj.message_str,
                raw={
                    "backend_turn_id": backend_turn_id,
                    "frontend_turn_id": normalized_turn_id,
                    "message_str": message_obj.message_str,
                    "raw_message": getattr(message_obj, "raw_message", None),
                    "chat_context": self.motion_observations.motion_lab_chat_context(),
                },
            )
            self._mark_turn_timing(current_turn_id, "event_committed_at")
            logger.debug(
                "Turn timing start: turn=%s text_len=%d turn_id=%s",
                self._current_turn_index(),
                len(message_obj.message_str or ""),
                current_turn_id,
            )
            return True

    async def _abort_active_frontend_turn_before_new_input(
        self,
        *,
        next_turn_id: str,
    ) -> None:
        """End an older visible turn before announcing a replacement turn.

        This is intentionally an adapter-side lifecycle transition.  It keeps
        the client from observing two active playback queues while Core later
        cancels the superseded execution through Personal Runtime.
        """
        active_turn_id = self.session_state.current_turn_id
        if not active_turn_id or active_turn_id == next_turn_id:
            return
        await self.abort_turn_from_backend(
            turn_id=active_turn_id,
            reason="superseded_by_new_user_input",
        )

    async def _emit_image_input_diagnostics(
        self,
        message_obj,
        *,
        turn_id: str,
    ) -> None:
        await emit_image_input_diagnostics(
            message_obj=message_obj,
            client_uid=self.session_state.client_uid,
            current_turn_id=turn_id,
            send_json=self._send_json,
        )

    async def _handle_interrupt_signal(self, turn_id: str | None) -> None:
        resolved_turn_id = self._normalize_optional_turn_value(turn_id)
        if not resolved_turn_id:
            raise ValueError("interrupt_turn_id_missing")

        input_only = (
            (
                resolved_turn_id.startswith("input:")
                or self.pre_action.turn_id == resolved_turn_id
                or resolved_turn_id in self._active_speech_capture_turns
            )
            and resolved_turn_id not in self._events_by_turn_id
            and self.session_state.current_turn_id != resolved_turn_id
        )
        await self.speech_ingress.handle_audio_stream_interrupt(
            turn_id=resolved_turn_id
        )
        await self._handle_capture_abandoned(resolved_turn_id)
        if input_only:
            return
        stopped_count = await self.abort_turn_from_backend(
            turn_id=resolved_turn_id,
            reason="interrupted",
        )
        logger.info(
            "Processed control.interrupt for turn_id=%s stopped_events=%s",
            resolved_turn_id,
            stopped_count,
        )

    async def abort_turn_from_backend(self, *, turn_id: str, reason: str) -> int:
        """Terminate a frontend turn after AstrBot accepts a superseding input.

        The normal inbound ``control.interrupt`` path and Core-side
        preemption must publish the same client protocol facts. Otherwise an
        old playback queue remains open while the next AstrBot turn begins.
        """
        resolved_turn_id = self._require_turn_id_value(turn_id)
        normalized_reason = str(reason or "").strip() or "interrupted"
        await self.pre_action.cancel(resolved_turn_id)
        return await self._require_interaction_orchestrator().abort_turn(
            turn_id=resolved_turn_id,
            reason=normalized_reason,
        )

    async def _finish_turn(
        self,
        *,
        turn_id: str,
        success: bool,
        reason: str | None,
    ) -> None:
        resolved_turn_id = self._require_turn_id_value(turn_id)
        normalized_reason = str(reason or "").strip() or None
        await self._require_interaction_orchestrator().finish_turn(
            turn_id=resolved_turn_id,
            success=success,
            reason=normalized_reason,
        )

    def _cancel_turn_owned_motion_task(
        self,
        event: Any,
        *,
        turn_id: str,
        reason: str,
    ) -> None:
        """Cancel motion work owned by a turn before its event is discarded.

        Persona-hook motion work is tracked in RuntimeState because AstrBot
        isolates hook-local event extras from later output contributors.
        """
        motion_work_turn_id = _resolve_motion_work_turn_id(event, turn_id)
        session = self.runtime_state.persona_sessions.get_session(
            PersonaTurnIdentity(motion_work_turn_id)
        )
        tasks = tuple(session.tasks) if session is not None else ()
        self.runtime_state.persona_sessions.clear_turn(
            PersonaTurnIdentity(motion_work_turn_id)
        )
        for task in tasks:
            if task.done():
                continue
            logger.info(
                "WIRING independent_motion.task_cancelled turn_id=%s "
                "reason=%s task_name=%s",
                turn_id,
                reason,
                task.get_name(),
            )

    def _prune_turn_terminal_results(self) -> None:
        self._require_interaction_orchestrator().prune_terminal_results()

    async def _handle_vad_speech_started(self, capture_turn_id: str) -> None:
        self.observation_window.note_input()
        normalized_capture_turn_id = self._require_turn_id_value(capture_turn_id)
        self._active_speech_capture_turns.add(normalized_capture_turn_id)
        active_turn_id = self.session_state.current_turn_id or self._active_vad_turn_by_capture_turn.get(
            normalized_capture_turn_id
        )
        if active_turn_id and active_turn_id in self._events_by_turn_id:
            await self.abort_turn_from_backend(turn_id=active_turn_id, reason="interrupted")

        async with self._turn_lock:
            await self._interrupt_passive_work()

    async def _interrupt_passive_work(self) -> None:
        interrupt_handler = self._passive_behavior_interrupt_handler
        if callable(interrupt_handler):
            await interrupt_handler()

    async def _handle_vad_speech_ended(self, capture_turn_id: str) -> None:
        self.observation_window.note_input()
        normalized_capture_turn_id = self._require_turn_id_value(capture_turn_id)
        self._active_speech_capture_turns.discard(normalized_capture_turn_id)

    async def _handle_capture_abandoned(self, capture_turn_id: str) -> None:
        if self._pre_action_input_id == capture_turn_id:
            self._pre_action_input_id = None
            await self.pre_action.cancel()
        else:
            await self.pre_action.cancel(capture_turn_id)
        self._active_speech_capture_turns.discard(capture_turn_id)

    async def _handle_pre_action_text(self, text: str, turn_id: str) -> None:
        input_id = self._pre_action_input_id
        if input_id is None:
            return
        if turn_id != input_id:
            prefix = f"{input_id}:vad:"
            suffix = turn_id.removeprefix(prefix)
            if (
                not turn_id.startswith(prefix)
                or not suffix.isascii()
                or not suffix.isdigit()
                or int(suffix) < 1
            ):
                return
        if self.pre_action.turn_id != turn_id:
            await self.pre_action.begin(turn_id)
        self.pre_action.trigger(text, turn_id)

    def _require_vad_child_turn_id(
        self,
        message_obj,
        *,
        capture_turn_id: str,
    ) -> str:
        raw_message = getattr(message_obj, "raw_message", None)
        if not isinstance(raw_message, dict):
            raise ValueError("vad_message_raw_message_missing")
        child_turn_id = self._normalize_optional_turn_value(raw_message.get("turn_id"))
        expected_prefix = f"{capture_turn_id}:vad:"
        if not child_turn_id or not child_turn_id.startswith(expected_prefix):
            raise ValueError(
                f"vad_message_turn_id_invalid:{capture_turn_id}:{child_turn_id or 'missing'}"
            )
        child_sequence = child_turn_id[len(expected_prefix) :]
        if not child_sequence.isdecimal() or int(child_sequence) <= 0:
            raise ValueError(f"vad_message_turn_sequence_invalid:{child_turn_id}")
        return child_turn_id

    def _clear_active_vad_turn(self, turn_id: str) -> None:
        for capture_turn_id, active_turn_id in tuple(
            self._active_vad_turn_by_capture_turn.items()
        ):
            if active_turn_id == turn_id:
                self._active_vad_turn_by_capture_turn.pop(capture_turn_id, None)

    def _resolve_backend_turn_id(
        self,
        message_obj,
        *,
        frontend_turn_id: str,
    ) -> str:
        candidates = [
            getattr(message_obj, "message_id", None),
        ]
        raw_message = getattr(message_obj, "raw_message", None)
        if isinstance(raw_message, dict):
            candidates.extend(
                [
                    raw_message.get("backend_turn_id"),
                    raw_message.get("request_id"),
                    raw_message.get("input_id"),
                ]
            )
        for candidate in candidates:
            normalized = self._normalize_optional_turn_value(candidate)
            if normalized:
                return normalized
        return frontend_turn_id

    @staticmethod
    def _normalize_optional_turn_value(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    def _current_turn_index(self) -> int:
        return int(getattr(self.session_state, "turn_index", 0) or 0)

    def _begin_turn_timing(self, turn_id: str, user_text: str) -> None:
        self._require_interaction_orchestrator().begin_turn_timing(
            turn_id,
            user_text,
            self._current_turn_index(),
        )

    def _mark_turn_timing(
        self,
        turn_id: str,
        key: str,
        value: float | None = None,
    ) -> None:
        self._require_interaction_orchestrator().mark_turn_timing(
            turn_id,
            key,
            value,
            turn_index=self._current_turn_index(),
        )

    def _elapsed_ms(self, turn_id: str, start_key: str, end_key: str) -> float:
        return self._require_interaction_orchestrator().elapsed_turn_ms(
            turn_id,
            start_key,
            end_key,
        )

    def _require_interactive_turn_id(self, message) -> str:
        if message.type.startswith("system."):
            raise ValueError("System messages should not require interactive turn ids.")
        return self._require_turn_id_value(message.turn_id)

    @staticmethod
    def _require_turn_id_value(turn_id: str | None) -> str:
        normalized = str(turn_id or "").strip()
        if not normalized:
            raise ValueError(
                "Interactive protocol messages require a non-empty turn_id."
            )
        return normalized
