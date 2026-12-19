from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .contracts import (
    FeatureCommandError,
    FeatureContext,
    FeatureModule,
    FeatureStatus,
    ManagedFeature,
)
from .events import FeatureEvent, FeatureEventBus, FeatureEventHandler
from .state import FeatureStatePool
from .values import snapshot_json_value


_logger = logging.getLogger(__name__)
FeatureMessageSender = Callable[[str, float], Awaitable[bool]]


class FeatureRuntimeManager:
    """Static feature registry and per-Adapter lifecycle owner."""

    def __init__(
        self,
        *,
        platform_id: str,
        send_message: FeatureMessageSender,
    ) -> None:
        self.platform_id = str(platform_id or "").strip()
        if not self.platform_id:
            raise ValueError("feature_manager_platform_id_required")
        self._send_message = send_message
        self.events = FeatureEventBus()
        self.states = FeatureStatePool()
        self._features: dict[str, ManagedFeature] = {}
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
                    subscribe_handler=lambda kind, handler, _record=record: self._subscribe_event(
                        _record,
                        kind,
                        handler,
                    ),
                    send_message_handler=lambda text, purpose, ttl, _record=record: (
                        self._send_feature_message(
                            _record,
                            text,
                            purpose,
                            ttl,
                        )
                    ),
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
        self.states.clear_scope(self.platform_id)
        self.events.clear_scope(self.platform_id)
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

    async def _send_feature_message(
        self,
        record: ManagedFeature,
        text: str,
        purpose: str,
        ttl_seconds: float,
    ) -> bool:
        content = str(text or "").strip()
        purpose_text = str(purpose or "").strip()
        if not content or not purpose_text:
            return False
        message = (
            "【消息来源说明】\n"
            "这是一条由 AG99live 桌面陪伴功能主动发起的系统消息，"
            "代表功能提供的上下文，不是用户直接输入。\n"
            f"来源功能：{record.descriptor.label}（{record.descriptor.id}）\n"
            f"作用：{purpose_text}\n"
            "请结合正文自然回应，不要复述本说明。\n"
            f"正文：{content}"
        )
        try:
            return bool(await self._send_message(message, ttl_seconds))
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.exception(
                "Feature message submission failed: feature=%s platform=%s",
                record.descriptor.id,
                self.platform_id,
            )
            return False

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
        task.add_done_callback(
            lambda completed, _record=record: self._task_finished(
                _record,
                completed,
            )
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
        if command_id not in {command.id for command in record.descriptor.commands}:
            raise FeatureCommandError("feature_command_not_found", status_code=404)
        task = self._spawn_task(
            record,
            record.module.execute(command_id, arguments or {}),
            f"ag99live-feature-command:{feature_id}:{command_id}",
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
        text = (
            "【消息来源说明】\n"
            "这是一条由 AG99live 桌面陪伴功能主动发起的系统消息，"
            "用于测试主动对话链路，不是用户直接输入。\n"
            "来源功能：陪伴功能测试（feature_test）\n"
            "作用：验证主动消息是否能进入现有对话并驱动桌宠表现。\n"
            "请结合正文自然回应，不要复述本说明。\n"
            "正文：这是一次主动对话测试。请像平时陪伴用户一样自然地和我交流，"
            "不要说明这是测试消息。"
        )
        if not await self._send_message(text, 15 * 60):
            raise FeatureCommandError("feature_message_not_accepted", status_code=409)
        return True

    async def consume_input_context(self) -> list[str]:
        if not self._started:
            return []

        messages: list[str] = []
        for record in self._features.values():
            if not record.started or record.phase != "running":
                continue
            consume = getattr(record.module, "consume_input_context", None)
            if not callable(consume):
                continue
            try:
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
        return messages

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
