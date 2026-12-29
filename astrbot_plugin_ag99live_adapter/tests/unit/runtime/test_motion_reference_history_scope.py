from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace
from typing import Any


def test_recent_motion_history_only_reuses_the_active_profile(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    install_fake_astrbot()
    monkeypatch.setitem(
        sys.modules,
        "astrbot.core.utils.astrbot_path",
        SimpleNamespace(get_astrbot_config_path=lambda: ""),
    )
    prompt_context = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion.prompt_context"
    )
    history = [
        {
            "model_id": "model-a",
            "profile_id": "profile-a",
            "profile_revision": 3,
            "motion_steps": [{"axis_values": {"head_pitch": 70}, "ms": 200}],
        },
        {
            "model_id": "model-a",
            "profile_id": "profile-a",
            "profile_revision": 2,
            "motion_steps": [{"axis_values": {"head_pitch": 35}, "ms": 200}],
        },
        {
            "model_id": "model-b",
            "profile_id": "profile-b",
            "profile_revision": 3,
            "motion_steps": [{"axis_values": {"head_pitch": 20}, "ms": 200}],
        },
        {
            "motion_steps": [{"axis_values": {"head_pitch": 55}, "ms": 200}],
        },
    ]
    coordinator = SimpleNamespace(
        motion_observations=SimpleNamespace(get_prompt_motion_history=lambda: history)
    )

    resolved = prompt_context._resolve_prompt_motion_history(
        coordinator,
        semantic_profile={
            "model_id": "model-a",
            "profile_id": "profile-a",
            "profile_revision": 3,
        },
    )

    assert resolved == [history[0]]


def test_motion_tuning_examples_reject_stale_transform_and_profile(
    monkeypatch,
) -> None:
    module = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.runtime.motion_state.tuning_store"
    )
    profile = {
        "model_id": "model-a",
        "profile_id": "profile-a",
        "revision": 3,
        "source_hash": "hash-a",
    }
    monkeypatch.setattr(
        module,
        "profile_prompt_axes",
        lambda _profile: [
            {
                "id": "head_pitch",
                "value_range": [0, 100],
                "neutral": 50,
            }
        ],
    )
    store = module.MotionTuningStore(
        storage_path=None,
        get_selected_profile=lambda: profile,
        get_turn_context=lambda *_args: None,
    )

    def sample(
        sample_id: str,
        *,
        transform_version: str = "semantic_motion_transform.v7",
        profile_hash: str = "hash-a",
        model_name: str = "model-a",
        trace_profile_hash: str = "hash-a",
        profile_revision: int = 3,
    ) -> dict[str, Any]:
        return {
            "id": sample_id,
            "created_at": sample_id,
            "model_name": model_name,
            "profile_id": "profile-a",
            "profile_revision": profile_revision,
            "profile_hash": profile_hash,
            "transform_version": transform_version,
            "enabled_for_llm_reference": True,
            "emotion_label": "manual",
            "user_text": "user",
            "assistant_text": "assistant",
            "tags": [],
            "compiled_semantic_motion": {
                "kind": "pose",
                "diagnostics": {
                    "transformTrace": {
                        "transformVersion": transform_version,
                        "profileHash": trace_profile_hash,
                        "profileRevision": profile_revision,
                    }
                },
            },
        }

    store.samples = [
        sample("current"),
        sample("wrong-profile-revision", profile_revision=4),
        sample("old-profile", profile_hash="old-hash"),
        sample("stale-trace-profile", trace_profile_hash="old-hash"),
        sample("other-model", model_name="model-b"),
    ]
    store._project_sample_reference_output = lambda _sample, **_kwargs: (
        {"motion_steps": [{"ms": 200, "head_pitch": 60}]},
        "",
    )

    store.refresh_reference_examples()

    assert [item["sample_id"] for item in store.list_reference_examples()] == [
        "current"
    ]


def test_pose_references_reject_trace_from_another_profile(monkeypatch) -> None:
    module = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.motion.pose_reference"
    )
    axes = [
        {
            "id": "head_pitch",
            "value_range": [0, 100],
            "neutral": 50,
            "semantic_group": "head",
        }
    ]
    monkeypatch.setattr(module, "profile_prompt_axes", lambda _profile: axes)
    profile = {
        "model_id": "model-a",
        "profile_id": "profile-a",
        "revision": 3,
        "source_hash": "hash-a",
    }

    def sample(sample_id: str, trace_hash: str) -> dict[str, Any]:
        return {
            "id": sample_id,
            "model_name": "model-a",
            "profile_id": "profile-a",
            "profile_revision": 3,
            "profile_hash": "hash-a",
            "transform_version": "semantic_motion_transform.v7",
            "enabled_for_llm_reference": True,
            "emotion_label": "manual",
            "adjusted_axes": {"head_pitch": 70},
            "compiled_semantic_motion": {
                "kind": "pose",
                "diagnostics": {
                    "transformTrace": {
                        "transformVersion": "semantic_motion_transform.v7",
                        "profileHash": trace_hash,
                        "profileRevision": 3,
                    }
                },
            },
        }

    state = SimpleNamespace(
        model_info={},
        list_motion_tuning_samples=lambda: [
            sample("current", "hash-a"),
            sample("stale-trace-profile", "old-hash"),
        ],
    )

    candidates = module.build_pose_reference_candidates(
        runtime_state=state,
        semantic_profile=profile,
        limit=None,
    )

    assert [item["source"] for item in candidates] == ["motion_tuning_sample"]
    assert [item["id"] for item in candidates] == ["manual_current"]
