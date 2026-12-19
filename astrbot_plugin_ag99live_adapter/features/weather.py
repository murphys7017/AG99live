from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import random
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from math import isfinite
from time import monotonic, time
from typing import Any

import aiohttp

from .contracts import (
    FeatureCommandDescriptor,
    FeatureCommandError,
    FeatureContext,
    FeatureDescriptor,
    FeatureStatus,
)


_logger = logging.getLogger(__name__)
_FEATURE_ID = "weather"
_STATE_KEY = "environment.weather"
_CONFIG_CHECK_SECONDS = 30
_REQUEST_TIMEOUT_SECONDS = 10
_MANUAL_REFRESH_COOLDOWN_SECONDS = 60
_MAX_RESPONSE_BYTES = 256 * 1024
_MAX_STATE_TTL_SECONDS = 30 * 60
_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_COORDINATE = re.compile(r"^-?(?:\d{1,3})(?:\.\d{1,2})?$")


WEATHER_FEATURE = FeatureDescriptor(
    id=_FEATURE_ID,
    label="天气环境",
    description="低频更新天气；可在显著变化时通过对话链路互动。",
    config_section="weather",
    commands=(
        FeatureCommandDescriptor(
            id="refresh",
            label="立即刷新",
            description="立即请求一次天气数据，手动刷新间隔至少 60 秒。",
        ),
    ),
)


class WeatherConfigurationError(ValueError):
    def __init__(self, code: str, field: str) -> None:
        super().__init__(code)
        self.code = code
        self.field = field


class WeatherRequestError(ValueError):
    def __init__(
        self,
        code: str,
        *,
        retryable: bool,
        cooldown_seconds: float | None = None,
    ) -> None:
        super().__init__(code)
        self.retryable = retryable
        self.cooldown_seconds = cooldown_seconds


@dataclass(frozen=True, slots=True)
class WeatherSettings:
    api_host: str
    auth_method: str
    api_key: str = field(repr=False)
    jwt_key_id: str
    jwt_issuer: str
    jwt_project_id: str
    jwt_private_key: str = field(repr=False)
    latitude: float
    longitude: float
    location_label: str
    refresh_minutes: int

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        return (
            self.api_host,
            self.auth_method,
            hashlib.sha256(self.api_key.encode("utf-8")).digest(),
            self.jwt_key_id,
            self.jwt_issuer,
            self.jwt_project_id,
            hashlib.sha256(self.jwt_private_key.encode("utf-8")).digest(),
            self.latitude,
            self.longitude,
            self.location_label,
            self.refresh_minutes,
        )


def validate_weather_settings(
    settings: Mapping[str, Any],
    *,
    secrets: Mapping[str, Any] | None = None,
) -> WeatherSettings:
    secret_values = secrets if isinstance(secrets, Mapping) else settings
    api_host = _read_api_host(settings.get("api_host"))
    auth_method = settings.get("auth_method", "jwt")
    if not isinstance(auth_method, str) or auth_method not in {"api_key", "jwt"}:
        raise WeatherConfigurationError("weather_auth_method_invalid", "auth_method")

    if auth_method == "api_key":
        api_key = _read_required_secret(
            secret_values,
            "api_key",
            maximum_length=512,
        )
        jwt_key_id = jwt_issuer = jwt_project_id = jwt_private_key = ""
    else:
        api_key = ""
        jwt_key_id = _read_required_text(settings, "jwt_key_id")
        jwt_issuer = _read_required_text(settings, "jwt_issuer")
        jwt_project_id = _read_required_text(settings, "jwt_project_id")
        jwt_private_key = _read_required_secret(
            secret_values,
            "jwt_private_key",
            maximum_length=8192,
        )

    latitude = _read_coordinate(settings.get("latitude"), "latitude", -90, 90)
    longitude = _read_coordinate(settings.get("longitude"), "longitude", -180, 180)
    refresh_minutes = _read_refresh_minutes(settings.get("refresh_minutes", 20))
    location_label = settings.get("location_label", "")
    if not isinstance(location_label, str) or len(location_label) > 80:
        raise WeatherConfigurationError("settings_value_invalid", "location_label")

    return WeatherSettings(
        api_host=api_host,
        auth_method=auth_method,
        api_key=api_key,
        jwt_key_id=jwt_key_id,
        jwt_issuer=jwt_issuer,
        jwt_project_id=jwt_project_id,
        jwt_private_key=jwt_private_key,
        latitude=latitude,
        longitude=longitude,
        location_label=location_label.strip(),
        refresh_minutes=refresh_minutes,
    )


