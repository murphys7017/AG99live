from __future__ import annotations

import asyncio
import importlib
import json
import sys
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("small_is_primary", [False, True])
def test_motion_providers_share_one_prompt_and_output_contract(
    install_fake_astrbot,
    monkeypatch,
    small_is_primary,
) -> None:
    install_fake_astrbot()
    monkeypatch.setitem(
        sys.modules, "astrbot.core.utils.astrbot_path",
        SimpleNamespace(get_astrbot_config_path=lambda: ""),
    )
    module = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion.independent"
    )
    requests: list[dict[str, object]] = []
    both_requests_started = asyncio.Event()
    shadow_candidate_recorded = asyncio.Event()
    samples: list[dict[str, object]] = []

    class Provider:
        def __init__(self, name: str) -> None:
            self.name = name

        def get_model(self):
            return self.name

    manual = Provider("deepseek-flash")
    small = Provider("local-motion-model:latest")
    primary, shadow = (small, manual) if small_is_primary else (manual, small)
    context = module.IndependentMotionContext(
        current_user_text="请安慰我",
        contexts=({"role": "user", "content": "最近很累"},),
        capability_payload={"axes": []},
        runtime_payload={"recent_executed_motions": []},
        reference_diagnostics=(),
    )
    runtime_state = SimpleNamespace(
        independent_motion_provider_id=primary.name,
        independent_motion_shadow_enabled=True,
        independent_motion_shadow_provider_id=shadow.name,
        independent_motion_shadow_timeout_seconds=5.0,
        selected_independent_motion_shadow_provider=shadow,
        supports_text_chat_stream=lambda _provider: True,
        motion_tuning_fewshot_enabled=False,
        plugin_context=object(),
        motion_lab_recorder=object(),
    )
    bundle = SimpleNamespace(runtime_state=runtime_state)

    class Event:
        message_str = "请安慰我"

        def get_extra(self, key: str, default=None):
            return {
                "_turn_id": "turn-1",
                "_interaction_persona_segment_stream_active": True,
            }.get(key, default)

    timed_steps = [{"axis_values": {"head_pitch": 65}, "ms": 220}]

    async def request_text(provider, **kwargs):
        requests.append({"provider": provider, **kwargs})
        if len(requests) == 2:
            both_requests_started.set()
        await asyncio.wait_for(both_requests_started.wait(), timeout=1)
        return '[{"ms":220,"head_pitch":65}]', "stream"

    def record_sample(_recorder, **kwargs):
        samples.append(kwargs)
        if (
            kwargs["record_stage"] == "motion_candidate"
            and kwargs["motion"].get("candidate_role") == "shadow"
        ):
            shadow_candidate_recorded.set()
        return True

    monkeypatch.setattr(module, "_request_motion_provider_text", request_text)
    monkeypatch.setattr(module, "_build_motion_capability_prompt_payload", lambda value: value)
    monkeypatch.setattr(module, "_motion_guidance_for_prompt", lambda *_args: {})
    monkeypatch.setattr(
        module,
        "normalize_motion_arguments_payload",
        lambda record, *_args, **_kwargs: (
            {"schema_version": "engine.motion_intent.v4", "motion_steps": record["motion_steps"]},
            "ok",
        ),
    )
    monkeypatch.setattr(module, "record_persona_motion_sample", record_sample)
    monkeypatch.setattr(module, "resolve_persona_delivery_mode", lambda _event: "M2_olv_incremental")
    monkeypatch.setattr(module, "resolve_persona_core_turn_id", lambda _event: "core-turn-1")
    async def run() -> None:
        shadow_tasks: set[asyncio.Task] = set()
        result = await module.generate_independent_motion(
            Event(),
            bundle,
            provider=primary,
            assistant_text="",
            prepared_context=context,
            segment_intent={"actions": [], "tendency": {}},
            persona_result_id="result-1",
            segment_index=0,
            segment_message_id="segment-1",
            shadow_tasks=shadow_tasks,
        )
        await asyncio.wait_for(shadow_candidate_recorded.wait(), timeout=1)
        if shadow_tasks:
            await asyncio.gather(*tuple(shadow_tasks))

        assert result.motion_payload == {
            "schema_version": "engine.motion_intent.v4",
            "motion_steps": timed_steps,
            "expression_intensity": {
                "level": 0,
                "peak_score": 0,
                "primary_travel_percent": 0,
                "secondary_travel_percent": 0,
            },
        }
        assert len(requests) == 2
        primary_request = next(item for item in requests if item["provider"] is primary)
        shadow_request = next(item for item in requests if item["provider"] is shadow)
        general = next(item for item in requests if item["provider"] is manual)
        small_request = next(item for item in requests if item["provider"] is small)
        assert general["system_prompt"] == small_request["system_prompt"]
        assert general["prompt"] == small_request["prompt"]
        assert "参数说明：" in general["system_prompt"]
        assert "motion_guidance" in json.loads(general["prompt"])
        assert {
            item["input_context"]["motion_request"]["prompt_format"]
            for item in samples
        } == {"timed_ms"}
        assert primary_request["contexts"] == shadow_request["contexts"]
        assert callable(primary_request["on_complete_json"])
        assert shadow_request["on_complete_json"] is None
        assert any(
            item["record_stage"] == "motion_result"
            and item["motion"]["candidate_role"] == "primary"
            and item["motion"]["provider_final"] is True
            for item in samples
        )
        assert any(
            item["record_stage"] == "motion_candidate"
            and item["motion"]["candidate_role"] == "shadow"
            and item["motion"]["provider_final"] is False
            for item in samples
        )

    asyncio.run(run())


