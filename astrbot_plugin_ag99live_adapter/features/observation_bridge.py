from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import time
from typing import Any

from astrbot.api import logger

from .events import FeatureEvent
from .manager import FeatureRuntimeManager

FEATURE_OBSERVATION_PLUGIN_ID = "ag99live"
FEATURE_OBSERVATION_SOURCE_ID = "feature_runtime"


@dataclass(frozen=True, slots=True)
class FeatureRuntimeSensor:
    plugin_id: str = FEATURE_OBSERVATION_PLUGIN_ID
    source_id: str = FEATURE_OBSERVATION_SOURCE_ID


_sensor_handle: Any | None = None


def register_feature_runtime_sensor(context: Any) -> Any | None:
    global _sensor_handle
    register = getattr(context, "register_runtime_observation_sensor", None)
    if not callable(register):
        _sensor_handle = None
        logger.info(
            "AG99live Feature Observation bridge unavailable: "
            "AstrBot Runtime Observation Sensor API is missing"
        )
        return None
    try:
        _sensor_handle = register(FeatureRuntimeSensor())
    except Exception:  # noqa: BLE001 - Observation is an optional host capability.
        _sensor_handle = None
        logger.exception("AG99live Feature Observation sensor registration failed")
    return _sensor_handle


def get_feature_runtime_sensor() -> Any | None:
    return _sensor_handle


def clear_feature_runtime_sensor(handle: Any | None) -> None:
    global _sensor_handle
    if _sensor_handle is handle:
        _sensor_handle = None


@dataclass(frozen=True, slots=True)
class _ObservationRule:
    feature_id: str
    config_section: str
    observation_kind: str
    payload_fields: tuple[str, ...]


_RULES = {
    "environment.day_night.changed": _ObservationRule(
        feature_id="day_night",
        config_section="day_night",
        observation_kind="day_night_changed",
        payload_fields=("period", "timezone", "local_time"),
    ),
    "environment.weather.changed": _ObservationRule(
        feature_id="weather",
        config_section="weather",
        observation_kind="weather_changed",
        payload_fields=(
            "previous_condition",
            "condition",
            "temperature",
            "temperature_unit",
            "precipitation_type",
            "valid_time",
        ),
    ),
    "focus_break.due": _ObservationRule(
        feature_id="focus_break",
        config_section="focus_companion",
        observation_kind="focus_break_due",
        payload_fields=("phase", "focus_minutes", "break_minutes"),
    ),
}


class FeatureObservationBridge:
    """Submit selected low-rate feature facts to AG99 Personal Runtime."""

    def __init__(
        self,
        *,
        manager: FeatureRuntimeManager,
        session: str,
        get_sensor: Callable[[], Any | None] = get_feature_runtime_sensor,
        get_settings: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> None:
        self._session = str(session or "").strip()
        self._get_sensor = get_sensor
        self._get_settings = get_settings or (lambda _section: {})
        self._unsubscribers = [
            manager.events.subscribe(
                kind,
                self._on_event,
                scope_id=manager.platform_id,
            )
            for kind in _RULES
        ]

    def close(self) -> None:
        for unsubscribe in reversed(self._unsubscribers):
            unsubscribe()
        self._unsubscribers.clear()

    async def _on_event(self, event: FeatureEvent) -> None:
        rule = _RULES.get(event.kind)
        if (
            rule is None
            or not self._session
            or event.expired
            or event.cancel_event.is_set()
        ):
            return

        settings = self._get_settings(rule.config_section)
        if (
            not isinstance(settings, Mapping)
            or not settings.get("enabled", False)
            or not settings.get("proactive_enabled", False)
        ):
            return

        sensor = self._get_sensor()
        if sensor is None:
            return

        payload = {
            key: event.payload[key]
            for key in rule.payload_fields
            if key in event.payload
        }
        remaining_seconds = (
            event.expires_at_epoch_ms - time() * 1000
        ) / 1000
        if remaining_seconds <= 0:
            return
        try:
            await sensor.submit(
                kind=rule.observation_kind,
                session=self._session,
                payload=payload,
                expires_in_seconds=remaining_seconds,
                coalesce_key=event.coalesce_key,
                correlation_id=event.correlation_id or event.event_id,
                cancel_event=event.cancel_event,
                cancel_on_user_input=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - Isolate Core submission failures.
            logger.warning(
                "AG99live Feature Observation submission failed: "
                "feature=%s kind=%s error=%s",
                rule.feature_id,
                rule.observation_kind,
                type(exc).__name__,
            )


__all__ = [
    "FeatureObservationBridge",
    "clear_feature_runtime_sensor",
    "get_feature_runtime_sensor",
    "register_feature_runtime_sensor",
]
