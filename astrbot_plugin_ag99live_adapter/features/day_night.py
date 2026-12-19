from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .contracts import (
    FeatureCommandError,
    FeatureContext,
    FeatureDescriptor,
    FeatureStatus,
)

_FEATURE_ID = "day_night"
_STATE_KEY = "environment.day_night"
_CONFIG_CHECK_SECONDS = 60
_STATE_TTL_SECONDS = _CONFIG_CHECK_SECONDS * 2

DAY_NIGHT_FEATURE = FeatureDescriptor(
    id=_FEATURE_ID,
    label="昼夜环境",
    description="按配置时区维护昼夜状态；可在时段切换时通过对话链路互动。",
    config_section="day_night",
    commands=(),
)


class DayNightRuntime:
    descriptor = DAY_NIGHT_FEATURE

    def __init__(
        self,
        *,
        get_settings: Callable[[], Mapping[str, Any]],
    ) -> None:
        self._get_settings = get_settings
        self._context: FeatureContext | None = None
        self._task: asyncio.Task[Any] | None = None
        self._stopping = False
        self._last_period: str | None = None

    async def start(self, context: FeatureContext) -> None:
        if self._task is not None and not self._task.done():
            return
        self._context = context
        self._stopping = False
        self._task = context.spawn(
            self._run(),
            name=f"ag99live-feature:{_FEATURE_ID}",
        )

    async def stop(self) -> None:
        self._stopping = True
        self._context = None
        self._task = None

    async def interrupt(self) -> None:
        return None

    def status(self) -> FeatureStatus:
        settings = self._settings()
        if not bool(settings.get("enabled", False)):
            return FeatureStatus(
                phase="disabled",
                enabled=False,
                available=False,
                message="昼夜状态已关闭",
            )
        snapshot, error, _ = self._snapshot(settings)
        if error is not None or snapshot is None:
            return FeatureStatus(
                phase="unavailable",
                enabled=True,
                available=False,
                message=error or "昼夜状态暂不可用",
            )
        period = snapshot["period"]
        label = "白天" if period == "day" else "夜晚"
        zone_label = (
            "AstrBot 主机时区"
            if snapshot["timezone"] == "local"
            else snapshot["timezone"]
        )
        return FeatureStatus(
            phase=period,
            enabled=True,
            available=True,
            message=f"{label} · {snapshot['local_time']} · {zone_label}",
        )

    async def execute(
        self,
        command_id: str,
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        del arguments
        raise FeatureCommandError(
            "feature_command_not_found",
            status_code=404,
        )

    async def _run(self) -> None:
        while not self._stopping:
            settings = self._settings()
            snapshot, error, next_boundary_seconds = self._snapshot(settings)
            context = self._context
            if context is None:
                return
            if snapshot is None:
                context.set_state(
                    _STATE_KEY,
                    {
                        "enabled": bool(settings.get("enabled", False)),
                        "available": False,
                        "reason": error or "day_night_unavailable",
                    },
                    ttl_seconds=_CONFIG_CHECK_SECONDS * 2,
                )
                self._last_period = None
            else:
                context.set_state(
                    _STATE_KEY,
                    snapshot,
                    ttl_seconds=_STATE_TTL_SECONDS,
                )
                period = snapshot.get("period")
                if (
                    isinstance(period, str)
                    and self._last_period is not None
                    and period != self._last_period
                    and bool(settings.get("proactive_enabled", False))
                ):
                    previous_label = "白天" if self._last_period == "day" else "夜晚"
                    current_label = "白天" if period == "day" else "夜晚"
                    await context.send_message(
                        f"当地时间 {snapshot['local_time']} 已从{previous_label}"
                        f"进入{current_label}时段。",
                        purpose="提供昼夜时段变化的环境上下文，支持自然的日常回应。",
                        ttl_seconds=15 * 60,
                    )
                self._last_period = period
            await asyncio.sleep(
                min(_CONFIG_CHECK_SECONDS, next_boundary_seconds)
            )

    def _snapshot(
        self,
        settings: Mapping[str, Any],
    ) -> tuple[dict[str, Any] | None, str | None, float]:
        if not bool(settings.get("enabled", False)):
            return {
                "enabled": False,
                "available": False,
                "period": None,
            }, None, _CONFIG_CHECK_SECONDS

        timezone_name = str(settings.get("timezone", "local") or "local").strip()
        try:
            zone = self._resolve_timezone(timezone_name)
        except (ValueError, ZoneInfoNotFoundError):
            return None, "时区无效，请填写 IANA 时区名称或选择本机时区", _CONFIG_CHECK_SECONDS

        day_start = self._read_hour(settings.get("day_start_hour"), 7)
        night_start = self._read_hour(settings.get("night_start_hour"), 19)
        if day_start is None or night_start is None or day_start >= night_start:
            return None, "白天开始时间必须早于夜晚开始时间", _CONFIG_CHECK_SECONDS

        now = datetime.now() if zone is None else datetime.now(zone)
        is_day = day_start <= now.hour < night_start
        period = "day" if is_day else "night"
        next_boundary = self._next_boundary(
            now,
            day_start=day_start,
            night_start=night_start,
        )
        return (
            {
                "enabled": True,
                "available": True,
                "period": period,
                "timezone": timezone_name,
                "local_time": now.strftime("%H:%M"),
                "day_start_hour": day_start,
                "night_start_hour": night_start,
                "next_boundary_at": next_boundary.isoformat(timespec="minutes"),
            },
            None,
            max(1.0, (next_boundary - now).total_seconds()),
        )

    @staticmethod
    def _resolve_timezone(name: str) -> tzinfo | None:
        if not name or name.lower() == "local":
            return None
        return ZoneInfo(name)

    @staticmethod
    def _read_hour(value: Any, default: int) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            if isinstance(value, int):
                hour = value
            elif isinstance(value, str) and value.isdecimal():
                hour = int(value)
            else:
                return None if value is not None else default
        except (TypeError, ValueError, OverflowError):
            return default if value is None else None
        return hour if 0 <= hour <= 23 else None

    @staticmethod
    def _next_boundary(
        now: datetime,
        *,
        day_start: int,
        night_start: int,
    ) -> datetime:
        candidates = [
            now.replace(hour=hour, minute=0, second=0, microsecond=0)
            for hour in (day_start, night_start)
        ]
        candidates.extend(
            candidate + timedelta(days=1)
            for candidate in tuple(candidates)
        )
        return min(candidate for candidate in candidates if candidate > now)

    def _settings(self) -> Mapping[str, Any]:
        values = self._get_settings()
        return values if isinstance(values, Mapping) else {}


__all__ = ["DayNightRuntime"]