def test_motion_dataset_keeps_shadow_output_as_candidate_only() -> None:
    from tools.persona_motion_dataset import _merge_snapshots

    identity = {
        "turn_id": "turn-1",
        "core_turn_id": "core-turn-1",
        "persona_result_id": "result-1",
        "segment_index": 0,
        "segment_count": 1,
        "segment_message_id": "segment-1",
    }
    persona_segment = {
        "speech": "我会陪着你。",
        "speech_state": "ready",
        "actions": [],
        "tendency": {},
    }
    primary_input = {
        "user_text": "请安慰我",
        "recent_context": [],
        "motion_request": {
            "provider_id": "deepseek-provider",
            "candidate_role": "primary",
            "prompt": "same prompt",
        },
    }
    shadow_input = {
        **primary_input,
        "motion_request": {
            "provider_id": "spark-v5-provider",
            "candidate_role": "shadow",
            "prompt": "same prompt",
        },
    }

    def event(event_id, stage, input_context, motion):
        return {
            "id": event_id,
            "created_at": event_id,
            "event_type": "motion.persona_sample.v1",
            "source_route": "independent_motion",
            "raw": {
                "sample_schema": "ag99live.persona_motion_sample.v1",
                "record_stage": stage,
                "identity": identity,
                "delivery": {"mode": "M2_olv_incremental"},
                "input": input_context,
                "persona_segment": persona_segment,
                "motion": motion,
            },
            "phase": stage,
        }

    merged = _merge_snapshots(
        [
            event(
                "1-primary-request",
                "motion_request",
                primary_input,
                {"status": "requested", "candidate_role": "primary"},
            ),
            event(
                "2-shadow-request",
                "motion_request",
                shadow_input,
                {"status": "requested", "candidate_role": "shadow"},
            ),
            event(
                "3-primary-result",
                "motion_result",
                primary_input,
                {
                    "provider_id": "deepseek-provider",
                    "candidate_role": "primary",
                    "provider_final": True,
                    "status": "provider_normalized",
                    "accepted_payload": {"motion_steps": [{"axis_values": {"head_pitch": 65}, "ms": 220}]},
                },
            ),
            event(
                "4-shadow-candidate",
                "motion_candidate",
                shadow_input,
                {
                    "provider_id": "spark-v5-provider",
                    "candidate_role": "shadow",
                    "provider_final": False,
                    "status": "shadow_provider_normalized",
                    "accepted_payload": {"motion_steps": [{"axis_values": {"head_pitch": 35}, "ms": 220}]},
                    "raw_output": "shadow raw JSON",
                },
            ),
        ]
    )

    assert merged["collection_status"] == "closed"
    assert merged["final_payload"] == {"motion_steps": [{"axis_values": {"head_pitch": 65}, "ms": 220}]}
    assert merged["input"]["motion_request"]["provider_id"] == "deepseek-provider"
    assert merged["provider_candidates"] == [
        {
            "provider_update_index": None,
            "provider_id": "spark-v5-provider",
            "candidate_role": "shadow",
            "status": "shadow_provider_normalized",
            "accepted_payload": {"motion_steps": [{"axis_values": {"head_pitch": 35}, "ms": 220}]},
            "raw_output": "shadow raw JSON",
            "generation_elapsed_ms": None,
            "provider_elapsed_ms": None,
            "provider_started_at_epoch_ms": None,
            "reason": None,
            "provider_final": False,
        }
    ]
