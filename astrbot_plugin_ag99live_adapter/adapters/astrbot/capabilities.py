"""AstrBot capability callbacks used by the neutral Provider bridge."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from astrbot.api import logger

from ...providers.contracts import (
    AudioArtifact,
    ProviderFailure,
    SttResult,
    SttSessionOptions,
    TtsRequest,
)
from .provider_bridge import ProviderBridgeError


RecognizeAudio = Callable[[str, bytes, SttSessionOptions], Awaitable[SttResult | str]]


class AstrBotCapabilityBinding:
    """Bind existing AstrBot providers without exposing them to the runtime core."""

    def __init__(
        self,
        *,
        plugin_context: Any,
        recognize_audio: RecognizeAudio,
        resolve_tts_provider: Callable[[str], Any] | None = None,
    ) -> None:
        self._plugin_context = plugin_context
        self._recognize_audio = recognize_audio
        self._resolve_tts_provider = resolve_tts_provider

    async def recognize_audio(
        self,
        stream_id: str,
        pcm_bytes: bytes,
        options: SttSessionOptions,
    ) -> SttResult | str:
        return await self._recognize_audio(stream_id, pcm_bytes, options)

    async def synthesize_tts(self, request: TtsRequest) -> AudioArtifact:
        event = request.metadata.get("event")
        umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
        provider = (
            self._resolve_tts_provider(umo)
            if self._resolve_tts_provider is not None
            else None
        )
        if self._resolve_tts_provider is None:
            get_provider = getattr(self._plugin_context, "get_using_tts_provider", None)
            provider = get_provider(umo=umo or None) if callable(get_provider) else None
        if provider is None:
            raise ProviderBridgeError(
                ProviderFailure(
                    provider="astrbot.tts",
                    request_id=request.request_id,
                    code=(
                        "tts_provider_unavailable"
                        if self._resolve_tts_provider is not None
                        else "tts_provider_registry_unavailable"
                    ),
                    message=(
                        "No AstrBot TTS provider is configured for this session."
                        if self._resolve_tts_provider is not None
                        else "AstrBot TTS provider registry is unavailable."
                    ),
                    turn_id=request.turn_id,
                    message_id=request.message_id,
                )
            )
        audio_path = await provider.get_audio(request.text)
        normalized_path = str(audio_path or "").strip()
        if not normalized_path:
            raise ProviderBridgeError(
                ProviderFailure(
                    provider="astrbot.tts",
                    request_id=request.request_id,
                    code="tts_audio_path_missing",
                    message="AstrBot TTS returned an empty audio path.",
                    turn_id=request.turn_id,
                    message_id=request.message_id,
                )
            )
        suffix = Path(normalized_path).suffix.lower().lstrip(".")
        return AudioArtifact(
            artifact_id=request.request_id,
            uri=normalized_path,
            format=f"audio/{suffix}" if suffix else "audio/wav",
        )

    async def cancel_tts(self, request_id: str) -> None:
        logger.debug("WIRING tts_provider_cancel request_id=%s", request_id)

__all__ = ["AstrBotCapabilityBinding"]
