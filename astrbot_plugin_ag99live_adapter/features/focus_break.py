from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from time import monotonic
from typing import Any

from .contracts import (
    FeatureCommandDescriptor,
    FeatureCommandError,
    FeatureContext,
    FeatureDescriptor,
    FeatureStatus,
)
from .signals import (
    DESKTOP_INPUT_ACTIVITY_EVENT,
    DESKTOP_INPUT_ACTIVITY_STATE,
)

_FOCUS_FEATURE_ID = "focus_break"
_DEFAULT_FOCUS_MINUTES = 50
_DEFAULT_BREAK_MINUTES = 10

FOCUS_BREAK_FEATURE = FeatureDescriptor(
    id=_FOCUS_FEATURE_ID,
    label="工作与休息",
    description="按桌面输入活动累计专注时长；可在休息时通过对话链路提醒。",
    config_section="focus_companion",
    commands=(
        FeatureCommandDescriptor(id="start", label="开始专注"),
        FeatureCommandDescriptor(id="pause", label="暂停"),
        FeatureCommandDescriptor(id="resume", label="恢复"),
        FeatureCommandDescriptor(id="end", label="结束专注"),
        FeatureCommandDescriptor(id="start_break", label="开始休息"),
        FeatureCommandDescriptor(id="finish_break", label="结束休息"),
        FeatureCommandDescriptor(id="skip_break", label="跳过休息"),
    ),
)


