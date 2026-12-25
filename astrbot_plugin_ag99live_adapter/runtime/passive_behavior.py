from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from astrbot.api import logger

from ..features.ambient_motion import AmbientMotionScheduler
from ..features.events import FeatureEvent
from ..prompts.passive_behavior import (
    PASSIVE_BEHAVIOR_RECIPE_IDS,
    PASSIVE_BEHAVIOR_RESPONSE_SCHEMA,
    PASSIVE_BEHAVIOR_SYSTEM_PROMPT,
    build_passive_behavior_prompt,
)
from ..protocol.ambient_action import (
    AMBIENT_ACTION_DISCONNECTED_EVENT,
    AMBIENT_ACTION_STATE_EVENT,
)
from ..features.contracts import (
    FeatureCommandDescriptor,
    FeatureCommandError,
    FeatureContext,
    FeatureDescriptor,
    FeatureStatus,
)
from .motion_emotion import read_motion_emotion
from .provider_resolution import resolve_current_chat_provider


_DISABLED_CHECK_INTERVAL_SECONDS = 5.0
_READINESS_CHECK_INTERVAL_SECONDS = 1.0
_MIN_SCHEDULER_WAIT_SECONDS = 0.05
_MAX_SCHEDULER_WAIT_SECONDS = 1.0
_MAX_STREAM_CHARS = 16000
_MAX_DECISION_LINE_CHARS = 4096
_NONE_DECISION_LOG_INTERVAL_SECONDS = 30.0
_INVALID_OUTPUT_LOG_INTERVAL_SECONDS = 30.0
PASSIVE_BEHAVIOR_FEATURE_ID = "ambient_motion"
PASSIVE_BEHAVIOR_FEATURE = FeatureDescriptor(
    id=PASSIVE_BEHAVIOR_FEATURE_ID,
    label="环境动作",
    description="桌宠空闲时根据当前状态选择低频环境动作。",
    config_section="passive_behavior",
    commands=(
        FeatureCommandDescriptor(
            id="request_now",
            label="立即评估动作",
            description="在当前状态允许时请求一次环境动作评估。",
        ),
    ),
)