def _read_api_host(value: Any) -> str:
    if not isinstance(value, str):
        raise WeatherConfigurationError("settings_value_invalid", "api_host")
    host = value.strip().lower().rstrip(".")
    suffix = ".qweatherapi.com"
    if not host.endswith(suffix):
        raise WeatherConfigurationError("weather_api_host_invalid", "api_host")
    labels = host.split(".")
    if (
        len(labels) < 3
        or any(not _HOST_LABEL.fullmatch(label) for label in labels)
        or len(host) > 253
    ):
        raise WeatherConfigurationError("weather_api_host_invalid", "api_host")
    return host


def _read_required_text(settings: Mapping[str, Any], key: str) -> str:
    value = settings.get(key)
    if not isinstance(value, str) or not value.strip():
        raise WeatherConfigurationError("settings_value_required", key)
    normalized = value.strip()
    if len(normalized) > 128:
        raise WeatherConfigurationError("settings_value_too_long", key)
    return normalized


def _read_required_secret(
    settings: Mapping[str, Any],
    key: str,
    *,
    maximum_length: int,
) -> str:
    value = settings.get(key)
    if not isinstance(value, str) or not value.strip():
        raise WeatherConfigurationError("settings_value_required", key)
    if len(value) > maximum_length:
        raise WeatherConfigurationError("settings_value_too_long", key)
    return value.strip()


def _read_coordinate(value: Any, key: str, minimum: int, maximum: int) -> float:
    if not isinstance(value, str) or not _COORDINATE.fullmatch(value.strip()):
        raise WeatherConfigurationError("weather_coordinate_invalid", key)
    number = float(value)
    if not isfinite(number) or not minimum <= number <= maximum:
        raise WeatherConfigurationError("weather_coordinate_invalid", key)
    return number


