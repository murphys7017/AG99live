from __future__ import annotations

import asyncio
import importlib
import sys
import types

import pytest


def _install_message_component_stubs(monkeypatch):
    components_module = types.ModuleType("astrbot.api.message_components")

    class Plain:
        def __init__(self, text: str) -> None:
            self.text = text

    class Image:
        def __init__(self, file: str) -> None:
            self.file = file

    class Record:
        def __init__(self, file: str, text: str) -> None:
            self.file = file
            self.text = text

    components_module.Plain = Plain
    components_module.Image = Image
    components_module.Record = Record
    monkeypatch.setitem(sys.modules, "astrbot.api.message_components", components_module)
    return Plain


def _motion_plan_service(axis_count: int = 1):
    from astrbot_plugin_ag99live_adapter.motion.compiler import MotionPlanService

    axes = []
    for index in range(axis_count):
        axis_id = "head_yaw" if index == 0 else f"axis_{index}"
        parameter_id = "ParamAngleX" if index == 0 else f"ParamTest{index}"
        axes.append(
            {
                "id": axis_id,
                "control_role": "primary",
                "semantic_group": "head",
                "neutral": 0,
                "value_range": [-100, 100],
                "soft_range": [-5, 5],
                "strong_range": [-80, 80],
                "dynamics": {
                    "max_velocity": 100,
                    "max_acceleration": 300,
                    "max_speech_offset_ratio": 0.1,
                },
                "parameter_bindings": [
                    {
                        "parameter_id": parameter_id,
                        "input_range": [-100, 100],
                        "output_range": [-30, 30],
                        "default_weight": 1,
                        "invert": False,
                    }
                ],
            }
        )
    profile = {
        "schema_version": "ag99.semantic_axis_profile.v3",
        "profile_id": "profile-1",
        "model_id": "model-1",
        "source_hash": "test-profile",
        "revision": 1,
        "axes": axes,
        "relation_graph": {
            "schema_version": "ag99.semantic_axis_relation_graph.v1",
            "edges": [],
        },
    }
    return MotionPlanService(
        get_profile_snapshot=lambda: profile,
        get_settings_snapshot=lambda: {
            "motion_engine_intensity_scale": {"value": "1.0"}
        },
    )


@pytest.mark.parametrize("motion_reason", ["independent_segment_work_missing", "motion_timeout"])
def test_failed_persona_motion_delivers_audio_and_plain_echo(
    install_fake_astrbot, monkeypatch, motion_reason,
) -> None:
    install_fake_astrbot()
    Plain = _install_message_component_stubs(monkeypatch)
    Record = sys.modules["astrbot.api.message_components"].Record
    importlib.reload(importlib.import_module(
        "astrbot_plugin_ag99live_adapter.runtime.message_utils"
    ))
    module = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.runtime.output_segment_coordinator"
    )
    module = importlib.reload(module)
    emitted = []

    async def send_json(envelope):
        emitted.append(envelope)
        return True

    async def finish_turn(**kwargs):
        pass

    coordinator = module.OutputSegmentCoordinator(
        runtime_state=types.SimpleNamespace(),
        motion_plan_service=_motion_plan_service(),
        media_service=types.SimpleNamespace(
            cache_audio_file=lambda path: (path, "http://example.test/audio.wav")
        ),
        chat_buffer=types.SimpleNamespace(add=lambda *args: None),
        speaker_name="assistant",
        send_json=send_json,
        observations=types.SimpleNamespace(
            record_motion_slot=lambda *args, **kwargs: None,
            record_motion_lab_raw_event=lambda **kwargs: None,
            motion_lab_chat_context=lambda: [],
        ),
        is_turn_terminal=lambda turn_id: False,
        finish_turn=finish_turn,
        mark_turn_timing=lambda *args: None,
    )
    extras = {
        "logical_message_id": "segment-1",
        "logical_segment_index": 0,
        "metadata": {
            "ag99live_motion_schedule": {
                "scheduled": False,
                "source": "independent_provider",
                "persona_segmented": True,
                "reason": "motion_payload_missing",
                "motion_resolution_reason": "independent_segment_work_missing",
            }
        },
    }

    if motion_reason == "motion_timeout":
        extras["metadata"]["ag99live_motion_schedule"] = {
            "scheduled": True,
            "source": "independent_provider",
            "persona_segmented": True,
            "persona_motion_failure_reasons": {"0": motion_reason},
        }

    async def run_case():
        await coordinator.emit_message_chain(
            [Record("audio.wav", "服务暂不可用")],
            turn_id="turn-1",
            platform_extras={
                **extras, "persona_segment_index": 0, "persona_segment_count": 1,
            },
        )
        await coordinator.emit_message_chain(
            [Plain("服务暂不可用")], turn_id="turn-1", platform_extras=extras,
        )
        with pytest.raises(ValueError, match="output_segment_persona_count_conflict"):
            await coordinator.emit_message_chain(
                [Plain("服务暂不可用")],
                turn_id="turn-1",
                platform_extras={
                    **extras, "persona_segment_index": 0, "persona_segment_count": 2,
                },
            )
        await coordinator.finalize_output_segment(
            turn_id="turn-1", message_id="segment-1",
        )
        await coordinator.emit_message_chain(
            [Plain("streamed")],
            turn_id="turn-2",
            platform_extras={
                "logical_message_id": "stream-segment-0",
                "logical_segment_index": 0,
                "persona_segment_index": 0,
                "persona_streaming": True,
                "metadata": {
                    "ag99live_motion_schedule": {
                        "scheduled": True,
                        "source": "independent_provider",
                        "persona_segmented": True,
                        "persona_motion_failure_reasons": {"0": "motion_timeout"},
                    }
                },
            },
        )
        await coordinator.finalize_output_segment(
            turn_id="turn-2", message_id="stream-segment-0",
        )

    asyncio.run(run_case())
    segment_events = [
        envelope for envelope in emitted if envelope["type"] == "output.segment"
    ]
    recipe_events = [
        envelope
        for envelope in emitted
        if envelope["type"] == "output.ambient_recipe"
    ]
    assert len(segment_events) == 2
    assert len(recipe_events) == 2
    assert [
        (envelope["turn_id"], envelope["message_id"], envelope["payload"]["recipe_id"])
        for envelope in recipe_events
    ] == [
        ("turn-1", "segment-1", "calm_companion"),
        ("turn-2", "stream-segment-0", "calm_companion"),
    ]
    assert emitted.index(recipe_events[0]) < emitted.index(segment_events[0])
    assert emitted.index(recipe_events[1]) < emitted.index(segment_events[1])
    assert segment_events[0]["payload"]["text"] == {
        "state": "present", "content": "服务暂不可用",
    }
    assert segment_events[0]["payload"]["audio"]["state"] == "present"
    assert segment_events[0]["payload"]["motion"] == {
        "state": "failed",
        "reason": f"motion_schedule_failed:{motion_reason}",
    }
    assert segment_events[1]["payload"]["text"] == {
        "state": "present", "content": "streamed",
    }
    assert segment_events[1]["payload"]["motion"] == {
        "state": "failed",
        "reason": "motion_schedule_failed:motion_timeout",
    }


