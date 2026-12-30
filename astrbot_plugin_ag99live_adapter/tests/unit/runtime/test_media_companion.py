from __future__ import annotations

from types import SimpleNamespace

import pytest

from astrbot_plugin_ag99live_adapter.features.media import MediaCompanionRuntime


class _Context:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []
        self.states: list[dict[str, object]] = []

    def subscribe_event(self, _kind, _handler):
        return lambda: None

    def set_state(self, _key, value, *, ttl_seconds):
        self.states.append({"value": value, "ttl_seconds": ttl_seconds})
        return None

    async def send_message(self, text, *, purpose, dedup_key, cooldown_seconds):
        self.sent.append(
            {
                "text": text,
                "purpose": purpose,
                "dedup_key": dedup_key,
                "cooldown_seconds": cooldown_seconds,
            }
        )
        return SimpleNamespace(accepted=True)


def _state(
    state: str,
    observed_at_epoch_ms: int,
    *,
    title: str = "Example",
) -> dict[str, object]:
    return {
        "available": True,
        "state": state,
        "session_id": "browser",
        "track": {
            "title": title,
            "artist": "Artist",
            "album": "Album",
        },
        "observed_at_epoch_ms": observed_at_epoch_ms,
    }


async def _feed(runtime, state):
    await runtime._on_media_state(SimpleNamespace(payload=state))


@pytest.mark.asyncio
async def test_unknown_to_playing_does_not_trigger_resume() -> None:
    context = _Context()
    runtime = MediaCompanionRuntime(
        get_settings=lambda: {
            "enabled": True,
            "proactive_enabled": True,
            "notify_on_track_change": False,
            "notify_on_playback_resume": True,
            "cooldown_seconds": 300,
        }
    )
    await runtime.start(context)

    await _feed(runtime, _state("unknown", 1))
    await _feed(runtime, _state("unknown", 2))
    await _feed(runtime, _state("playing", 3))
    await _feed(runtime, _state("playing", 4))

    assert context.sent == []


@pytest.mark.asyncio
async def test_paused_to_playing_triggers_one_resume() -> None:
    context = _Context()
    runtime = MediaCompanionRuntime(
        get_settings=lambda: {
            "enabled": True,
            "proactive_enabled": True,
            "notify_on_track_change": False,
            "notify_on_playback_resume": True,
            "cooldown_seconds": 300,
        }
    )
    await runtime.start(context)

    await _feed(runtime, _state("paused", 1))
    await _feed(runtime, _state("paused", 2))
    await _feed(runtime, _state("playing", 3))
    await _feed(runtime, _state("playing", 4))

    assert len(context.sent) == 1
    assert context.sent[0]["purpose"] == "系统媒体恢复播放"
    assert context.sent[0]["cooldown_seconds"] == 300


@pytest.mark.asyncio
async def test_track_change_and_resume_share_media_cooldown_key() -> None:
    context = _Context()
    runtime = MediaCompanionRuntime(
        get_settings=lambda: {
            "enabled": True,
            "proactive_enabled": True,
            "notify_on_track_change": True,
            "notify_on_playback_resume": True,
            "cooldown_seconds": 300,
        }
    )
    await runtime.start(context)

    await _feed(runtime, _state("playing", 1, title="First"))
    await _feed(runtime, _state("playing", 2, title="First"))
    await _feed(runtime, _state("playing", 3, title="Second"))
    await _feed(runtime, _state("playing", 4, title="Second"))
    await _feed(runtime, _state("paused", 5, title="Second"))
    await _feed(runtime, _state("paused", 6, title="Second"))
    await _feed(runtime, _state("playing", 7, title="Second"))
    await _feed(runtime, _state("playing", 8, title="Second"))

    assert [item["purpose"] for item in context.sent] == [
        "系统媒体曲目发生变化",
        "系统媒体恢复播放",
    ]
    assert context.sent[0]["dedup_key"] == context.sent[1]["dedup_key"]