def _read_refresh_minutes(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 10 <= value <= 30:
        raise WeatherConfigurationError(
            "weather_refresh_interval_invalid",
            "refresh_minutes",
        )
    return value


class WeatherRuntime:
    descriptor = WEATHER_FEATURE

    def __init__(
        self,
        *,
        get_settings: Callable[[], Mapping[str, Any]],
    ) -> None:
        self._get_settings = get_settings
        self._context: FeatureContext | None = None
        self._task: asyncio.Task[Any] | None = None
        self._session: aiohttp.ClientSession | None = None
        self._stopping = False
        self._refresh_lock = asyncio.Lock()
        self._settings_fingerprint: tuple[Any, ...] | None = None
        self._blocked_fingerprint: tuple[Any, ...] | None = None
        self._blocked_until = 0.0
        self._was_enabled = False
        self._next_attempt_at = 0.0
        self._failure_count = 0
        self._last_manual_attempt_at: float | None = None
        self._last_error: str | None = None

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
        self._was_enabled = False
        self._settings_fingerprint = None
        self._blocked_fingerprint = None
        self._blocked_until = 0.0
        self._next_attempt_at = 0.0
        self._failure_count = 0
        self._last_manual_attempt_at = None
        self._last_error = None
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def interrupt(self) -> None:
        return None

    def status(self) -> FeatureStatus:
        values = self._settings()
        if not bool(values.get("enabled", False)):
            return FeatureStatus(
                phase="disabled",
                enabled=False,
                available=False,
                message="天气状态已关闭",
            )

        try:
            settings = validate_weather_settings(values)
        except WeatherConfigurationError as exc:
            return FeatureStatus(
                phase="unavailable",
                enabled=True,
                available=False,
                message=_configuration_message(exc),
            )

        snapshot = self._read_snapshot()
        if snapshot is None or not snapshot.get("available"):
            blocked = self._blocked_fingerprint == settings.fingerprint
            return FeatureStatus(
                phase="blocked" if blocked else "unavailable",
                enabled=True,
                available=False,
                message=(
                    snapshot.get("message")
                    if snapshot is not None
                    else self._last_error
                )
                or self._last_error
                or "等待首次天气更新",
            )
        if (
            snapshot.get("latitude") != settings.latitude
            or snapshot.get("longitude") != settings.longitude
        ):
            return FeatureStatus(
                phase="unavailable",
                enabled=True,
                available=False,
                message="位置配置已更改，等待更新天气",
            )

        age_seconds = max(
            0.0,
            (int(time() * 1000) - snapshot["fetched_at_epoch_ms"]) / 1000,
        )
        stale_after = settings.refresh_minutes * 60
        stale = age_seconds > stale_after
        blocked = self._blocked_fingerprint == settings.fingerprint
        parts: list[str] = []
        if snapshot.get("condition"):
            parts.append(snapshot["condition"])
        if snapshot.get("temperature") is not None:
            parts.append(
                f"{snapshot['temperature']}{snapshot.get('temperature_unit') or ''}"
            )
        if snapshot.get("feels_like") is not None:
            parts.append(
                f"体感 {snapshot['feels_like']}{snapshot['feels_like_unit']}"
            )
        if snapshot.get("humidity") is not None:
            parts.append(f"湿度 {round(snapshot['humidity'] * 100)}%")
        if snapshot.get("wind_scale") is not None:
            parts.append(f"风力 {snapshot['wind_scale']} 级")
        if snapshot.get("valid_time"):
            parts.append(f"观测 {snapshot['valid_time']}")
        if snapshot.get("location_label"):
            parts.insert(0, snapshot["location_label"])
        if not parts:
            parts.append("天气数据不完整")
        if stale:
            parts.append("数据已过期")
        elif self._last_error:
            parts.append("更新失败，显示最近数据")
        return FeatureStatus(
            phase=(
                "blocked"
                if blocked
                else "stale" if stale or self._last_error else "ready"
            ),
            enabled=True,
            available=True,
            message=" · ".join(parts),
            updated_at_epoch_ms=snapshot["fetched_at_epoch_ms"],
            attributions=tuple(snapshot["attributions"]),
        )

    async def execute(
        self,
        command_id: str,
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        del arguments
        if command_id != "refresh":
            raise FeatureCommandError(
                "feature_command_not_found",
                status_code=404,
            )
        values = self._settings()
        if not bool(values.get("enabled", False)):
            raise FeatureCommandError("feature_disabled")
        try:
            settings = validate_weather_settings(values)
        except WeatherConfigurationError as exc:
            raise FeatureCommandError(
                f"weather_configuration_invalid:{exc.field}",
                status_code=400,
            ) from exc
        if self._blocked_fingerprint == settings.fingerprint:
            if self._blocked_until and monotonic() >= self._blocked_until:
                self._blocked_fingerprint = None
                self._blocked_until = 0.0
            else:
                raise FeatureCommandError("weather_refresh_blocked", status_code=409)
        if not await self._refresh(settings, manual=True):
            if self._blocked_fingerprint == settings.fingerprint:
                raise FeatureCommandError("weather_refresh_blocked", status_code=409)
            raise FeatureCommandError("weather_refresh_failed", status_code=502)
        return {"accepted": True, "phase": "ready"}

    async def _run(self) -> None:
        while not self._stopping:
            values = self._settings()
            if not bool(values.get("enabled", False)):
                if self._was_enabled:
                    self._settings_fingerprint = None
                    self._blocked_fingerprint = None
                    self._blocked_until = 0.0
                    self._last_error = None
                    context = self._context
                    if context is not None:
                        context.set_state(
                            _STATE_KEY,
                            {"enabled": False, "available": False},
                            ttl_seconds=_CONFIG_CHECK_SECONDS * 2,
                        )
                self._was_enabled = False
                await asyncio.sleep(_CONFIG_CHECK_SECONDS)
                continue
            self._was_enabled = True
            try:
                settings = validate_weather_settings(values)
            except WeatherConfigurationError as exc:
                self._last_error = _configuration_message(exc)
                await asyncio.sleep(_CONFIG_CHECK_SECONDS)
                continue

            if settings.fingerprint != self._settings_fingerprint:
                self._settings_fingerprint = settings.fingerprint
                self._blocked_fingerprint = None
                self._blocked_until = 0.0
                self._failure_count = 0
                self._next_attempt_at = 0.0
                self._last_manual_attempt_at = None
                self._last_error = None
                previous = self._read_snapshot()
                if previous is None or (
                    previous.get("latitude") != settings.latitude
                    or previous.get("longitude") != settings.longitude
                ):
                    self._store_unavailable("天气配置已更新，等待获取新位置数据")

            if self._blocked_fingerprint == settings.fingerprint:
                if self._blocked_until and monotonic() >= self._blocked_until:
                    self._blocked_fingerprint = None
                    self._blocked_until = 0.0
                else:
                    await asyncio.sleep(
                        min(
                            _CONFIG_CHECK_SECONDS,
                            max(1.0, self._blocked_until - monotonic())
                            if self._blocked_until
                            else _CONFIG_CHECK_SECONDS,
                        )
                    )
                    continue

            delay = max(0.0, self._next_attempt_at - monotonic())
            if delay == 0:
                await self._refresh(settings)
                delay = max(1.0, self._next_attempt_at - monotonic())
            await asyncio.sleep(min(_CONFIG_CHECK_SECONDS, delay))

    async def _refresh(
        self,
        settings: WeatherSettings,
        *,
        manual: bool = False,
    ) -> bool:
        async with self._refresh_lock:
            if (
                manual
                and self._last_manual_attempt_at is not None
                and monotonic() - self._last_manual_attempt_at
                < _MANUAL_REFRESH_COOLDOWN_SECONDS
            ):
                raise FeatureCommandError(
                    "weather_refresh_too_soon",
                    status_code=429,
                )
            if manual:
                self._last_manual_attempt_at = monotonic()
            try:
                snapshot = await self._fetch(settings)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stopping:
                    return False
                self._failure_count += 1
                if isinstance(exc, WeatherRequestError) and exc.cooldown_seconds:
                    self._blocked_fingerprint = settings.fingerprint
                    self._blocked_until = monotonic() + exc.cooldown_seconds
                elif (
                    isinstance(exc, WeatherRequestError)
                    and not exc.retryable
                ):
                    self._blocked_fingerprint = settings.fingerprint
                    self._blocked_until = 0.0
                else:
                    base_delay = min(
                        300,
                        30 * 2 ** min(self._failure_count - 1, 4),
                    )
                    delay = base_delay + random.uniform(
                        0,
                        min(30, base_delay * 0.2),
                    )
                    self._next_attempt_at = monotonic() + delay
                self._last_error = _request_error_message(exc)
                _logger.warning(
                    "Weather refresh failed: platform=%s error=%s",
                    self._context.platform_id if self._context else "<stopped>",
                    self._last_error,
                )
                return False

            previous = self._read_snapshot()
            self._last_error = None
            self._failure_count = 0
            self._next_attempt_at = monotonic() + settings.refresh_minutes * 60
            context = self._context
            if context is not None:
                context.set_state(
                    _STATE_KEY,
                    snapshot,
                    ttl_seconds=_MAX_STATE_TTL_SECONDS,
                )

            if (
                previous is not None
                and _is_significant_change(previous, snapshot)
                and context is not None
                and bool(self._settings().get("proactive_enabled", False))
            ):
                await context.send_message(
                    _weather_change_message(previous, snapshot),
                    purpose="分享显著天气变化，提供天气相关的日常陪伴上下文。",
                    ttl_seconds=15 * 60,
                )

            return True

    async def _fetch(self, settings: WeatherSettings) -> dict[str, Any]:
        session = self._session
        if session is None or session.closed:
            session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_SECONDS),
            )
            self._session = session

        headers = await _authorization_headers(settings)
        latitude = _format_coordinate(settings.latitude)
        longitude = _format_coordinate(settings.longitude)
        url = (
            f"https://{settings.api_host}/weather/v1/current/"
            f"{latitude}/{longitude}"
        )
        async with session.get(
            url,
            headers=headers,
            params={"lang": "zh", "localTime": "true"},
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                retry_after = _retry_after_seconds(
                    response.headers.get("Retry-After")
                )
                raise WeatherRequestError(
                    f"weather_http_{response.status}",
                    retryable=response.status in {408, 429}
                    or response.status >= 500,
                    cooldown_seconds=(
                        retry_after or 3600 if response.status == 429 else None
                    ),
                )
            body = bytearray()
            async for chunk in response.content.iter_chunked(16 * 1024):
                if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                    raise ValueError("weather_response_too_large")
                body.extend(chunk)
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("weather_response_invalid") from exc
        return _parse_weather_payload(payload, settings)

    def _read_snapshot(self) -> dict[str, Any] | None:
        context = self._context
        if context is None:
            return None
        entry = context.get_state(_STATE_KEY)
        value = entry.value if entry is not None else None
        return value if isinstance(value, dict) else None

    def _store_unavailable(self, message: str) -> None:
        context = self._context
        if context is not None:
            context.set_state(
                _STATE_KEY,
                {"enabled": True, "available": False, "message": message},
                ttl_seconds=_CONFIG_CHECK_SECONDS * 2,
            )

    def _settings(self) -> Mapping[str, Any]:
        values = self._get_settings()
        return values if isinstance(values, Mapping) else {}


async def _authorization_headers(settings: WeatherSettings) -> dict[str, str]:
    if settings.auth_method == "api_key":
        return {"X-QW-Api-Key": settings.api_key}

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )
    except ImportError as exc:
        raise WeatherRequestError(
            "weather_jwt_dependency_missing",
            retryable=False,
        ) from exc

    try:
        private_key = serialization.load_pem_private_key(
            settings.jwt_private_key.encode("utf-8"),
            password=None,
        )
    except (TypeError, ValueError) as exc:
        raise WeatherRequestError(
            "weather_jwt_private_key_invalid",
            retryable=False,
        ) from exc
    if not isinstance(private_key, Ed25519PrivateKey):
        raise WeatherRequestError(
            "weather_jwt_private_key_invalid",
            retryable=False,
        )

    issued_at = int(time()) - 30
    header = {"alg": "EdDSA", "kid": settings.jwt_key_id}
    payload = {
        "iss": settings.jwt_issuer,
        "sub": settings.jwt_project_id,
        "iat": issued_at,
        "exp": issued_at + 900,
    }
    signing_input = ".".join(
        (
            _base64url(json.dumps(header, separators=(",", ":")).encode()),
            _base64url(json.dumps(payload, separators=(",", ":")).encode()),
        )
    )
    signature = private_key.sign(signing_input.encode("ascii"))
    token = f"{signing_input}.{_base64url(signature)}"
    return {"Authorization": f"Bearer {token}"}


