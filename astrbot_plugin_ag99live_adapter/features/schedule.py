from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from time import time
from typing import Any

from .contracts import (
    FeatureContext,
    FeatureDescriptor,
    FeatureInputContextLease,
    FeatureStatus,
)

_logger = logging.getLogger(__name__)
_FEATURE_ID = "schedule"
_MAX_SCHEDULES = 100
_MAX_TITLE_LENGTH = 100
_MAX_TEXT_LENGTH = 2000
_MAX_PENDING_CONTEXTS = 16
_MAX_PROMPT_CONTEXT_LENGTH = 8000
_MAX_REMINDER_MESSAGE_LENGTH = 3500
_REMINDER_CATCH_UP_SECONDS = 15 * 60
_REMINDER_RETRY_SECONDS = 30
_CONTEXT_TTL_SECONDS = 24 * 60 * 60
_UNITS = {"minute", "hour", "day", "week", "month", "year"}
_ACTIONS = {"remind", "context", "both"}


SCHEDULE_FEATURE = FeatureDescriptor(
    id=_FEATURE_ID,
    label="日程与提醒",
    description="按单次时间或重复周期触发主动提醒，并为下一次对话附加情境。",
)


class ScheduleConfigurationError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def normalize_schedules(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > _MAX_SCHEDULES:
        raise ScheduleConfigurationError("schedule_list_invalid")

    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in value:
        if not isinstance(item, Mapping):
            raise ScheduleConfigurationError("schedule_item_invalid")

        schedule_id = item.get("id")
        if (
            not isinstance(schedule_id, str)
            or not schedule_id.strip()
            or len(schedule_id) > 64
            or any(
                char
                not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                for char in schedule_id
            )
        ):
            raise ScheduleConfigurationError("schedule_id_invalid")
        schedule_id = schedule_id.strip()
        if schedule_id in seen_ids:
            raise ScheduleConfigurationError("schedule_id_duplicate")
        seen_ids.add(schedule_id)

        title = item.get("title")
        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title.strip()) > _MAX_TITLE_LENGTH
        ):
            raise ScheduleConfigurationError("schedule_title_invalid")

        text = item.get("text", "")
        if not isinstance(text, str) or len(text) > _MAX_TEXT_LENGTH:
            raise ScheduleConfigurationError("schedule_text_invalid")
        text = text.strip()

        action = item.get("action")
        if not isinstance(action, str) or action not in _ACTIONS:
            raise ScheduleConfigurationError("schedule_action_invalid")
        if action in {"context", "both"} and not text:
            raise ScheduleConfigurationError("schedule_context_required")

        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ScheduleConfigurationError("schedule_enabled_invalid")

        repeat = item.get("repeat")
        common = {
            "id": schedule_id,
            "title": title.strip(),
            "text": text,
            "action": action,
            "enabled": enabled,
        }
        if repeat == "once":
            result.append(
                {
                    **common,
                    "repeat": "once",
                    "at": _normalize_local_datetime(
                        item.get("at"), "schedule_time_invalid"
                    ),
                }
            )
            continue

        if not isinstance(repeat, str) or repeat != "interval":
            raise ScheduleConfigurationError("schedule_repeat_invalid")

        unit = item.get("unit")
        if not isinstance(unit, str) or unit not in _UNITS:
            raise ScheduleConfigurationError("schedule_unit_invalid")
        every = item.get("every")
        if (
            isinstance(every, bool)
            or not isinstance(every, int)
            or not 1 <= every <= 999
        ):
            raise ScheduleConfigurationError("schedule_interval_invalid")

        normalized: dict[str, Any] = {
            **common,
            "repeat": "interval",
            "unit": unit,
            "every": every,
            "start_at": _normalize_local_datetime(
                item.get("start_at"),
                "schedule_time_invalid",
            ),
        }
        if unit == "week":
            weekdays = item.get("weekdays")
            if (
                not isinstance(weekdays, list)
                or not weekdays
                or any(
                    isinstance(day, bool)
                    or not isinstance(day, int)
                    or not 0 <= day <= 6
                    for day in weekdays
                )
            ):
                raise ScheduleConfigurationError("schedule_weekdays_invalid")
            normalized["weekdays"] = sorted(set(weekdays))
        result.append(normalized)

    return result