class FocusBreakRuntime:
    """Manage a local focus/rest cycle from aggregated desktop input activity."""

    descriptor = FOCUS_BREAK_FEATURE

    def __init__(
        self,
        *,
        get_settings: Callable[[], Mapping[str, Any]],
    ) -> None:
        self._get_settings = get_settings
        self._context: FeatureContext | None = None
        self._unsubscribe = None
        self._changed = asyncio.Event()
        self._task: asyncio.Task[Any] | None = None
        self._stopping = False
        self._activity: str | None = None
        self._activity_observed_at: float | None = None
        self._phase = "idle"
        self._reported_phase = "idle"
        self._focused_seconds = 0.0
        self._focus_anchor: float | None = None
        self._break_deadline: float | None = None

    async def start(self, context: FeatureContext) -> None:
        if self._task is not None and not self._task.done():
            return
        self._context = context
        self._stopping = False
        self._activity, _, self._activity_observed_at = self._read_activity()
        self._reported_phase = self._phase
        self._unsubscribe = context.subscribe_event(
            DESKTOP_INPUT_ACTIVITY_EVENT,
            self._on_activity_changed,
        )
        self._task = context.spawn(
            self._run(),
            name=f"ag99live-feature:{_FOCUS_FEATURE_ID}",
        )

    async def stop(self) -> None:
        self._stopping = True
        self._changed.set()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._reset_session()
        self._reported_phase = self._phase
        self._context = None
        self._task = None

    async def interrupt(self) -> None:
        return None

    def notify_settings_changed(self) -> None:
        self._changed.set()

    def status(self) -> FeatureStatus:
        settings = self._settings()
        enabled = bool(settings.get("enabled", False))
        if not enabled:
            return FeatureStatus(
                phase="disabled",
                enabled=False,
                available=False,
                message="专注与休息计时已关闭",
            )

        focus_minutes = self._focus_minutes(settings)
        break_minutes = self._break_minutes(settings)
        if self._activity not in {"active", "idle", "blocked"}:
            phase = self._phase if self._phase != "idle" else "waiting"
            message = (
                "等待桌面端输入活动状态"
                if phase == "waiting"
                else "桌面端输入状态暂不可用；仍可结束当前会话"
            )
            return FeatureStatus(
                phase=phase,
                enabled=True,
                available=False,
                message=message,
            )

        available = self._activity == "active" or self._phase in {
            "focusing",
            "break_due",
            "resting",
        }
        focused_seconds = self._current_focused_seconds()
        focused_minutes = int(focused_seconds // 60)
        remaining_seconds = max(0, focus_minutes * 60 - focused_seconds)
        if self._phase == "focusing":
            if self._activity == "blocked":
                message = (
                    f"已专注 {focused_minutes} / {focus_minutes} 分钟，"
                    "桌面锁屏或休眠，计时暂停中"
                )
            elif self._activity == "active":
                message = (
                    f"已专注 {focused_minutes} / {focus_minutes} 分钟，"
                    f"约 {max(1, int((remaining_seconds + 59) // 60))} 分钟后休息"
                )
            else:
                message = (
                    f"已专注 {focused_minutes} / {focus_minutes} 分钟，"
                    "检测到输入空闲，计时暂停中"
                )
        elif self._phase == "break_due":
            message = f"已完成 {focus_minutes} 分钟专注，建议休息 {break_minutes} 分钟"
        elif self._phase == "resting":
            remaining_break = max(
                0.0,
                (self._break_deadline or monotonic()) - monotonic(),
            )
            message = (
                f"休息中，约 {max(1, int((remaining_break + 59) // 60))} 分钟后结束"
            )
        elif self._phase == "paused":
            message = (
                f"专注已暂停，累计 {focused_minutes} / {focus_minutes} 分钟"
                if self._activity == "active"
                else "等待输入活动后恢复专注"
            )
        elif self._activity == "blocked":
            message = "桌面锁屏或休眠，恢复输入活动后可开始专注"
        elif self._activity == "idle":
            message = "检测到输入空闲，恢复输入活动后可开始专注"
        else:
            message = f"空闲 · 专注 {focus_minutes} 分钟后休息 {break_minutes} 分钟"
        return FeatureStatus(
            phase=self._phase,
            enabled=True,
            available=available,
            message=message,
        )

    async def execute(
        self,
        command_id: str,
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        del arguments
        settings = self._settings()
        enabled = bool(settings.get("enabled", False))
        self._reconcile()
        if command_id == "end":
            self._reset_session()
            return self._accepted()
        if not enabled:
            raise FeatureCommandError("feature_disabled")

        if command_id == "start":
            if self._phase != "idle":
                raise FeatureCommandError("focus_session_already_active")
            self._require_active_input()
            self._focused_seconds = 0.0
            self._phase = "focusing"
            self._focus_anchor = monotonic()
        elif command_id == "pause":
            if self._phase != "focusing":
                raise FeatureCommandError("focus_session_not_running")
            self._settle_deadlines()
            if self._phase == "focusing":
                self._phase = "paused"
                self._focus_anchor = None
        elif command_id == "resume":
            if self._phase != "paused":
                raise FeatureCommandError("focus_session_not_paused")
            self._require_active_input()
            self._phase = "focusing"
            self._focus_anchor = monotonic()
        elif command_id == "start_break":
            if self._phase not in {"focusing", "break_due"}:
                raise FeatureCommandError("focus_break_unavailable")
            self._settle_deadlines()
            if self._phase not in {"focusing", "break_due"}:
                raise FeatureCommandError("focus_break_unavailable")
            self._phase = "resting"
            self._focus_anchor = None
            self._break_deadline = monotonic() + self._break_minutes(settings) * 60
        elif command_id == "finish_break":
            if self._phase != "resting":
                raise FeatureCommandError("focus_break_not_running")
            self._finish_break()
        elif command_id == "skip_break":
            if self._phase != "break_due":
                raise FeatureCommandError("focus_break_not_due")
            self._begin_next_focus_cycle()
        else:
            raise FeatureCommandError(
                "feature_command_not_found",
                status_code=404,
            )

        return self._accepted()

    async def _on_activity_changed(self, event: Any) -> None:
        payload = getattr(event, "payload", None)
        activity = payload.get("activity") if isinstance(payload, Mapping) else None
        idle_seconds = payload.get("idle_seconds", 0.0) if isinstance(
            payload,
            Mapping,
        ) else 0.0
        observed_at = payload.get("observed_at_monotonic") if isinstance(
            payload,
            Mapping,
        ) else None
        if activity not in {"active", "idle", "blocked", "unknown"}:
            return
        if isinstance(idle_seconds, bool) or not isinstance(
            idle_seconds,
            int | float,
        ):
            idle_seconds = 0.0
        if isinstance(observed_at, bool) or not isinstance(observed_at, int | float):
            observed_at = None
        self._sync_activity(
            activity,
            float(idle_seconds),
            float(observed_at) if observed_at is not None else None,
        )
        self._changed.set()

    async def _run(self) -> None:
        while not self._stopping:
            self._changed.clear()
            self._reconcile()
            await self._publish_phase_change()
            try:
                await asyncio.wait_for(
                    self._changed.wait(),
                    timeout=self._next_wakeup_seconds(),
                )
            except TimeoutError:
                pass

    async def _publish_phase_change(self) -> None:
        phase = self._phase
        if phase == self._reported_phase:
            return
        self._reported_phase = phase
        if phase != "break_due":
            return
        context = self._context
        settings = self._settings()
        if (
            context is None
            or not bool(settings.get("enabled", False))
            or not bool(settings.get("proactive_enabled", False))
        ):
            return
        focus_minutes = self._focus_minutes(settings)
        break_minutes = self._break_minutes(settings)
        await context.send_message(
            f"你已经专注 {focus_minutes} 分钟，建议休息 {break_minutes} 分钟。",
            purpose="提醒用户当前专注阶段已经完成，并建议进入休息。",
            ttl_seconds=15 * 60,
        )

    def _reconcile(self) -> None:
        activity, idle_seconds, observed_at = self._read_activity()
        self._sync_activity(activity, idle_seconds, observed_at)
        if not bool(self._settings().get("enabled", False)):
            self._reset_session()

    def _sync_activity(
        self,
        activity: str | None,
        idle_seconds: float = 0.0,
        observed_at: float | None = None,
    ) -> None:
        now = monotonic()
        sample_time = observed_at if observed_at is not None else now
        if activity is None and self._activity == "active":
            sample_time = self._activity_observed_at or now
        if activity == self._activity:
            if observed_at is not None:
                self._activity_observed_at = observed_at
            self._settle_deadlines(now)
            return
        previous_activity = self._activity
        if self._phase == "focusing" and previous_activity == "active":
            idle_after = self._activity_idle_seconds()
            uncounted_idle = (
                max(0.0, idle_seconds - idle_after)
                if activity == "idle"
                else 0.0
            )
            activity_ended_at = sample_time - uncounted_idle
            self._accrue_focus_time(activity_ended_at)
            self._settle_deadlines(activity_ended_at)
        self._activity = activity
        self._activity_observed_at = (
            observed_at if observed_at is not None else self._activity_observed_at
        )
        if self._phase != "focusing":
            return
        if activity == "active":
            if self._focus_anchor is None:
                self._focus_anchor = sample_time

    def _settle_deadlines(self, now: float | None = None) -> None:
        current = monotonic() if now is None else now
        if self._phase == "focusing" and self._focus_anchor is not None:
            if self._current_focused_seconds(current) >= self._focus_minutes() * 60:
                self._accrue_focus_time(current)
                self._phase = "break_due"
                self._focus_anchor = None
        if (
            self._phase == "resting"
            and self._break_deadline is not None
            and current >= self._break_deadline
        ):
            self._finish_break()

    def _accrue_focus_time(self, now: float) -> None:
        if self._focus_anchor is None:
            return
        self._focused_seconds += max(0.0, now - self._focus_anchor)
        self._focus_anchor = None

    def _current_focused_seconds(self, now: float | None = None) -> float:
        total = self._focused_seconds
        if self._focus_anchor is not None:
            current = monotonic() if now is None else now
            total += max(0.0, current - self._focus_anchor)
        return total

    def _finish_break(self) -> None:
        self._break_deadline = None
        self._focused_seconds = 0.0
        if self._activity == "active":
            self._phase = "focusing"
            self._focus_anchor = monotonic()
        else:
            self._phase = "paused"
            self._focus_anchor = None

    def _begin_next_focus_cycle(self) -> None:
        self._focused_seconds = 0.0
        self._break_deadline = None
        if self._activity == "active":
            self._phase = "focusing"
            self._focus_anchor = monotonic()
        else:
            self._phase = "paused"
            self._focus_anchor = None

    def _require_active_input(self) -> None:
        if self._activity != "active":
            raise FeatureCommandError("desktop_input_not_active")

    def _read_activity(self) -> tuple[str | None, float, float | None]:
        if self._context is None:
            return None, 0.0, None
        entry = self._context.get_state(DESKTOP_INPUT_ACTIVITY_STATE)
        value = entry.value if entry is not None else None
        if not isinstance(value, Mapping):
            return None, 0.0, None
        activity = value.get("activity")
        idle_seconds = value.get("idle_seconds", 0.0)
        observed_at = value.get("observed_at_monotonic")
        if (
            not isinstance(activity, str)
            or activity not in {"active", "idle", "blocked", "unknown"}
            or isinstance(idle_seconds, bool)
            or not isinstance(idle_seconds, int | float)
            or isinstance(observed_at, bool)
            or not isinstance(observed_at, int | float)
        ):
            return None, 0.0, None
        return (
            activity,
            max(0.0, float(idle_seconds)),
            float(observed_at),
        )

    def _settings(self) -> Mapping[str, Any]:
        values = self._get_settings()
        return values if isinstance(values, Mapping) else {}

    def _focus_minutes(self, settings: Mapping[str, Any] | None = None) -> int:
        return self._bounded_minutes(
            (settings or self._settings()).get("focus_minutes"),
            _DEFAULT_FOCUS_MINUTES,
        )

    def _break_minutes(self, settings: Mapping[str, Any] | None = None) -> int:
        return self._bounded_minutes(
            (settings or self._settings()).get("break_minutes"),
            _DEFAULT_BREAK_MINUTES,
        )

    def _activity_idle_seconds(self) -> int:
        try:
            value = int(self._settings().get("activity_idle_seconds", 90))
        except (TypeError, ValueError, OverflowError):
            value = 90
        return min(max(value, 15), 600)

    @staticmethod
    def _bounded_minutes(value: Any, default: int) -> int:
        try:
            return min(max(int(value), 1), 240)
        except (TypeError, ValueError, OverflowError):
            return default

    def _next_wakeup_seconds(self) -> float:
        deadlines = [5.0]
        if self._phase == "focusing" and self._focus_anchor is not None:
            remaining = self._focus_minutes() * 60 - self._current_focused_seconds()
            deadlines.append(max(0.05, remaining))
        elif self._phase == "resting" and self._break_deadline is not None:
            deadlines.append(max(0.05, self._break_deadline - monotonic()))
        return min(deadlines)

    def _reset_session(self) -> None:
        self._phase = "idle"
        self._focused_seconds = 0.0
        self._focus_anchor = None
        self._break_deadline = None

    def _accepted(self) -> dict[str, Any]:
        self._changed.set()
        return {"accepted": True, "phase": self._phase}


__all__ = ["FocusBreakRuntime"]