def _parse_weather_payload(
    payload: Any,
    settings: WeatherSettings,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("weather_response_invalid")
    metadata = payload.get("metadata")
    condition = payload.get("condition")
    temperature = payload.get("temperature")
    feels_like = payload.get("feelsLike")
    wind = payload.get("wind")
    precipitation = payload.get("precipitation")
    condition_value = (
        condition.get("text").strip()
        if isinstance(condition, dict)
        and isinstance(condition.get("text"), str)
        and condition["text"].strip()
        else None
    )
    if condition_value is not None and len(condition_value) > 80:
        raise ValueError("weather_response_invalid")
    temperature_value = (
        _optional_number(temperature.get("value"))
        if isinstance(temperature, dict)
        else None
    )
    temperature_unit = (
        temperature.get("unit")
        if isinstance(temperature, dict)
        and isinstance(temperature.get("unit"), str)
        and len(temperature["unit"]) <= 16
        else None
    )
    if condition_value is None and temperature_value is None:
        raise ValueError("weather_response_invalid")

    feels_like_value = None
    feels_like_unit = temperature_unit or ""
    if isinstance(feels_like, dict):
        feels_like_value = _optional_number(feels_like.get("value"))
        feels_like_unit = feels_like.get("unit", temperature_unit)
        if not isinstance(feels_like_unit, str) or len(feels_like_unit) > 16:
            feels_like_unit = temperature_unit or ""

    humidity = _optional_number(payload.get("humidity"))
    if humidity is not None and not 0 <= humidity <= 1:
        humidity = None
    attribution_values = (
        metadata.get("attributions", [])
        if isinstance(metadata, dict)
        else []
    )
    if (
        not isinstance(attribution_values, list)
        or len(attribution_values) > 8
        or any(
            not isinstance(value, str) or len(value) > 512
            for value in attribution_values
        )
    ):
        raise ValueError("weather_response_invalid")

    condition_code = (
        str(condition.get("code"))
        if isinstance(condition, dict) and condition.get("code") is not None
        else None
    )
    precipitation_type = (
        str(precipitation.get("type") or "unknown")
        if isinstance(precipitation, dict)
        else "unknown"
    )
    valid_time = str(payload.get("obsTime") or payload.get("validTime") or "")
    if (
        (condition_code is not None and len(condition_code) > 32)
        or len(precipitation_type) > 32
        or len(valid_time) > 64
    ):
        raise ValueError("weather_response_invalid")

    return {
        "enabled": True,
        "available": True,
        "condition": condition_value,
        "condition_code": condition_code,
        "temperature": temperature_value,
        "temperature_unit": temperature_unit,
        "feels_like": feels_like_value,
        "feels_like_unit": feels_like_unit,
        "humidity": humidity,
        "wind_scale": (
            _optional_number(wind.get("scale"))
            if isinstance(wind, dict)
            else None
        ),
        "precipitation_type": precipitation_type,
        "valid_time": valid_time,
        "fetched_at_epoch_ms": int(time() * 1000),
        "location_label": settings.location_label,
        "latitude": settings.latitude,
        "longitude": settings.longitude,
        "attributions": attribution_values,
    }


def _optional_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    result = float(value)
    return result if isfinite(result) else None


def _format_coordinate(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _retry_after_seconds(value: str | None) -> int | None:
    if not value or not value.isdecimal():
        return None
    return min(max(int(value), 60), 24 * 60 * 60)


def _is_significant_change(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
) -> bool:
    if (
        previous.get("available") is not True
        or current.get("available") is not True
        or previous.get("latitude") != current.get("latitude")
        or previous.get("longitude") != current.get("longitude")
    ):
        return False
    previous_temperature = _optional_number(previous.get("temperature"))
    current_temperature = _optional_number(current.get("temperature"))
    return (
        previous.get("condition_code") != current.get("condition_code")
        or previous.get("precipitation_type") != current.get("precipitation_type")
        or (
            previous_temperature is not None
            and current_temperature is not None
            and abs(previous_temperature - current_temperature) >= 3
        )
    )


def _weather_change_message(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
) -> str:
    details: list[str] = []
    previous_condition = previous.get("condition")
    current_condition = current.get("condition")
    if (
        isinstance(previous_condition, str)
        and previous_condition
        and isinstance(current_condition, str)
        and current_condition
        and previous_condition != current_condition
    ):
        details.append(f"天气从{previous_condition}转为{current_condition}")
    elif isinstance(current_condition, str) and current_condition:
        details.append(f"当前天气为{current_condition}")

    previous_temperature = previous.get("temperature")
    current_temperature = current.get("temperature")
    temperature_unit = str(current.get("temperature_unit") or "")
    if isinstance(current_temperature, int | float) and not isinstance(
        current_temperature,
        bool,
    ):
        current_value = f"{current_temperature:g}{temperature_unit}"
        if (
            isinstance(previous_temperature, int | float)
            and not isinstance(previous_temperature, bool)
            and abs(previous_temperature - current_temperature) >= 3
        ):
            previous_value = f"{previous_temperature:g}{temperature_unit}"
            details.append(f"气温从{previous_value}变化到{current_value}")
        else:
            details.append(f"当前气温为{current_value}")

    if previous.get("precipitation_type") != current.get("precipitation_type"):
        details.append("降水情况发生变化")
    if current.get("valid_time"):
        details.append(f"观测时间为{current['valid_time']}")
    return "天气出现了明显变化。" + "；".join(details)


def _configuration_message(error: WeatherConfigurationError) -> str:
    if error.code == "settings_value_too_long":
        return (
            "天气密钥长度超出限制"
            if error.field in {"api_key", "jwt_private_key"}
            else "天气配置项长度超出限制"
        )
    messages = {
        "weather_api_host_invalid": "请输入和风天气控制台提供的专属 API Host",
        "weather_auth_method_invalid": "认证方式无效",
        "weather_coordinate_invalid": "经纬度无效，请填写范围内且最多两位小数的坐标",
        "settings_value_required": "天气配置尚未填写完整",
        "weather_refresh_interval_invalid": "天气刷新间隔须为 10 到 30 分钟",
        "settings_value_invalid": "天气配置格式无效",
    }
    field_messages = {
        "api_key": "请填写和风天气 API Key",
        "jwt_key_id": "请填写和风天气 JWT 凭据 ID",
        "jwt_issuer": "请填写和风天气开发者 ID",
        "jwt_project_id": "请填写和风天气项目 ID",
        "jwt_private_key": "请填写和风天气 Ed25519 私钥",
        "latitude": "请填写有效纬度",
        "longitude": "请填写有效经度",
    }
    return field_messages.get(error.field, messages.get(error.code, "天气配置无效"))


def _request_error_message(error: Exception) -> str:
    code = str(error)
    messages = {
        "weather_http_400": "和风天气拒绝了请求参数，请检查配置",
        "weather_http_401": "和风天气认证失败，请检查凭据",
        "weather_http_403": "和风天气拒绝了请求，请检查项目权限",
        "weather_http_429": "和风天气请求受限，自动请求暂缓",
        "weather_response_invalid": "和风天气返回的数据格式无效",
        "weather_response_too_large": "和风天气响应超过大小限制",
        "weather_jwt_dependency_missing": "AstrBot 环境缺少 cryptography 依赖",
        "weather_jwt_private_key_invalid": "和风天气 JWT 私钥格式无效",
    }
    if code in messages:
        return messages[code]
    if code.startswith("weather_http_"):
        return f"和风天气请求失败（HTTP {code.removeprefix('weather_http_')}）"
    if isinstance(error, aiohttp.ClientError | asyncio.TimeoutError):
        return "连接和风天气失败，将稍后重试"
    return "天气更新失败，将稍后重试"


__all__ = [
    "WEATHER_FEATURE",
    "WeatherConfigurationError",
    "WeatherRuntime",
    "validate_weather_settings",
]
