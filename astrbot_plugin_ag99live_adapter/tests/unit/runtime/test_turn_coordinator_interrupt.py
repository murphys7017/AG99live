from __future__ import annotations

import asyncio
import sys
import types


async def _noop_async(*_args, **_kwargs) -> None:
    return None


def _observation_window_stub():
    return types.SimpleNamespace(
        note_input=lambda: None,
        note_output_finished=lambda *_: None,
        reset=lambda: None,
    )


def _pre_action_stub():
    return types.SimpleNamespace(
        begin=_noop_async,
        cancel=_noop_async,
        reset=lambda: None,
        trigger=lambda *_args, **_kwargs: None,
    )


def test_vad_speech_start_cancels_idle_request_without_interrupting_turn(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    install_fake_astrbot()
    components_module = types.ModuleType("astrbot.api.message_components")
    components_module.Image = type("Image", (), {})
    components_module.Plain = type("Plain", (), {})
    components_module.Record = type("Record", (), {})
    monkeypatch.setitem(sys.modules, "astrbot.api.message_components", components_module)
    from astrbot_plugin_ag99live_adapter.runtime.turn_coordinator import (
        TurnCoordinator,
    )

    async def run_case() -> None:
        interrupted_turns: list[str] = []
        cancelled_passive_requests: list[bool] = []
        session_state = types.SimpleNamespace(current_turn_id="dialogue:turn-1")
        runtime = types.SimpleNamespace(
            session_state=session_state,
            _require_turn_id_value=TurnCoordinator._require_turn_id_value,
            _active_vad_turn_by_capture_turn={},
            _events_by_turn_id={},
            _active_speech_capture_turns=set(),
            _passive_behavior_interrupt_handler=None,
            _input_preparation=None,
            observation_window=_observation_window_stub(),
        )

        async def interrupt_turn(turn_id: str) -> None:
            interrupted_turns.append(turn_id)
            session_state.current_turn_id = None

        async def cancel_passive_request() -> None:
            cancelled_passive_requests.append(True)

        runtime._turn_lock = asyncio.Lock()
        runtime._interrupt_passive_work = types.MethodType(
            TurnCoordinator._interrupt_passive_work, runtime
        )
        runtime._handle_interrupt_signal = interrupt_turn
        runtime._passive_behavior_interrupt_handler = cancel_passive_request
        await TurnCoordinator._handle_vad_speech_started(runtime, "capture-1")

        assert interrupted_turns == []
        assert cancelled_passive_requests == [True]
        assert runtime._active_speech_capture_turns == {"capture-1"}

        await TurnCoordinator._handle_vad_speech_ended(runtime, "capture-1")
        assert not runtime._active_speech_capture_turns

        async def abort_visible_turn(*, turn_id: str, reason: str) -> None:
            assert reason == "interrupted"
            interrupted_turns.append(turn_id)

        runtime.abort_turn_from_backend = abort_visible_turn
        runtime._events_by_turn_id[session_state.current_turn_id] = object()
        await TurnCoordinator._handle_vad_speech_started(runtime, "another-capture")
        assert interrupted_turns == ["dialogue:turn-1"]
        assert runtime._active_speech_capture_turns == {"another-capture"}

    asyncio.run(run_case())