@pytest.mark.parametrize("segmented_motion", [True, False])
def test_finalized_segments_flush_in_logical_message_order(
    install_fake_astrbot,
    monkeypatch,
    segmented_motion,
) -> None:
    install_fake_astrbot()
    Plain = _install_message_component_stubs(monkeypatch)
    importlib.reload(importlib.import_module(
        "astrbot_plugin_ag99live_adapter.runtime.message_utils"
    ))
    module = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.runtime.output_segment_coordinator"
    )
    module = importlib.reload(module)
    emitted: list[dict] = []

    async def send_json(envelope: dict) -> bool:
        emitted.append(envelope)
        return True

    class MediaService:
        def cache_audio_file(self, path: str) -> tuple[str, str]:
            return path, f"http://example.test/{path}"

    class ChatBuffer:
        def add(self, role: str, text: str) -> None:
            del role, text

    class Observations:
        def record_motion_slot(self, motion_slot: dict, *, source: str) -> None:
            del motion_slot, source

        def record_motion_lab_raw_event(self, **kwargs) -> None:
            del kwargs

        def motion_lab_chat_context(self) -> list:
            return []

    async def finish_turn(**kwargs) -> None:
        del kwargs

    def persona_motion_objects() -> list[dict]:
        objects = [
            {
                "type": "ag99live.motion_payload",
                "motion_payload": {
                    "schema_version": "engine.motion_intent.v4",
                    "profile_id": "profile-1",
                    "profile_revision": 1,
                    "model_id": "model-1",
                    "intent_tags": [f"segment_{index}"],
                    "motion_steps": [{"axis_values": {"head_yaw": 50 + index * 5}, "ms": 400}],
                },
                "mode": "preview",
                "source": "independent_provider",
                "persona_segment_index": index,
                "persona_segment_count": 3,
            }
            for index in (1, 2)
        ]
        if not segmented_motion:
            objects = objects[:1]
            objects[0].pop("persona_segment_index")
            objects[0].pop("persona_segment_count")
        return objects

    def persona_schedule() -> dict:
        return {
            "ag99live_motion_schedule": {
                "scheduled": True,
                "source": "independent_provider",
                "persona_segmented": segmented_motion,
                "reason": "independent_provider_segment_motion_payloads",
            }
        }

    coordinator = module.OutputSegmentCoordinator(
        runtime_state=types.SimpleNamespace(),
        motion_plan_service=_motion_plan_service(),
        media_service=MediaService(),
        chat_buffer=ChatBuffer(),
        speaker_name="assistant",
        send_json=send_json,
        observations=Observations(),
        is_turn_terminal=lambda _turn_id: False,
        finish_turn=finish_turn,
        mark_turn_timing=lambda _turn_id, _key: None,
    )

    async def run_case() -> None:
        await coordinator.emit_message_chain(
            [Plain("")],
            turn_id="turn-1",
            platform_extras={
                "logical_message_id": "segment-0",
                "logical_segment_index": 0,
                "persona_segment_index": 0,
                "persona_segment_count": 3,
                "_ag99live_motion_disabled": True,
                "client_objects": persona_motion_objects(),
                "metadata": persona_schedule(),
            },
        )
        await coordinator.emit_message_chain(
            [Plain("first")],
            turn_id="turn-1",
            platform_extras={
                "logical_message_id": "segment-1",
                "logical_segment_index": 1,
                "persona_segment_index": 1,
                "persona_segment_count": 3,
                "client_objects": persona_motion_objects(),
                "metadata": persona_schedule(),
            },
        )
        await coordinator.emit_message_chain(
            [Plain("second")],
            turn_id="turn-1",
            platform_extras={
                "logical_message_id": "segment-2",
                "logical_segment_index": 2,
                "persona_segment_index": 2,
                "persona_segment_count": 3,
                "client_objects": persona_motion_objects(),
                "metadata": persona_schedule(),
            },
        )
        await coordinator.emit_message_chain(
            [Plain("tagged output")],
            turn_id="turn-1",
            raw_reply_text_override=(
                'tagged output <@anim {"mode":"inline","intent":{}}>'
            ),
            platform_extras={
                "logical_message_id": "segment-3",
                "logical_segment_index": 3,
            },
        )
        await coordinator.finalize_output_segment(
            turn_id="turn-1",
            message_id="segment-2",
        )
        assert emitted == []
        await coordinator.finalize_output_segment(
            turn_id="turn-1",
            message_id="segment-1",
        )
        await coordinator.finalize_output_segment(
            turn_id="turn-1",
            message_id="segment-0",
        )
        await coordinator.finalize_output_segment(
            turn_id="turn-1",
            message_id="segment-3",
        )
        await coordinator.close_turn_output_queue(turn_id="turn-1")

    asyncio.run(run_case())

    segment_events = [
        envelope for envelope in emitted if envelope["type"] == "output.segment"
    ]
    recipe_events = [
        envelope
        for envelope in emitted
        if envelope["type"] == "output.ambient_recipe"
    ]
    delivered_messages = [
        (
            envelope["message_id"],
            envelope["type"],
            envelope.get("payload", {}).get("sequence"),
        )
        for envelope in emitted
        if envelope["type"] in {"output.ambient_recipe", "output.segment"}
    ]
    expected_recipe_segment_ids = ("segment-1", "segment-2", "segment-3")
    expected_deliveries = [
        ("segment-0", "output.segment", 0),
        ("segment-1", "output.ambient_recipe", None),
        ("segment-1", "output.segment", 1),
        ("segment-2", "output.ambient_recipe", None),
        ("segment-2", "output.segment", 2),
        ("segment-3", "output.ambient_recipe", None),
        ("segment-3", "output.segment", 3),
    ]
    assert delivered_messages == expected_deliveries
    assert emitted[-1]["type"] == "control.synth_finished"
    assert emitted[-1]["turn_id"] == "turn-1"
    assert [
        envelope["message_id"] for envelope in recipe_events
    ] == list(expected_recipe_segment_ids)
    assert [envelope["message_id"] for envelope in segment_events] == [
        "segment-0",
        "segment-1",
        "segment-2",
        "segment-3",
    ]
    assert all(
        envelope["turn_id"] == "turn-1"
        and set(envelope["payload"]) == {"recipe_id", "expires_at_epoch_ms"}
        for envelope in recipe_events
    )
    assert segment_events[0]["payload"]["motion"] == {"state": "absent"}
    first_motion = segment_events[1]["payload"]["motion"]
    assert first_motion["message_type"] == "engine.parameter_plan"
    assert first_motion["payload"]["schema_version"] == "engine.parameter_plan.v3"
    assert first_motion["payload"]["profile_id"] == "profile-1"
    assert first_motion["payload"]["profile_revision"] == 1
    if segmented_motion:
        second_motion = segment_events[2]["payload"]["motion"]
        assert second_motion["message_type"] == "engine.parameter_plan"
        assert second_motion["payload"]["schema_version"] == "engine.parameter_plan.v3"
        assert second_motion["payload"]["profile_id"] == "profile-1"
    else:
        assert segment_events[2]["payload"]["motion"] == {"state": "absent"}
    assert segment_events[3]["payload"]["motion"] == {"state": "absent"}
    assert segment_events[0]["payload"]["speech"] == {"state": "absent"}
    coordinator._flushed_segment_keys.add("turn-2|segment-1")
    coordinator.clear_turn("turn-1")

    assert coordinator._flushed_segment_keys == {"turn-2|segment-1"}