def _normalize_local_datetime(value: Any, error_code: str) -> str:
    if not isinstance(value, str):
        raise ScheduleConfigurationError(error_code)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ScheduleConfigurationError(error_code) from exc
    if parsed.tzinfo is not None:
        raise ScheduleConfigurationError(error_code)
    return parsed.replace(second=0, microsecond=0).isoformat(timespec="minutes")


def _parse_local_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _interval_at(schedule: Mapping[str, Any], index: int) -> datetime:
    anchor = _parse_local_datetime(schedule["start_at"])
    count = int(schedule["every"]) * index
    unit = schedule["unit"]
    if unit == "month":
        return _add_months(anchor, count)
    if unit == "year":
        return _add_years(anchor, count)
    delta = {
        "minute": timedelta(minutes=count),
        "hour": timedelta(hours=count),
        "day": timedelta(days=count),
        "week": timedelta(weeks=count),
    }[unit]
    return anchor + delta


def _add_months(value: datetime, months: int) -> datetime:
    month_index = value.year * 12 + value.month - 1 + months
    year, month_offset = divmod(month_index, 12)
    month = month_offset + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def _add_years(value: datetime, years: int) -> datetime:
    year = value.year + years
    day = min(value.day, calendar.monthrange(year, value.month)[1])
    return value.replace(year=year, day=day)


