from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from time import time
from typing import Any

from ..protocol.desktop_media import media_identity
from .contracts import FeatureContext, FeatureDescriptor, FeatureStatus

MEDIA_STATE_EVENT = "desktop.media_state"
MEDIA_STATE_KEY = "media.playback_state"
_STATE_TTL_SECONDS = 30

MEDIA_FEATURE = FeatureDescriptor(
    id="media_companion",
    label="媒体陪伴",
    description="感知系统媒体播放、暂停和切歌，并按配置决定是否主动回应。",
    config_section="media_companion",
)


class MediaCompanionRuntime:
    descriptor = MEDIA_FEATURE

    def __init__(self, *, get_settings) -> None:
        self._get_settings = get_settings
        self._context: FeatureContext | None = None
        self._unsubscribe = None
        self._candidate_signature: tuple[Any, ...] | None = None
        self._candidate_count = 0
        self._stable_signature: tuple[Any, ...] | None = None
        self._last_observed_at_epoch_ms: int | None = None

    async def start(self, context: FeatureContext) -> None:
        self._context = context
        self._unsubscribe = context.subscribe_event(
            MEDIA_STATE_EVENT,
            self._on_media_state,
        )

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._context = None
        self._candidate_signature = None
        self._candidate_count = 0
        self._stable_signature = None
        self._last_observed_at_epoch_ms = None

    async def interrupt(self) -> None:
        return None

    def status(self) -> FeatureStatus:
        settings = self._settings()
        if not bool(settings.get("enabled", True)):
            return FeatureStatus(
                phase="disabled",
                enabled=False,
                available=False,
                message="媒体状态感知已关闭",
            )
        context = self._context
        entry = context.get_state(MEDIA_STATE_KEY) if context else None
        state = entry.value if entry and isinstance(entry.value, Mapping) else None
        if state is None:
            return FeatureStatus(
                phase="waiting",
                enabled=True,
                available=False,
                message="等待桌面端媒体状态",
            )
        updated_at = entry.observed_at_epoch_ms
        if int(time() * 1000) - updated_at > 15_000:
            return FeatureStatus(
                phase="stale",
                enabled=True,
                available=False,
                message="媒体状态超过 15 秒未更新",
                updated_at_epoch_ms=updated_at,
            )
        if not state.get("available"):
            unavailable_reason = state.get("unavailable_reason")
            return FeatureStatus(
                phase="unavailable",
                enabled=True,
                available=False,
                message=(
                    "Windows 当前没有活动媒体会话"
                    if unavailable_reason == "no_active_session"
                    else "Windows 媒体状态采集器不可用"
                ),
                updated_at_epoch_ms=updated_at,
            )
        playback_state = str(state.get("state") or "unknown")
        track = state.get("track")
        title = str(track.get("title") or "").strip() if isinstance(track, Mapping) else ""
        artist = str(track.get("artist") or "").strip() if isinstance(track, Mapping) else ""
        message = {
            "playing": "正在播放",
            "paused": "已暂停",
            "stopped": "已停止",
            "unknown": "媒体状态未知",
        }.get(playback_state, "媒体状态未知")
        if title:
            message += f"：《{title}》"
            if artist:
                message += f" - {artist}"
        return FeatureStatus(
            phase=playback_state,
            enabled=True,
            available=True,
            message=message,
            updated_at_epoch_ms=updated_at,
        )

    async def execute(
        self,
        command_id: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        raise ValueError("feature_command_not_found")

    async def _on_media_state(self, event) -> None:
        context = self._context
        state = event.payload
        if context is None:
            return
        settings = self._settings()
        if not bool(settings.get("enabled", True)):
            self._candidate_signature = None
            self._candidate_count = 0
            self._stable_signature = None
            self._last_observed_at_epoch_ms = None
            return
        observed_at_epoch_ms = state.get("observed_at_epoch_ms")
        if (
            type(observed_at_epoch_ms) is not int
            or (
                self._last_observed_at_epoch_ms is not None
                and observed_at_epoch_ms <= self._last_observed_at_epoch_ms
            )
        ):
            return
        self._last_observed_at_epoch_ms = observed_at_epoch_ms
        context.set_state(
            MEDIA_STATE_KEY,
            dict(state),
            ttl_seconds=_STATE_TTL_SECONDS,
        )

        signature = self._signature(state)
        if signature == self._candidate_signature:
            self._candidate_count += 1
        else:
            self._candidate_signature = signature
            self._candidate_count = 1
        if self._candidate_count < 2 or signature == self._stable_signature:
            return

        if not bool(settings.get("proactive_enabled", False)):
            self._stable_signature = signature
            return

        current_identity = self._identity(state)
        previous_signature = self._stable_signature
        self._stable_signature = signature
        previous_available = bool(previous_signature and previous_signature[0])
        previous_playback_state = (
            str(previous_signature[1]) if previous_signature else "unknown"
        )
        previous_identity = previous_signature[2] if previous_signature else None
        transition: str | None = None
        if (
            previous_signature is not None
            and previous_available
            and state.get("available") is True
            and current_identity is not None
            and previous_identity is not None
            and current_identity != previous_identity
            and bool(settings.get("notify_on_track_change", False))
        ):
            transition = "track_changed"
        elif (
            previous_signature is not None
            and previous_available
            and state.get("available") is True
            # Windows GSMTC can briefly report ``unknown`` while a page or
            # media session is being initialized.  That is not a real pause
            # or stop, so unknown -> playing must not create a resume event.
            and previous_playback_state in {"paused", "stopped"}
            and state.get("state") == "playing"
            and bool(settings.get("notify_on_playback_resume", False))
        ):
            transition = "playback_resumed"
        if transition is None:
            return

        track = state.get("track")
        title = str(track.get("title") or "").strip() if isinstance(track, Mapping) else ""
        artist = str(track.get("artist") or "").strip() if isinstance(track, Mapping) else ""
        if transition == "track_changed":
            text = "用户开始播放新的媒体内容。"
            if title:
                text = f"用户开始播放《{title}》"
                if artist:
                    text += f"（{artist}）"
                text += "。"
            purpose = "系统媒体曲目发生变化"
        else:
            text = "用户恢复了媒体播放。"
            if title:
                text = f"用户恢复播放《{title}》"
                if artist:
                    text += f"（{artist}）"
                text += "。"
            purpose = "系统媒体恢复播放"

        identity_text = json.dumps(current_identity, ensure_ascii=False, separators=(",", ":"))
        dedup_key = hashlib.sha256(
            identity_text.encode()
        ).hexdigest()
        try:
            cooldown_seconds = int(settings.get("cooldown_seconds", 300))
        except (TypeError, ValueError):
            cooldown_seconds = 300
        await context.send_message(
            text,
            purpose=purpose,
            # Track changes and playback resumes for the same media item share
            # one cooldown window.  A new track still gets a different key.
            dedup_key=f"media:{dedup_key}",
            cooldown_seconds=max(60, min(3600, cooldown_seconds)),
        )

    def _settings(self) -> Mapping[str, Any]:
        settings = self._get_settings()
        return settings if isinstance(settings, Mapping) else {}

    @staticmethod
    def _identity(state: Mapping[str, Any] | None) -> tuple[str, ...] | None:
        if state is None or state.get("available") is not True:
            return None
        track = state.get("track")
        if not isinstance(track, Mapping) or not any(
            str(track.get(key) or "").strip()
            for key in ("id", "title", "artist", "album")
        ):
            return None
        identity = media_identity(state)
        return identity

    @classmethod
    def _signature(cls, state: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            state.get("available") is True,
            str(state.get("state") or "unknown"),
            cls._identity(state),
        )


__all__ = ["MEDIA_FEATURE", "MEDIA_STATE_EVENT", "MEDIA_STATE_KEY", "MediaCompanionRuntime"]