def test_motion_slot_serializes_compiled_plan_identity_and_performance_warning(
    install_fake_astrbot,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.runtime.output_segment import (
        PendingOutputSegment,
    )
    from astrbot_plugin_ag99live_adapter.runtime.output_segment_coordinator import (
        OutputSegmentCoordinator,
    )

    async def send_json(_envelope):
        return True

    async def finish_turn(**_kwargs):
        return None

    coordinator = OutputSegmentCoordinator(
        runtime_state=types.SimpleNamespace(),
        motion_plan_service=_motion_plan_service(axis_count=9),
        media_service=types.SimpleNamespace(),
        chat_buffer=types.SimpleNamespace(add=lambda *_args: None),
        speaker_name="assistant",
        send_json=send_json,
        observations=types.SimpleNamespace(
            record_motion_slot=lambda *_args, **_kwargs: None,
            record_motion_lab_raw_event=lambda **_kwargs: None,
            motion_lab_chat_context=lambda: [],
        ),
        is_turn_terminal=lambda _turn_id: False,
        finish_turn=finish_turn,
        mark_turn_timing=lambda *_args: None,
    )
    payload = {
        "schema_version": "engine.motion_intent.v4",
        "model_id": "model-1",
        "profile_id": "profile-1",
        "profile_revision": 1,
        "mode": "expressive",
        "emotion_label": "curious",
        "intent_tags": ["conversation"],
        "motion_steps": [
            {
                "axis_values": {
                    "head_yaw": 30,
                    **{f"axis_{index}": 30 + index for index in range(1, 9)},
                },
                "ms": 400,
            }
        ],
    }
    segment = PendingOutputSegment(
        turn_id="turn-1",
        message_id="message-1",
        semantic_text="A short reply.",
    )
    segment.merge_motion(payload=payload, mode="preview", source="provider")

    source_slot = coordinator.build_motion_slot(segment)
    slot = coordinator.compile_motion_slot(
        segment,
        source_slot,
        {"state": "absent"},
    )

    assert slot["state"] == "present"
    assert slot["message_type"] == "engine.parameter_plan"
    assert slot["payload"]["schema_version"] == "engine.parameter_plan.v3"
    assert (
        slot["payload"]["model_id"],
        slot["payload"]["profile_id"],
        slot["payload"]["profile_revision"],
    ) == ("model-1", "profile-1", 1)
    assert len(slot["payload"]["parameters"]) == 8
    assert slot["payload"]["diagnostics"]["warnings"] == [
        "performance_budget_axes_truncated:1"
    ]


def test_ardy_motion_slot_accepts_more_steps_than_generic_provider(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    install_fake_astrbot()
    _install_message_component_stubs(monkeypatch)
    importlib.reload(importlib.import_module(
        "astrbot_plugin_ag99live_adapter.runtime.message_utils"
    ))
    from astrbot_plugin_ag99live_adapter.runtime.output_segment import (
        PendingOutputSegment,
    )
    module = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.runtime.output_segment_coordinator"
    )
    module = importlib.reload(module)
    OutputSegmentCoordinator = module.OutputSegmentCoordinator

    coordinator = object.__new__(OutputSegmentCoordinator)
    coordinator.motion_plan_service = _motion_plan_service()
    payload = {
        "schema_version": "engine.motion_intent.v4",
        "model_id": "model-1",
        "profile_id": "profile-1",
        "profile_revision": 1,
        "mode": "expressive",
        "intent_tags": ["ardy_body_motion"],
        "motion_steps": [
            {"axis_values": {"head_yaw": index * 5}, "ms": 100}
            for index in range(10)
        ],
    }
    ardy_segment = PendingOutputSegment(
        turn_id="turn-ardy",
        message_id="message-ardy",
        semantic_text="A longer reply.",
    )
    ardy_segment.merge_ardy_dialogue({"intent": payload})
    source_slot = coordinator.build_motion_slot(ardy_segment)
    compiled_slot = coordinator.compile_motion_slot(
        ardy_segment,
        source_slot,
        {"state": "absent"},
    )

    assert source_slot["state"] == "present"
    assert compiled_slot["state"] == "present"
    assert compiled_slot["message_type"] == "engine.parameter_plan"

    provider_segment = PendingOutputSegment(
        turn_id="turn-provider",
        message_id="message-provider",
    )
    provider_segment.merge_motion(payload=payload, mode="expressive", source="provider")
    with pytest.raises(ValueError, match="motion_steps_count_invalid"):
        coordinator.build_motion_slot(provider_segment)
