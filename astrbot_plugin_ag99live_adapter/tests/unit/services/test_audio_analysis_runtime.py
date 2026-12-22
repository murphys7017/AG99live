from __future__ import annotations

import asyncio
from typing import Any

from astrbot_plugin_ag99live_adapter.runtime.audio_credit import WINDOW_FRAMES
from astrbot_plugin_ag99live_adapter.services.audio_analysis import (
    AudioAnalysisRuntime,
    AudioStreamIdentity,
)


def test_pcm_stream_accepts_one_full_audio_credit_window() -> None:
    async def run() -> None:
        messages: list[dict[str, Any]] = []
        completed = asyncio.Event()

        async def send_json(message: dict[str, Any]) -> bool:
            messages.append(message)
            if message["payload"]["final"]:
                completed.set()
            return True

        runtime = AudioAnalysisRuntime(send_json)
        identity = AudioStreamIdentity("turn", "message", 0, "stream")
        pcm = bytes(1200)
        sample_offset = 0
        runtime.start_pcm_stream(identity, sample_rate=32_000)
        try:
            for _ in range(WINDOW_FRAMES):
                assert runtime.submit_pcm16le(
                    identity,
                    sample_offset=sample_offset,
                    pcm16le=pcm,
                )
                sample_offset += len(pcm) // 2

            runtime.finish_pcm_stream(identity)
            await asyncio.wait_for(completed.wait(), timeout=5)

            final_payload = messages[-1]["payload"]
            assert final_payload["final"] is True
            assert final_payload["status"] == "ready"
            assert not any(
                message["payload"]["status"] == "unavailable"
                for message in messages
            )
        finally:
            await runtime.close()

    asyncio.run(run())