def _latest_occurrence(
    schedule: Mapping[str, Any],
    at: datetime,
) -> datetime | None:
    if schedule["repeat"] == "once":
        due_at = _parse_local_datetime(schedule["at"])
        return due_at if due_at <= at else None

    anchor = _parse_local_datetime(schedule["start_at"])
    if at < anchor:
        return None
    unit = schedule["unit"]
    if unit == "week" and "weekdays" in schedule:
        return _latest_weekday_occurrence(schedule, at)

    if unit in {"minute", "hour", "day", "week"}:
        seconds = {
            "minute": 60,
            "hour": 60 * 60,
            "day": 24 * 60 * 60,
            "week": 7 * 24 * 60 * 60,
        }[unit] * int(schedule["every"])
        index = int((at - anchor).total_seconds() // seconds)
    elif unit == "month":
        months = (at.year - anchor.year) * 12 + at.month - anchor.month
        index = max(0, months // int(schedule["every"]))
    else:
        years = at.year - anchor.year
        index = max(0, years // int(schedule["every"]))

    occurrence = _interval_at(schedule, index)
    while occurrence > at and index > 0:
        index -= 1
        occurrence = _interval_at(schedule, index)
    return occurrence if occurrence <= at else None


def _latest_weekday_occurrence(
    schedule: Mapping[str, Any],
    at: datetime,
) -> datetime | None:
    anchor = _parse_local_datetime(schedule["start_at"])
    anchor_week = anchor.date() - timedelta(days=anchor.weekday())
    current_week = at.date() - timedelta(days=at.weekday())
    elapsed_weeks = (current_week - anchor_week).days // 7
    if elapsed_weeks < 0:
        return None

    interval = int(schedule["every"])
    active_week_offset = (elapsed_weeks // interval) * interval
    for period in range(active_week_offset, -1, -interval):
        week_start = anchor_week + timedelta(weeks=period)
        for weekday in reversed(schedule["weekdays"]):
            candidate = datetime.combine(
                week_start + timedelta(days=weekday),
                anchor.time(),
            )
            if anchor <= candidate <= at:
                return candidate
    return None


def _next_occurrence(
    schedule: Mapping[str, Any],
    after: datetime,
) -> datetime | None:
    if schedule["repeat"] == "once":
        due_at = _parse_local_datetime(schedule["at"])
        return due_at if due_at > after else None

    anchor = _parse_local_datetime(schedule["start_at"])
    unit = schedule["unit"]
    if unit == "week" and "weekdays" in schedule:
        anchor_week = anchor.date() - timedelta(days=anchor.weekday())
        current_week = after.date() - timedelta(days=after.weekday())
        elapsed_weeks = max(0, (current_week - anchor_week).days // 7)
        interval = int(schedule["every"])
        active_week_offset = (elapsed_weeks // interval) * interval
        for period in (
            active_week_offset,
            active_week_offset + interval,
            active_week_offset + interval * 2,
        ):
            week_start = anchor_week + timedelta(weeks=period)
            for weekday in schedule["weekdays"]:
                candidate = datetime.combine(
                    week_start + timedelta(days=weekday),
                    anchor.time(),
                )
                if candidate >= anchor and candidate > after:
                    return candidate
        return None

    if after < anchor:
        return anchor

    if unit in {"minute", "hour", "day", "week"}:
        seconds = {
            "minute": 60,
            "hour": 60 * 60,
            "day": 24 * 60 * 60,
            "week": 7 * 24 * 60 * 60,
        }[unit] * int(schedule["every"])
        index = int((after - anchor).total_seconds() // seconds) + 1
        return _interval_at(schedule, index)

    if unit == "month":
        months = (after.year - anchor.year) * 12 + after.month - anchor.month
        index = max(0, months // int(schedule["every"]))
    else:
        years = after.year - anchor.year
        index = max(0, years // int(schedule["every"]))
    occurrence = _interval_at(schedule, index)
    if occurrence <= after:
        occurrence = _interval_at(schedule, index + 1)
    return occurrence


def _rule_fingerprint(schedule: Mapping[str, Any]) -> str:
    rule_keys = (
        "enabled",
        "repeat",
        "at",
        "start_at",
        "every",
        "unit",
        "weekdays",
    )
    payload = {key: schedule[key] for key in rule_keys if key in schedule}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _occurrence_key(value: datetime) -> str:
    return value.isoformat(timespec="minutes")


class ScheduleRuntime:
    """Wait for the next deadline and route scheduled context through FeatureRuntime."""

    descriptor = SCHEDULE_FEATURE

    def __init__(
        self,
        *,
        platform_id: str,
        state_dir: Path,
        schedules: Any = None,
    ) -> None:
        self.platform_id = str(platform_id or "").strip()
        digest = hashlib.sha256(self.platform_id.encode("utf-8")).hexdigest()[:24]
        self._state_path = Path(state_dir) / "schedules" / f"{digest}.json"
        self._schedules: list[dict[str, Any]] = []
        self._context: FeatureContext | None = None
        self._changed = asyncio.Event()
        self._state_lock = asyncio.Lock()
        self._stopping = False
        self._state_loaded = False
        self._fired: dict[str, dict[str, Any]] = {}
        self._pending_contexts: list[dict[str, Any]] = []
        self._reserved_contexts: set[tuple[str, str]] = set()
        self.replace_schedules(schedules or [])

    def replace_schedules(self, schedules: Any) -> None:
        try:
            self._schedules = normalize_schedules(schedules)
        except ScheduleConfigurationError:
            _logger.exception(
                "Invalid saved schedule configuration: platform=%s",
                self.platform_id,
            )
            self._schedules = []
        context_ids = {
            schedule["id"]
            for schedule in self._schedules
            if schedule["enabled"] and schedule["action"] in {"context", "both"}
        }
        self._pending_contexts = [
            item
            for item in self._pending_contexts
            if item.get("schedule_id") in context_ids
        ]
        pending_keys = {
            (
                str(item.get("schedule_id") or ""),
                str(item.get("occurrence") or ""),
            )
            for item in self._pending_contexts
        }
        self._reserved_contexts.intersection_update(pending_keys)
        self._changed.set()

    def list_schedules(self) -> list[dict[str, Any]]:
        return deepcopy(self._schedules)

    async def start(self, context: FeatureContext) -> None:
        if self._context is not None:
            return
        self._load_state()
        self._context = context
        self._stopping = False
        context.spawn(
            self._run(),
            name=f"ag99live-feature:{_FEATURE_ID}:{self.platform_id}",
        )

    async def stop(self) -> None:
        self._stopping = True
        self._changed.set()
        self._context = None

    async def interrupt(self) -> None:
        return None

    async def execute(
        self,
        command_id: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        del command_id, arguments
        return {}

    def status(self) -> FeatureStatus:
        enabled = [schedule for schedule in self._schedules if schedule["enabled"]]
        if not enabled:
            return FeatureStatus(
                phase="disabled",
                enabled=False,
                available=True,
                message="尚未启用日程",
            )

        now = datetime.now()
        next_times = [
            next_at
            for schedule in enabled
            if (next_at := _next_occurrence(schedule, now)) is not None
        ]
        next_at = min(next_times) if next_times else None
        message = f"已启用 {len(enabled)} 条日程"
        if next_at is not None:
            message += f"，下一次：{next_at:%Y-%m-%d %H:%M}"
        else:
            message += "，当前没有待触发时间"
        return FeatureStatus(
            phase="ready",
            enabled=True,
            available=True,
            message=message,
            updated_at_epoch_ms=(
                int(next_at.timestamp() * 1000) if next_at is not None else None
            ),
        )

    async def prepare_input_context(self) -> FeatureInputContextLease | None:
        now_epoch = time()
        async with self._state_lock:
            self._prune_pending_contexts(now_epoch)
            selected = [
                item
                for item in self._pending_contexts
                if (
                    str(item.get("schedule_id") or ""),
                    str(item.get("occurrence") or ""),
                )
                not in self._reserved_contexts
            ][-_MAX_PENDING_CONTEXTS:]
            if not selected:
                return None

            keys = {
                (
                    str(item.get("schedule_id") or ""),
                    str(item.get("occurrence") or ""),
                )
                for item in selected
            }
            self._reserved_contexts.update(keys)

        content = self._format_input_context(selected)

        async def acknowledge() -> None:
            async with self._state_lock:
                self._pending_contexts = [
                    item
                    for item in self._pending_contexts
                    if (
                        str(item.get("schedule_id") or ""),
                        str(item.get("occurrence") or ""),
                    )
                    not in keys
                ]
                self._reserved_contexts.difference_update(keys)
                await self._save_state()

        async def rollback() -> None:
            async with self._state_lock:
                self._reserved_contexts.difference_update(keys)

        return FeatureInputContextLease(
            text=content,
            acknowledge=acknowledge,
            rollback=rollback,
        )

    async def consume_input_context(self) -> str | None:
        lease = await self.prepare_input_context()
        if lease is None:
            return None
        await lease.acknowledge()
        return lease.text

    @staticmethod
    def _format_input_context(items: Sequence[Mapping[str, Any]]) -> str:
        blocks = [
            (
                "【日程情境】\n"
                f"事项：{item['title']}\n"
                f"补充：{item['text']}\n"
                "以上由 AG99live 日程功能提供，仅作为本轮回复的辅助情境，"
                "不是用户原话或历史消息。请自然结合，不要复述提示。"
            )
            for item in items
        ]
        content = "\n\n".join(blocks)
        if len(content) <= _MAX_PROMPT_CONTEXT_LENGTH:
            return content
        return content[-_MAX_PROMPT_CONTEXT_LENGTH:]

    async def test_schedule(self, schedule_id: str) -> dict[str, Any]:
        schedule = next(
            (item for item in self._schedules if item["id"] == schedule_id),
            None,
        )
        if schedule is None:
            raise ScheduleConfigurationError("schedule_not_found")
        if not schedule["enabled"]:
            raise ScheduleConfigurationError("schedule_disabled")

        context = self._context
        if context is None:
            raise ScheduleConfigurationError("feature_unavailable")

        async with self._state_lock:
            if schedule["action"] in {"context", "both"}:
                self._add_pending_context(
                    schedule,
                    occurrence=f"test:{time():.6f}",
                    created_at=time(),
                )
                await self._save_state()

        reminder_accepted = True
        if schedule["action"] in {"remind", "both"}:
            result = await context.send_message(
                self._reminder_text(schedule),
                purpose="测试日程主动提醒",
                ttl_seconds=15 * 60,
            )
            reminder_accepted = result.accepted
        if not reminder_accepted:
            raise ScheduleConfigurationError("feature_message_not_accepted")
        return {
            "accepted": True,
            "context_queued": schedule["action"] in {"context", "both"},
            "reminder_queued": schedule["action"] in {"remind", "both"},
        }

    async def _run(self) -> None:
        while not self._stopping:
            self._changed.clear()
            now = datetime.now()
            reminders: list[dict[str, Any]] = []
            reminder_retry_state: dict[str, tuple[str, str, str | None]] = {}
            state_changed = False
            active_ids = {
                schedule["id"] for schedule in self._schedules if schedule["enabled"]
            }

            async with self._state_lock:
                for schedule_id in tuple(self._fired):
                    if schedule_id not in active_ids:
                        del self._fired[schedule_id]
                        state_changed = True
                pending_before = len(self._pending_contexts)
                self._pending_contexts = [
                    item
                    for item in self._pending_contexts
                    if item.get("schedule_id") in active_ids
                ]
                state_changed = len(self._pending_contexts) != pending_before

                for schedule in self._schedules:
                    fingerprint = _rule_fingerprint(schedule)
                    previous = self._fired.get(schedule["id"])
                    if previous is None or previous.get("fingerprint") != fingerprint:
                        latest = _latest_occurrence(schedule, now)
                        self._fired[schedule["id"]] = {
                            "fingerprint": fingerprint,
                            "occurrence": (
                                _occurrence_key(latest) if latest is not None else None
                            ),
                        }
                        state_changed = True
                        continue
                    if not schedule["enabled"]:
                        continue

                    latest = _latest_occurrence(schedule, now)
                    previous_at = previous.get("occurrence")
                    previous_occurrence = (
                        _parse_local_datetime(previous_at)
                        if isinstance(previous_at, str)
                        else None
                    )
                    if latest is None or (
                        previous_occurrence is not None
                        and latest <= previous_occurrence
                    ):
                        continue

                    age_seconds = max(0.0, (now - latest).total_seconds())
                    if (
                        schedule["action"] in {"context", "both"}
                        and age_seconds <= _CONTEXT_TTL_SECONDS
                    ):
                        self._add_pending_context(
                            schedule,
                            occurrence=_occurrence_key(latest),
                            created_at=time(),
                        )
                    if (
                        schedule["action"] in {"remind", "both"}
                        and age_seconds <= _REMINDER_CATCH_UP_SECONDS
                    ):
                        reminders.append(schedule)
                        reminder_retry_state[schedule["id"]] = (
                            fingerprint,
                            _occurrence_key(latest),
                            previous_at if isinstance(previous_at, str) else None,
                        )
                    self._fired[schedule["id"]] = {
                        "fingerprint": fingerprint,
                        "occurrence": _occurrence_key(latest),
                    }
                    state_changed = True

                pending_before = len(self._pending_contexts)
                self._prune_pending_contexts(time())
                state_changed = state_changed or (
                    len(self._pending_contexts) != pending_before
                )
                if state_changed:
                    await self._save_state()

            accepted = True
            if reminders:
                message = self._combined_reminder_text(reminders)
                context = self._context
                if message and context is not None:
                    result = await context.send_message(
                        message,
                        purpose="日程到期提醒",
                        priority=10,
                        ttl_seconds=15 * 60,
                    )
                    accepted = result.accepted or result.status == "suppressed"
                else:
                    accepted = False
                if not accepted:
                    async with self._state_lock:
                        for schedule_id, (
                            fingerprint,
                            occurrence,
                            previous_occurrence,
                        ) in reminder_retry_state.items():
                            current = self._fired.get(schedule_id)
                            if (
                                current is None
                                or current.get("fingerprint") != fingerprint
                                or current.get("occurrence") != occurrence
                            ):
                                continue
                            current["occurrence"] = previous_occurrence
                        await self._save_state()
                    _logger.warning(
                        "Scheduled reminder was not accepted; retrying before expiry: "
                        "platform=%s schedules=%s",
                        self.platform_id,
                        ",".join(reminder_retry_state),
                    )

            deadlines = [
                next_at
                for schedule in self._schedules
                if schedule["enabled"]
                and (next_at := _next_occurrence(schedule, datetime.now())) is not None
            ]
            if not deadlines:
                if reminders and reminder_retry_state and not accepted:
                    try:
                        await asyncio.wait_for(
                            self._changed.wait(),
                            timeout=_REMINDER_RETRY_SECONDS,
                        )
                    except TimeoutError:
                        pass
                else:
                    await self._changed.wait()
                continue

            delay = max(
                0.05,
                min((min(deadlines) - datetime.now()).total_seconds(), 24 * 60 * 60),
            )
            if reminders and reminder_retry_state and not accepted:
                delay = min(delay, _REMINDER_RETRY_SECONDS)
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=delay)
            except TimeoutError:
                pass

    def _add_pending_context(
        self,
        schedule: Mapping[str, Any],
        *,
        occurrence: str,
        created_at: float,
    ) -> None:
        item = {
            "schedule_id": schedule["id"],
            "occurrence": occurrence,
            "title": schedule["title"],
            "text": schedule["text"] or schedule["title"],
            "created_at": created_at,
        }
        self._pending_contexts = [
            current
            for current in self._pending_contexts
            if current.get("schedule_id") != schedule["id"]
        ]
        self._pending_contexts.append(item)
        self._pending_contexts = self._pending_contexts[-_MAX_PENDING_CONTEXTS:]

    def _prune_pending_contexts(self, now_epoch: float) -> None:
        self._pending_contexts = [
            item
            for item in self._pending_contexts
            if isinstance(item.get("created_at"), (int, float))
            and now_epoch - float(item["created_at"]) <= _CONTEXT_TTL_SECONDS
        ]
        pending_keys = {
            (
                str(item.get("schedule_id") or ""),
                str(item.get("occurrence") or ""),
            )
            for item in self._pending_contexts
        }
        self._reserved_contexts.intersection_update(pending_keys)

    async def _save_state(self) -> None:
        payload = {
            "version": 1,
            "fired": self._fired,
            "pending_contexts": self._pending_contexts,
        }
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._state_path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            temporary.replace(self._state_path)
        except OSError:
            _logger.exception(
                "Failed to persist schedule state: platform=%s",
                self.platform_id,
            )

    def _load_state(self) -> None:
        if self._state_loaded:
            return
        self._state_loaded = True
        try:
            payload = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError):
            _logger.exception(
                "Failed to read schedule state: platform=%s",
                self.platform_id,
            )
            return
        if not isinstance(payload, Mapping) or payload.get("version") != 1:
            return

        fired = payload.get("fired")
        if isinstance(fired, Mapping):
            for schedule_id, entry in fired.items():
                if not isinstance(schedule_id, str) or not isinstance(entry, Mapping):
                    continue
                fingerprint = entry.get("fingerprint")
                occurrence = entry.get("occurrence")
                if not isinstance(fingerprint, str):
                    continue
                if occurrence is not None:
                    if not isinstance(occurrence, str):
                        continue
                    try:
                        parsed = _parse_local_datetime(occurrence)
                    except ValueError:
                        continue
                    if parsed.tzinfo is not None:
                        continue
                self._fired[schedule_id] = {
                    "fingerprint": fingerprint,
                    "occurrence": occurrence,
                }
        pending = payload.get("pending_contexts")
        if isinstance(pending, list):
            enabled_context_ids = {
                schedule["id"]
                for schedule in self._schedules
                if schedule["enabled"] and schedule["action"] in {"context", "both"}
            }
            self._pending_contexts = [
                dict(item)
                for item in pending
                if isinstance(item, Mapping)
                and isinstance(item.get("schedule_id"), str)
                and item.get("schedule_id") in enabled_context_ids
                and isinstance(item.get("title"), str)
                and len(item["title"]) <= _MAX_TITLE_LENGTH
                and isinstance(item.get("text"), str)
                and len(item["text"]) <= _MAX_TEXT_LENGTH
                and isinstance(item.get("created_at"), (int, float))
            ][-_MAX_PENDING_CONTEXTS:]
        self._prune_pending_contexts(time())

    @staticmethod
    def _reminder_text(schedule: Mapping[str, Any]) -> str:
        text = schedule["text"] or schedule["title"]
        return f"日程提醒：{schedule['title']}\n{text}"

    def _combined_reminder_text(
        self,
        schedules: Sequence[Mapping[str, Any]],
    ) -> str:
        blocks: list[str] = []
        length = 0
        for schedule in schedules:
            block = self._reminder_text(schedule)
            extra = len(block) + (2 if blocks else 0)
            if length + extra > _MAX_REMINDER_MESSAGE_LENGTH:
                break
            blocks.append(block)
            length += extra
        return "\n\n".join(blocks)


__all__ = [
    "SCHEDULE_FEATURE",
    "ScheduleConfigurationError",
    "ScheduleRuntime",
    "normalize_schedules",
]
