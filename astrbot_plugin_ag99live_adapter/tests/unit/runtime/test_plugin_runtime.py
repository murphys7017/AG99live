from __future__ import annotations

from types import SimpleNamespace

from astrbot_plugin_ag99live_adapter.runtime import plugin_runtime
from astrbot_plugin_ag99live_adapter.runtime.plugin_runtime import (
    get_config_value,
    get_persisted_desktop_settings,
    persist_desktop_settings,
    prune_retired_plugin_config_fields,
)


def test_get_config_value_uses_mapping_values_and_defaults() -> None:
    config = {"configured": "value", "empty": None}

    assert get_config_value(config, "configured", "default") == "value"
    assert get_config_value(config, "missing", "default") == "default"
    assert get_config_value(config, "empty", "default") == "default"
    assert get_config_value(None, "configured", "default") == "default"


def test_prune_retired_plugin_fields_keeps_active_and_unowned_config() -> None:
    config = {
        "desktop_observation": {
            "enabled": True,
            "provider_id": "retired-provider",
            "timeout_seconds": 5,
        },
        "desktop_return": {
            "enabled": True,
            "idle_after_seconds": 300,
            "minimum_away_seconds": 60,
            "confirmation_seconds": 3,
            "cooldown_seconds": 900,
        },
        "remote_operator": {
            "default_computer": "local",
            "computer_entries": [{"id": "local"}],
            "default_profile": "simple",
            "probe_max_failures": 3,
            "profiles": {"simple": {}},
        },
        "performance_curve": {"enabled": True, "provider_id": "active-provider"},
        "independent_motion": {
            "per_speech_segment": True,
            "segment_stream_enabled": True,
            "enabled": True,
            "provider_id": "active-provider",
            "shadow_enabled": True,
            "shadow_provider_id": "shadow-provider",
            "shadow_timeout_seconds": 5.0,
        },
        "enable_performance_curve": True,
        "performance_curve_provider_id": "legacy-provider",
        "image_cooldown_seconds": 10,
        "remote_operator_default_computer": "local",
        "remote_operator_computer_entries": [{"id": "local"}],
        "remote_operator_default_profile": "simple",
        "remote_operator_probe_max_failures": 3,
        "remote_operator_profiles": {"simple": {}},
        "memory": {"enabled": True},
    }

    removed = prune_retired_plugin_config_fields(config)

    assert set(removed) == {
        "image_cooldown_seconds",
        "independent_motion.per_speech_segment",
        "independent_motion.segment_stream_enabled",
        "desktop_observation.provider_id",
        "desktop_observation.timeout_seconds",
        "desktop_return.enabled",
        "desktop_return.idle_after_seconds",
        "desktop_return.minimum_away_seconds",
        "desktop_return.confirmation_seconds",
        "desktop_return.cooldown_seconds",
        "desktop_return",
        "remote_operator.default_computer",
        "remote_operator.computer_entries",
        "remote_operator.default_profile",
        "remote_operator.probe_max_failures",
        "remote_operator.profiles",
        "remote_operator",
        "remote_operator_default_computer",
        "remote_operator_computer_entries",
        "remote_operator_default_profile",
        "remote_operator_probe_max_failures",
        "remote_operator_profiles",
        "performance_curve.enabled",
        "performance_curve.provider_id",
        "performance_curve",
        "enable_performance_curve",
        "performance_curve_provider_id",
        "independent_motion.shadow_enabled",
        "independent_motion.shadow_provider_id",
        "independent_motion.shadow_timeout_seconds",
    }
    assert config == {
        "independent_motion": {
            "enabled": True,
            "provider_id": "active-provider",
        },
        "desktop_observation": {"enabled": True},
        "memory": {"enabled": True},
    }


def test_plugin_config_snapshot_reports_injected_and_file_sources(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(plugin_runtime, "_plugin_config", {"general": {"client_uid": "injected"}})
    monkeypatch.setattr(plugin_runtime, "_plugin_config_path", None)
    monkeypatch.setattr(plugin_runtime, "_default_plugin_config_paths", ())

    injected_snapshot = plugin_runtime.get_plugin_config_snapshot()

    assert injected_snapshot.source == "injected_snapshot"
    assert injected_snapshot.path is None
    assert injected_snapshot.mtime_ns is None
    assert injected_snapshot.config == {"general": {"client_uid": "injected"}}

    config_path = tmp_path / "plugin-config.json"
    config_path.write_text('{"general":{"client_uid":"file"}}', encoding="utf-8")
    monkeypatch.setattr(plugin_runtime, "_plugin_config_path", str(config_path))

    file_snapshot = plugin_runtime.get_plugin_config_snapshot()

    assert file_snapshot.source == "plugin_config_file"
    assert file_snapshot.path == str(config_path)
    assert file_snapshot.mtime_ns == config_path.stat().st_mtime_ns
    assert file_snapshot.config == {"general": {"client_uid": "file"}}


def test_desktop_setting_persistence_is_scoped_to_platform(monkeypatch, tmp_path) -> None:
    config_path = tmp_path / "plugin-config.json"
    config_path.write_text('{"general": {"client_uid": "desktop"}}', encoding="utf-8")
    monkeypatch.setattr(plugin_runtime, "_plugin_config", {})
    monkeypatch.setattr(plugin_runtime, "_plugin_config_path", str(config_path))
    monkeypatch.setattr(plugin_runtime, "_default_plugin_config_paths", ())

    persist_desktop_settings(
        "pet-a",
        {
            "live2d_physics_response_scale": {
                "value": "1.25", "options": [], "reportedAt": "now",
            },
        },
    )

    assert get_persisted_desktop_settings("pet-a")[
        "live2d_physics_response_scale"
    ]["value"] == "1.25"
    assert get_persisted_desktop_settings("pet-b") == {}
    saved = plugin_runtime.get_plugin_config_snapshot().config
    assert saved["general"]["client_uid"] == "desktop"


def test_reconcile_finds_surviving_adapter_by_metadata_after_reload(monkeypatch) -> None:
    adapter = SimpleNamespace(
        platform_id="adapter-1",
        meta=lambda: SimpleNamespace(name=plugin_runtime.ADAPTER_PLATFORM_NAME),
    )
    context = SimpleNamespace(
        platform_manager=SimpleNamespace(platform_insts=[adapter]),
    )
    monkeypatch.setattr(plugin_runtime, "_control_platforms", {})

    assert plugin_runtime.reconcile_control_platforms(context) == [adapter]
    assert plugin_runtime.get_live_control_platform(context, "adapter-1") is adapter