class PassiveBehaviorRuntime:
    """Own turnless local actions and optional Provider recipe selection."""

    def __init__(
        self,
        *,
        runtime_state: Any,
        session_state: Any,
        turn_coordinator: Any,
        is_desktop_connected: Callable[[], bool],
        scheduler: AmbientMotionScheduler,
    ) -> None:
        self.runtime_state = runtime_state
        self.session_state = session_state
        self.turn_coordinator = turn_coordinator
        self.is_desktop_connected = is_desktop_connected
        self._scheduler = scheduler
        self._task: asyncio.Task[None] | None = None
        self._scheduler_task: asyncio.Task[None] | None = None
        self._active_stream_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._last_request_at = 0.0
        self._last_decision_at = float("-inf")
        self._last_none_log_at = 0.0
        self._last_invalid_output_log_at = float("-inf")
        self._suppressed_invalid_outputs = 0
        self._provider_identity_key: tuple[str, int] | None = None
        self._unsupported_provider_identity: tuple[str, int] | None = None
        self._consecutive_provider_failures = 0
        self._retry_not_before = 0.0
        self._request_lock = asyncio.Lock()

    @property
    def descriptor(self) -> FeatureDescriptor:
        return PASSIVE_BEHAVIOR_FEATURE

    async def start(self, context: FeatureContext) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        context.subscribe_event(AMBIENT_ACTION_STATE_EVENT, self._on_action_state)
        context.subscribe_event(AMBIENT_ACTION_DISCONNECTED_EVENT, self._on_disconnect)
        self._scheduler_task = context.spawn(
            self._scheduler.run(),
            name="ag99live-ambient-local-actions",
        )
        self._task = context.spawn(
            self._run(),
            name="ag99live-neurobrain-passive-actions",
        )

    async def stop(self) -> None:
        self._stopping = True
        self._scheduler.reset()
        tasks = [task for task in (self._task, self._scheduler_task) if task is not None]
        self._task = None
        self._scheduler_task = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _on_action_state(self, event: FeatureEvent) -> None:
        self._scheduler.update(event.payload)

    def _on_disconnect(self, _event: FeatureEvent) -> None:
        self._scheduler.reset()

    def _resolve_provider(self) -> Any | None:
        return resolve_current_chat_provider(
            self.runtime_state,
            provider_id=str(
                getattr(self.runtime_state, "passive_behavior_provider_id", "")
                or ""
            ),
            cached_provider=getattr(
                self.runtime_state,
                "selected_passive_behavior_provider",
                None,
            ),
            cache_attribute="selected_passive_behavior_provider",
        )

    def status(self) -> FeatureStatus:
        enabled = bool(
            getattr(self.runtime_state, "passive_behavior_enabled", False)
        )
        if not enabled:
            return FeatureStatus(
                phase="disabled",
                enabled=False,
                available=False,
                message="功能已关闭",
            )
        if not self._connected():
            return FeatureStatus(
                phase="waiting",
                enabled=True,
                available=False,
                message="等待桌面端连接",
            )
        if not self._scheduler.ready():
            return FeatureStatus(
                phase="busy",
                enabled=True,
                available=False,
                message="等待桌面空闲并加载支持环境动作的模型",
            )
        if getattr(self.session_state, "current_turn_id", None) is not None or bool(
            getattr(self.turn_coordinator, "has_active_speech_input", False)
        ):
            return FeatureStatus(
                phase="busy",
                enabled=True,
                available=False,
                message="对话或语音输入进行中",
            )
        provider = self._resolve_provider()
        if provider is None:
            return FeatureStatus(
                phase="unavailable",
                enabled=True,
                available=False,
                message="未配置可用的 Provider",
            )
        if not self.runtime_state.supports_text_chat_stream(provider):
            return FeatureStatus(
                phase="unavailable",
                enabled=True,
                available=False,
                message="所选 Provider 不支持流式输出",
            )
        if self._read_neurobrain_state() is None:
            return FeatureStatus(
                phase="unavailable",
                enabled=True,
                available=False,
                message="NeuroBrain 状态不可用",
            )
        if self._request_lock.locked() or (
            self._active_stream_task is not None
            and not self._active_stream_task.done()
        ):
            return FeatureStatus(
                phase="active",
                enabled=True,
                available=False,
                message="正在评估环境动作",
            )
        if time.monotonic() < self._retry_not_before:
            return FeatureStatus(
                phase="cooldown",
                enabled=True,
                available=False,
                message="Provider 暂时退避中",
            )
        return FeatureStatus(
            phase="ready",
            enabled=True,
            available=True,
            message="等待环境动作条件",
        )

    async def execute(
        self,
        command_id: str,
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        del arguments
        if command_id != "request_now":
            raise FeatureCommandError(
                "feature_command_not_found",
                status_code=404,
            )
        status = self.status()
        if not status.enabled:
            raise FeatureCommandError("feature_disabled")
        if not status.available:
            raise FeatureCommandError(
                {
                    "waiting": "desktop_client_offline",
                    "busy": "feature_busy",
                    "active": "feature_busy",
                    "unavailable": "feature_unavailable",
                    "cooldown": "provider_cooldown",
                }.get(status.phase, "feature_unavailable")
            )
        accepted = await self._request_if_ready(force=True)
        return {"accepted": accepted}

    async def interrupt_active_request(self) -> None:
        task = self._active_stream_task
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def interrupt(self) -> None:
        await self.interrupt_active_request()

    async def _run(self) -> None:
        while not self._stopping:
            try:
                await self._request_if_ready()
            except asyncio.CancelledError:
                current_task = asyncio.current_task()
                if (
                    self._stopping
                    or current_task is None
                    or current_task.cancelling() > 0
                ):
                    raise
                logger.debug("NeuroBrain passive behavior request interrupted")
            except Exception:
                logger.exception("NeuroBrain passive behavior stream failed")
            await asyncio.sleep(self._next_wakeup_seconds())

    def _next_wakeup_seconds(self) -> float:
        if not bool(getattr(self.runtime_state, "passive_behavior_enabled", False)):
            return _DISABLED_CHECK_INTERVAL_SECONDS
        if (
            not self._connected()
            or not self._scheduler.ready()
            or bool(getattr(self.turn_coordinator, "has_active_speech_input", False))
            or getattr(self.session_state, "current_turn_id", None) is not None
            or self._request_lock.locked()
        ):
            return _READINESS_CHECK_INTERVAL_SECONDS

        provider = self._resolve_provider()
        if provider is None:
            return _READINESS_CHECK_INTERVAL_SECONDS
        provider_identity = self._get_provider_identity(provider)
        if (
            provider_identity == self._unsupported_provider_identity
            or not self.runtime_state.supports_text_chat_stream(provider)
            or self._read_neurobrain_state() is None
        ):
            return _READINESS_CHECK_INTERVAL_SECONDS

        request_interval = max(
            int(getattr(self.runtime_state, "passive_behavior_request_interval_ms", 500)),
            250,
        ) / 1000
        cooldown = max(
            int(getattr(self.runtime_state, "passive_behavior_cooldown_ms", 3000)),
            0,
        ) / 1000
        next_allowed_at = max(
            self._last_request_at + request_interval,
            self._last_decision_at + cooldown,
            self._retry_not_before,
        )
        delay = next_allowed_at - time.monotonic()
        if delay <= 0:
            return _MIN_SCHEDULER_WAIT_SECONDS
        return min(delay, _MAX_SCHEDULER_WAIT_SECONDS)

    async def _request_if_ready(self, *, force: bool = False) -> bool:
        if self._request_lock.locked():
            return False
        async with self._request_lock:
            return await self._request_if_ready_locked(force=force)

    async def _request_if_ready_locked(self, *, force: bool) -> bool:
        now = time.monotonic()
        if not bool(getattr(self.runtime_state, "passive_behavior_enabled", False)):
            return False
        if not self._connected() or not self._scheduler.ready():
            return False
        if bool(getattr(self.turn_coordinator, "has_active_speech_input", False)):
            return False
        if getattr(self.session_state, "current_turn_id", None) is not None:
            return False
        request_interval = max(
            int(getattr(self.runtime_state, "passive_behavior_request_interval_ms", 500)),
            250,
        ) / 1000
        cooldown = max(
            int(getattr(self.runtime_state, "passive_behavior_cooldown_ms", 3000)),
            0,
        ) / 1000
        if not force and now - self._last_request_at < request_interval:
            return False
        if not force and now - self._last_decision_at < cooldown:
            return False

        provider = self._resolve_provider()
        if provider is None:
            return False
        provider_identity = self._get_provider_identity(provider)
        if provider_identity != self._provider_identity_key:
            self._provider_identity_key = provider_identity
            self._unsupported_provider_identity = None
            self._consecutive_provider_failures = 0
            self._retry_not_before = 0.0
            self._last_invalid_output_log_at = float("-inf")
            self._suppressed_invalid_outputs = 0
        if provider_identity == self._unsupported_provider_identity:
            return False
        if not self.runtime_state.supports_text_chat_stream(provider):
            self._unsupported_provider_identity = provider_identity
            logger.error(
                "NeuroBrain passive behavior provider does not implement text_chat_stream: provider=%s",
                provider_identity[0] or "<unknown>",
            )
            return False
        if now < self._retry_not_before:
            return False
        self._last_request_at = now
        return await self._run_stream_request(
            provider=provider,
            request_started_at=now,
        )

    async def _run_stream_request(
        self,
        *,
        provider: Any,
        request_started_at: float,
    ) -> bool:
        state = self._read_neurobrain_state()
        if state is None:
            logger.debug("NeuroBrain passive behavior skipped: state unavailable")
            return False
        try:
            window = getattr(self.turn_coordinator, "observation_window", None)
            prompt = build_passive_behavior_prompt(
                neurobrain_state=state,
                recent_interaction=window.recent_interaction() if window else None,
            )
        except Exception as exc:
            logger.debug("NeuroBrain passive behavior prompt unavailable: %s", exc)
            return False

        provider_id = str(
            getattr(self.runtime_state, "passive_behavior_provider_id", "") or ""
        ).strip()
        timeout_seconds = min(
            max(
                float(
                    getattr(
                        self.runtime_state,
                        "passive_behavior_timeout_seconds",
                        3.0,
                    )
                ),
                0.5,
            ),
            30.0,
        )
        result_ttl_seconds = min(
            max(
                int(
                    getattr(
                        self.runtime_state,
                        "passive_behavior_result_ttl_ms",
                        2500,
                    )
                ),
                250,
            ),
            30000,
        ) / 1000

        decision_accepted = False
        rejection: tuple[str, str] | None = None
        started = time.monotonic()

        def can_continue() -> bool:
            if self._stopping:
                return False
            if not bool(getattr(self.runtime_state, "passive_behavior_enabled", False)):
                return False
            if not self._connected() or not self._scheduler.ready():
                return False
            if bool(getattr(self.turn_coordinator, "has_active_speech_input", False)):
                return False
            if time.monotonic() - request_started_at > result_ttl_seconds:
                return False
            return getattr(self.session_state, "current_turn_id", None) is None

        def reject(reason: str, detail: str = "") -> bool:
            nonlocal rejection
            if rejection is None:
                rejection = (reason, detail[:400])
            return True

        async def process_line(raw_line: str) -> bool:
            nonlocal decision_accepted
            line = raw_line.strip()
            if not line:
                return True
            if len(line) > _MAX_DECISION_LINE_CHARS:
                return reject("line_too_large", f"length={len(line)}")
            try:
                action = json.loads(line)
            except json.JSONDecodeError as exc:
                return reject("invalid_json", f"{exc.msg} at {exc.pos}")
            if not isinstance(action, dict):
                return reject("not_object", type(action).__name__)

            decision = action.get("decision")
            if decision == "none" and set(action) == {"decision"}:
                decision_accepted = True
                now = time.monotonic()
                self._last_decision_at = now
                if (
                    self._last_none_log_at == 0.0
                    or now - self._last_none_log_at
                    >= _NONE_DECISION_LOG_INTERVAL_SECONDS
                ):
                    self._last_none_log_at = now
                    logger.debug("NeuroBrain passive behavior decision=none")
                return False
            if decision != "emit":
                return reject("decision_invalid", str(decision))
            if set(action) != {"decision", "recipe_id"}:
                return reject("decision_shape_invalid", ",".join(sorted(action)))
            recipe_id = action.get("recipe_id")
            if not isinstance(recipe_id, str) or recipe_id not in PASSIVE_BEHAVIOR_RECIPE_IDS:
                return reject("recipe_id_invalid", str(recipe_id))
            if not can_continue():
                return False

            decision_accepted = True
            self._last_decision_at = time.monotonic()
            sent = await self._scheduler.emit_recipe(
                recipe_id,
                expires_at=request_started_at + result_ttl_seconds,
            )
            if not sent:
                return False
            logger.info(
                "WIRING passive_behavior.ambient_action_sent recipe_id=%s latency_ms=%s",
                recipe_id,
                int((time.monotonic() - started) * 1000),
            )
            return False

        async def run_stream() -> None:
            nonlocal provider
            try:
                await _consume_provider_stream(
                    provider=provider,
                    prompt=prompt,
                    system_prompt=PASSIVE_BEHAVIOR_SYSTEM_PROMPT,
                    on_line=process_line,
                    on_rejection=reject,
                    should_continue=can_continue,
                )
            except RuntimeError as exc:
                if "client has been closed" not in str(exc).lower():
                    raise
                refreshed_provider = resolve_current_chat_provider(
                    self.runtime_state,
                    provider_id=provider_id,
                    cached_provider=provider,
                    cache_attribute="selected_passive_behavior_provider",
                )
                if refreshed_provider is None or refreshed_provider is provider:
                    raise
                logger.warning(
                    "WIRING passive_behavior.provider_refreshed_after_close "
                    "provider=%s",
                    provider_id or "<fallback>",
                )
                provider = refreshed_provider
                await _consume_provider_stream(
                    provider=provider,
                    prompt=prompt,
                    system_prompt=PASSIVE_BEHAVIOR_SYSTEM_PROMPT,
                    on_line=process_line,
                    on_rejection=reject,
                    should_continue=can_continue,
                )

        expires_at = request_started_at + result_ttl_seconds
        remaining_seconds = min(timeout_seconds, expires_at - time.monotonic())
        if remaining_seconds <= 0 or not can_continue():
            return False

        stream_task = asyncio.create_task(
            asyncio.wait_for(run_stream(), timeout=remaining_seconds),
            name="ag99live-neurobrain-passive-provider-stream",
        )
        self._active_stream_task = stream_task
        provider_identity = self._get_provider_identity(provider)
        try:
            await stream_task
            if decision_accepted:
                self._consecutive_provider_failures = 0
                self._retry_not_before = 0.0
                if self._suppressed_invalid_outputs:
                    logger.info(
                        "NeuroBrain passive behavior recovered: provider=%s suppressed_failures=%s",
                        provider_id or "<unknown>",
                        self._suppressed_invalid_outputs,
                    )
                self._last_invalid_output_log_at = float("-inf")
                self._suppressed_invalid_outputs = 0
            elif can_continue():
                self._schedule_retry()
                reason, detail = rejection or ("no_valid_decision", "")
                self._log_invalid_output(provider_id, reason, detail)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            self._schedule_retry()
            if time.monotonic() >= expires_at:
                logger.debug(
                    "NeuroBrain passive behavior stream expired: provider=%s",
                    provider_id or "<unknown>",
                )
            else:
                logger.warning(
                    "NeuroBrain passive behavior stream timed out: provider=%s timeout_seconds=%s",
                    provider_id or "<unknown>",
                    timeout_seconds,
                )
        except NotImplementedError:
            self._unsupported_provider_identity = provider_identity
            logger.error(
                "NeuroBrain passive behavior provider does not implement text_chat_stream: provider=%s",
                provider_id or "<unknown>",
            )
        except Exception:
            self._schedule_retry()
            logger.exception(
                "NeuroBrain passive behavior provider stream failed: provider=%s",
                provider_id or "<unknown>",
            )
        finally:
            if self._active_stream_task is stream_task:
                self._active_stream_task = None
        return True

    def _schedule_retry(self) -> None:
        self._consecutive_provider_failures += 1
        delay = min(60.0, 0.5 * (2 ** min(self._consecutive_provider_failures - 1, 7)))
        self._retry_not_before = time.monotonic() + delay

    def _log_invalid_output(self, provider_id: str, reason: str, detail: str) -> None:
        now = time.monotonic()
        if now - self._last_invalid_output_log_at < _INVALID_OUTPUT_LOG_INTERVAL_SECONDS:
            self._suppressed_invalid_outputs += 1
            return
        logger.warning(
            "NeuroBrain passive behavior output rejected: provider=%s reason=%s detail=%r "
            "consecutive_failures=%s retry_backoff_s=%.1f suppressed_failures=%s",
            provider_id or "<unknown>",
            reason,
            detail,
            self._consecutive_provider_failures,
            max(0.0, self._retry_not_before - now),
            self._suppressed_invalid_outputs,
        )
        self._last_invalid_output_log_at = now
        self._suppressed_invalid_outputs = 0

    def _get_provider_identity(self, provider: Any) -> tuple[str, int]:
        provider_id = str(
            getattr(self.runtime_state, "passive_behavior_provider_id", "") or ""
        ).strip()
        return provider_id, id(provider)

    def _read_neurobrain_state(self) -> dict[str, Any] | None:
        return read_motion_emotion(self.runtime_state)

    def _connected(self) -> bool:
        try:
            return bool(self.is_desktop_connected())
        except Exception:
            return False


async def _consume_provider_stream(
    *,
    provider: Any,
    prompt: str,
    system_prompt: str,
    on_line: Callable[[str], Awaitable[bool]],
    on_rejection: Callable[[str, str], bool],
    should_continue: Callable[[], bool],
) -> None:
    options = {}
    provider_config = getattr(provider, "provider_config", {})
    if isinstance(provider_config, dict) and provider_config.get("type") == "ollama_chat_completion":
        # AstrBot forwards extra_body through text_chat_stream and translates
        # response_format into Ollama's native format for this request.
        options["extra_body"] = {
            "response_format": {
                "type": "json_schema",
                "json_schema": {"schema": PASSIVE_BEHAVIOR_RESPONSE_SCHEMA},
            },
        }
    stream = provider.text_chat_stream(
        prompt=prompt,
        system_prompt=system_prompt,
        **options,
    )
    pending = ""
    decoder = json.JSONDecoder()
    streamed_text = ""
    saw_text_chunk = False

    async def accept_text(value: str) -> bool:
        nonlocal pending, streamed_text
        if not value:
            return True
        if len(streamed_text) + len(value) > _MAX_STREAM_CHARS:
            on_rejection("output_too_large", "")
            return False
        streamed_text += value
        pending += value
        # Whitespace within an object is legal JSON. Decode a complete value
        # instead of treating each model-generated newline as a record boundary.
        pending = pending.lstrip()
        while pending:
            try:
                _, end = decoder.raw_decode(pending)
            except json.JSONDecodeError:
                if len(pending) > _MAX_DECISION_LINE_CHARS:
                    await on_line(pending)
                    return False
                break
            record, pending = pending[:end], pending[end:].lstrip()
            if not await on_line(record):
                return False
        return True

    try:
        async for response in stream:
            if not should_continue():
                return
            role = str(getattr(response, "role", "") or "")
            chunk_text = str(getattr(response, "completion_text", "") or "")
            if role == "err":
                raise RuntimeError(chunk_text or "provider_stream_error")
            if bool(getattr(response, "is_chunk", False)):
                if chunk_text:
                    saw_text_chunk = True
                    if not await accept_text(chunk_text):
                        return
                continue
            if not chunk_text:
                continue
            if not saw_text_chunk:
                on_rejection("no_streamed_text", "")
                return
            if chunk_text.startswith(streamed_text):
                if not await accept_text(chunk_text[len(streamed_text) :]):
                    return
            elif streamed_text.startswith(chunk_text) or chunk_text == streamed_text:
                continue
            else:
                logger.debug(
                    "NeuroBrain passive stream final response differed from streamed chunks; "
                    "keeping incrementally received output"
                )
        if pending.strip() and should_continue():
            await on_line(pending)
    finally:
        close = getattr(stream, "aclose", None)
        if callable(close):
            await close()
