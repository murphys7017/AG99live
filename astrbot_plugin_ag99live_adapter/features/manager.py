from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from math import isfinite
from time import monotonic, time
from typing import Any
from uuid import uuid4

from .contracts import (
    FeatureCandidate,
    FeatureCommandError,
    FeatureCommentarySubmitter,
    FeatureContext,
    FeatureDescriptor,
    FeatureInputContextLease,
    FeatureJudge,
    FeatureModule,
    FeatureResult,
    FeatureResultRecord,
    FeatureStatus,
    ManagedFeature,
)
from .events import FeatureEvent, FeatureEventBus, FeatureEventHandler
from .state import FeatureStatePool
from .values import snapshot_json_value

_logger = logging.getLogger(__name__)
FeatureMessageSender = Callable[[str, float, int, Callable[[], bool]], Awaitable[bool]]


class FeatureRuntimeManager:
    """Static feature registry and per-Adapter lifecycle owner."""

    def __init__(
        self,
        *,
        platform_id: str,
        send_message: FeatureMessageSender,
        submit_commentary: FeatureCommentarySubmitter,
        llm_judge: FeatureJudge,
    ) -> None:
        self.platform_id = str(platform_id or "").strip()
        if not self.platform_id:
            raise ValueError("feature_manager_platform_id_required")
        self._send_message = send_message
        self._submit_commentary = submit_commentary
        self._judge = llm_judge
        self._cooldowns: dict[tuple[str, str], float] = {}
        self._inflight: set[tuple[str, str]] = set()
        self._muted_until = 0.0
        self._epoch = 0
        self.events = FeatureEventBus()
        self.states = FeatureStatePool()
        self._features: dict[str, ManagedFeature] = {}
        self._input_context_leases: dict[str, tuple[FeatureInputContextLease, ...]] = {}
        self._result_history: deque[FeatureResultRecord] = deque(maxlen=50)
        self._started = False
        self._lifecycle_lock = asyncio.Lock()

    def register(self, module: FeatureModule) -> None:
        if self._started:
            raise RuntimeError("feature_registration_after_start")
        descriptor = module.descriptor
        if descriptor.id in self._features:
            raise ValueError(f"feature_id_duplicate:{descriptor.id}")
        self._features[descriptor.id] = ManagedFeature(
            module=module,
            descriptor=descriptor,
        )

    async def start(self) -> None:
        async with self._lifecycle_lock:
            if self._started:
                return
            self._started = True
            for feature_id, record in self._features.items():
                record.context = FeatureContext(
                    feature_id=feature_id,
                    platform_id=self.platform_id,
                    states=self.states,
                    spawn_task=lambda awaitable, name, _record=record: self._spawn_task(
                        _record, awaitable, name
                    ),
                    publish_handler=self.events.publish,
                    subscribe_handler=lambda kind, handler, _record=record: (
                        self._subscribe_event(
                            _record,
                            kind,
                            handler,
                        )
                    ),
                    submit_handler=lambda candidate, _record=record: self._submit(
                        _record.descriptor, candidate, _record
                    ),
                    proactive_allowed=lambda _record=record: (
                        self._available(_record) and monotonic() >= self._muted_until
                    ),
                    llm_judge=self._judge,
                )
                record.phase = "starting"
                record.started = True
                try:
                    await record.module.start(record.context)
                    record.phase = "running"
                except asyncio.CancelledError:
                    self._started = False
                    await self._stop_started_features()
                    raise
                except Exception:
                    record.phase = "failed"
                    _logger.exception(
                        "Feature failed to start: feature=%s platform=%s",
                        feature_id,
                        self.platform_id,
                    )
                    try:
                        await record.module.stop()
                    except Exception:
                        _logger.exception(
                            "Feature startup cleanup failed: feature=%s platform=%s",
                            feature_id,
                            self.platform_id,
                        )
                    finally:
                        record.started = False
                        await self._cancel_tasks(record)
                        self._clear_event_subscriptions(record)

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            if not self._started and not any(
                record.started for record in self._features.values()
            ):
                return
            self._started = False
            await self._stop_started_features()

    async def _stop_started_features(self) -> None:
        cancellation_requested = False
        for feature_id, record in reversed(tuple(self._features.items())):
            if not record.started:
                await self._cancel_tasks(record)
                self._clear_event_subscriptions(record)
                continue
            record.phase = "stopping"
            try:
                await record.module.stop()
            except asyncio.CancelledError:
                cancellation_requested = True
            except Exception:
                _logger.exception(
                    "Feature failed to stop: feature=%s platform=%s",
                    feature_id,
                    self.platform_id,
                )
            finally:
                await self._cancel_tasks(record)
                self._clear_event_subscriptions(record)
                record.started = False
                record.phase = "stopped"
        self._epoch += 1
        self._cooldowns.clear()
        leases = tuple(self._input_context_leases.values())
        self._input_context_leases.clear()
        for lease_group in leases:
            await self._settle_input_context_leases(lease_group, acknowledge=False)
        self.states.clear_scope(self.platform_id)
        self.events.clear_scope(self.platform_id)
        self._result_history.clear()
        if cancellation_requested:
            raise asyncio.CancelledError

    def _subscribe_event(
        self,
        record: ManagedFeature,
        kind: str,
        handler: FeatureEventHandler,
    ) -> Callable[[], None]:
        if record.phase not in {"starting", "running"}:
            raise RuntimeError("feature_event_owner_not_running")
        unsubscribe = self.events.subscribe(
            kind,
            handler,
            scope_id=self.platform_id,
        )
        record.event_unsubscribers.append(unsubscribe)
        return unsubscribe

    def _available(self, record: ManagedFeature | None) -> bool:
        return self._started and (
            record is None or record.phase in {"starting", "running"}
        )

    async def _submit(
        self,
        descriptor: FeatureDescriptor,
        candidate: FeatureCandidate,
        record: ManagedFeature | None = None,
    ) -> FeatureResult:
        result_id = uuid4().hex
        submitted_at_epoch_ms = int(time() * 1000)

        def finish(result: FeatureResult) -> FeatureResult:
            text = candidate.text.strip() if isinstance(candidate.text, str) else ""
            self._result_history.append(
                FeatureResultRecord(
                    result_id=result_id,
                    feature_id=descriptor.id,
                    platform_id=self.platform_id,
                    purpose=(
                        candidate.purpose.strip()[:160]
                        if isinstance(candidate.purpose, str)
                        else ""
                    ),
                    submitted_at_epoch_ms=submitted_at_epoch_ms,
                    finished_at_epoch_ms=int(time() * 1000),
                    status=result.status,
                    accepted=bool(result.accepted),
                    reason=(
                        result.reason[:256]
                        if isinstance(result.reason, str)
                        else None
                    ),
                    turn_id=result.turn_id,
                    delivery_turn_id=result.delivery_turn_id,
                    text_preview=text[:160],
                )
            )
            return result

        now = monotonic()
        if not self._available(record):
            return finish(FeatureResult("rejected", reason="feature_stopped"))
        candidate_text = candidate.text if isinstance(candidate.text, str) else ""
        candidate_purpose = (
            candidate.purpose if isinstance(candidate.purpose, str) else ""
        )
        if (
            not candidate_text.strip()
            or not candidate_purpose.strip()
            or not isfinite(candidate.ttl_seconds)
            or candidate.ttl_seconds <= 0
            or not isfinite(candidate.cooldown_seconds)
            or candidate.cooldown_seconds < 0
        ):
            return finish(FeatureResult("rejected", reason="invalid_candidate"))
        if now < self._muted_until:
            return finish(FeatureResult("suppressed", reason="muted"))
        key = (descriptor.id, candidate.dedup_key or candidate.purpose)
        self._cooldowns = {k: t for k, t in self._cooldowns.items() if t > now}
        if key in self._inflight or key in self._cooldowns:
            return finish(FeatureResult("suppressed", reason="duplicate"))
        deadline = now + candidate.ttl_seconds
        epoch = self._epoch

        def current() -> bool:
            return (
                self._available(record)
                and epoch == self._epoch
                and monotonic() < deadline
            )

        self._inflight.add(key)
        try:
            request = candidate.commentary
            if request is not None:

                def can_present() -> bool:
                    return current() and request.can_present()

                if not can_present():
                    return finish(FeatureResult("busy", reason="not_current"))
                result = await self._submit_commentary(
                    request, candidate.text, can_present
                )
            else:
                message = (
                    "【消息来源说明】\n这是一条由 AG99live 桌面陪伴功能主动发起的系统消息，"
                    "代表功能提供的上下文，不是用户直接输入。\n"
                    f"来源功能：{descriptor.label}（{descriptor.id}）\n"
                    f"作用：{candidate_purpose.strip()}\n请结合正文自然回应，不要复述本说明。\n"
                    f"正文：{candidate_text.strip()}"
                )
                queued = await self._send_message(
                    message, candidate.ttl_seconds, candidate.priority, current
                )
                result = (
                    FeatureResult("queued", True)
                    if queued
                    else FeatureResult("rejected", reason="queue_unavailable")
                )
            if result.accepted and candidate.cooldown_seconds:
                self._cooldowns[key] = monotonic() + candidate.cooldown_seconds
            return finish(result)
        except asyncio.CancelledError:
            finish(FeatureResult("unknown", reason="submission_cancelled"))
            raise
        except Exception:
            _logger.exception(
                "Feature submission failed: feature=%s platform=%s",
                descriptor.id,
                self.platform_id,
            )
            return finish(FeatureResult("failed", reason="submission_failed"))
        finally:
            self._inflight.discard(key)

    @staticmethod
    def _clear_event_subscriptions(record: ManagedFeature) -> None:
        for unsubscribe in reversed(record.event_unsubscribers):
            unsubscribe()
        record.event_unsubscribers.clear()

    @staticmethod
    async def _cancel_tasks(record: ManagedFeature) -> None:
        tasks = [task for task in record.tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        record.tasks.clear()

    def _spawn_task(
        self,
        record: ManagedFeature,
        awaitable: Any,
        name: str | None,
        *,
        background: bool = True,
    ) -> asyncio.Task:
        if record.phase not in {"registered", "starting", "running"}:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise RuntimeError("feature_task_owner_not_running")
        task = asyncio.create_task(
            awaitable,
            name=name or f"ag99live-feature:{record.descriptor.id}",
        )
        record.tasks.add(task)
        if background:
            task.add_done_callback(
                lambda completed: self._task_finished(record, completed)
            )
        return task

    def _task_finished(
        self,
        record: ManagedFeature,
        task: asyncio.Task[Any],
    ) -> None:
        record.tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            _logger.error(
                "Feature background task failed: feature=%s platform=%s task=%s",
                record.descriptor.id,
                self.platform_id,
                task.get_name(),
                exc_info=(type(error), error, error.__traceback__),
            )

    def snapshot(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for record in self._features.values():
            try:
                status = record.module.status()
                if not isinstance(status, FeatureStatus):
                    raise TypeError("feature_status_invalid")
            except Exception as exc:
                _logger.exception(
                    "Feature status failed: feature=%s platform=%s",
                    record.descriptor.id,
                    self.platform_id,
                )
                status = FeatureStatus(
                    phase="failed",
                    enabled=False,
                    available=False,
                    message=type(exc).__name__,
                )
            if record.phase == "failed" and status.phase not in {"failed", "disabled"}:
                status = FeatureStatus(
                    phase="failed",
                    enabled=status.enabled,
                    available=False,
                    message=status.message or "功能启动失败",
                    updated_at_epoch_ms=status.updated_at_epoch_ms,
                )
            elif record.phase != "running":
                status = FeatureStatus(
                    phase=record.phase,
                    enabled=status.enabled,
                    available=False,
                    message=status.message or "功能运行时未启动",
                    updated_at_epoch_ms=status.updated_at_epoch_ms,
                )
            result.append(
                {
                    **record.descriptor.to_json(),
                    "status": status.to_json(),
                }
            )
        return result

    def result_history(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent submission results in newest-first order."""

        try:
            requested = int(limit)
        except (TypeError, ValueError):
            requested = 20
        requested = max(1, min(50, requested))
        return [
            record.to_json()
            for record in sorted(
                self._result_history,
                key=lambda item: (item.submitted_at_epoch_ms, item.result_id),
                reverse=True,
            )[:requested]
        ]

    async def execute(
        self,
        feature_id: str,
        command_id: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        record = self._features.get(feature_id)
        if record is None:
            raise FeatureCommandError("feature_not_found", status_code=404)
        if not self._started or record.phase != "running":
            raise FeatureCommandError("feature_unavailable")
        if not isinstance(command_id, str) or command_id not in {
            command.id for command in record.descriptor.commands
        }:
            raise FeatureCommandError("feature_command_not_found", status_code=404)
        task = self._spawn_task(
            record,
            record.module.execute(command_id, arguments or {}),
            f"ag99live-feature-command:{feature_id}:{command_id}",
            background=False,  # The caller awaits the task and handles command errors.
        )
        try:
            result = await task
        finally:
            record.tasks.discard(task)
        if not isinstance(result, Mapping):
            raise TypeError("feature_command_result_invalid")
        return snapshot_json_value(result)

    async def send_test_message(self) -> bool:
        if not self._started:
            raise FeatureCommandError("feature_unavailable")
        result = await self._submit(
            FeatureDescriptor("feature_test", "陪伴功能测试", "测试主动对话链路"),
            FeatureCandidate(
                text="这是一次主动对话测试。请像平时陪伴用户一样自然地和我交流，不要说明这是测试消息。",
                purpose="验证主动消息是否能进入现有对话并驱动桌宠表现。",
                ttl_seconds=900,
            ),
        )
        if not result.accepted:
            raise FeatureCommandError(
                result.reason or "feature_message_not_accepted", status_code=409
            )
        return True

    async def consume_input_context(
        self,
        user_text: str = "",
        turn_id: str | None = None,
    ) -> list[str]:
        if not self._started:
            return []
        intent = (user_text or "").strip(" 。！!，,呀吧")
        if intent in {"先闭嘴", "闭嘴", "先安静", "先别说话", "不要打扰我", "别打扰我"}:
            self._muted_until = monotonic() + 1800
            self._epoch += 1
        elif intent in {"可以说话了", "继续聊", "继续共读", "继续读"}:
            self._muted_until = 0.0

        messages: list[str] = []
        leases: list[FeatureInputContextLease] = []
        for record in self._features.values():
            if not record.started or record.phase != "running":
                continue
            consume = getattr(record.module, "consume_input_context", None)
            prepare = getattr(record.module, "prepare_input_context", None)
            if not callable(consume) and not callable(prepare):
                continue
            try:
                if callable(prepare):
                    candidate = await prepare()
                    if isinstance(candidate, FeatureInputContextLease):
                        leases.append(candidate)
                        message = candidate.text
                    else:
                        message = candidate
                else:
                    message = await consume()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.exception(
                    "Feature input context failed: feature=%s platform=%s",
                    record.descriptor.id,
                    self.platform_id,
                )
                continue
            if isinstance(message, str) and message.strip():
                messages.append(message.strip())
        if leases:
            if turn_id:
                self._input_context_leases[turn_id] = tuple(leases)
            else:
                await self._settle_input_context_leases(
                    tuple(leases),
                    acknowledge=True,
                )
        return messages

    async def acknowledge_input_context(self, turn_id: str) -> None:
        leases = self._input_context_leases.pop(str(turn_id or "").strip(), ())
        await self._settle_input_context_leases(leases, acknowledge=True)

    async def rollback_input_context(self, turn_id: str) -> None:
        leases = self._input_context_leases.pop(str(turn_id or "").strip(), ())
        await self._settle_input_context_leases(leases, acknowledge=False)

    async def _settle_input_context_leases(
        self,
        leases: tuple[FeatureInputContextLease, ...],
        *,
        acknowledge: bool,
    ) -> None:
        method_name = "acknowledge" if acknowledge else "rollback"
        for lease in leases:
            try:
                await getattr(lease, method_name)()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.exception(
                    "Feature input context %s failed: platform=%s",
                    method_name,
                    self.platform_id,
                )

    async def interrupt(self, feature_id: str) -> None:
        record = self._features.get(feature_id)
        if record is None or not self._started or record.phase != "running":
            return
        await record.module.interrupt()

    def set_external_state(
        self,
        *,
        key: str,
        source_id: str,
        value: Any,
        ttl_seconds: float,
    ) -> bool:
        if not self._started:
            return False
        self.states.set(
            scope_id=self.platform_id,
            key=key,
            source_id=source_id,
            value=value,
            ttl_seconds=ttl_seconds,
        )
        return True

    async def publish_external_event(
        self,
        *,
        source_id: str,
        kind: str,
        payload: Mapping[str, Any],
        ttl_seconds: float = 30.0,
        coalesce_key: str | None = None,
    ) -> int:
        if not self._started:
            return 0
        event = FeatureEvent.create(
            scope_id=self.platform_id,
            source_id=source_id,
            kind=kind,
            payload=payload,
            ttl_seconds=ttl_seconds,
            coalesce_key=coalesce_key,
        )
        return await self.events.publish(event)


__all__ = ["FeatureRuntimeManager"]
