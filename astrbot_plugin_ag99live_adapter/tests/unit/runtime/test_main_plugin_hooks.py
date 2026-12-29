from __future__ import annotations

import asyncio
import importlib
import sys
import types


def _install_main_astrbot_stubs(install_fake_astrbot, monkeypatch) -> None:
    install_fake_astrbot()

    event_module = types.ModuleType("astrbot.api.event")

    class _Filter:
        @staticmethod
        def on_decorating_result(**_kwargs):
            def decorator(fn):
                return fn

            return decorator

        @staticmethod
        def on_tts_state_changed():
            def decorator(fn):
                return fn

            return decorator

        @staticmethod
        def on_llm_request(**_kwargs):
            def decorator(fn):
                return fn

            return decorator

        @staticmethod
        def on_llm_response(**_kwargs):
            def decorator(fn):
                return fn

            return decorator

    class AstrMessageEvent:
        pass

    class TTSState:
        def __init__(self, *, status: str) -> None:
            self.turn_id = "turn-1"
            self.message_id = "message-1"
            self.tts_request_id = "tts-1"
            self.external_correlation_id = "frontend-turn-1"
            self.parent_message_id = "parent-1"
            self.persona_result_id = "persona-result-1"
            self.persona_segment_index = 2
            self.persona_segment_count = 3
            self.stage = "interaction.outbound_tts"
            self.status = status

    event_module.AstrMessageEvent = AstrMessageEvent
    event_module.TTSState = TTSState
    event_module.filter = _Filter()
    monkeypatch.setitem(sys.modules, "astrbot.api.event", event_module)

    message_components = types.ModuleType("astrbot.api.message_components")

    class Plain:
        def __init__(self, text: str = "") -> None:
            self.text = text

    message_components.Plain = Plain
    monkeypatch.setitem(sys.modules, "astrbot.api.message_components", message_components)

    provider_module = types.ModuleType("astrbot.api.provider")

    class ProviderRequest:
        pass

    class LLMResponse:
        pass

    provider_module.ProviderRequest = ProviderRequest
    provider_module.LLMResponse = LLMResponse
    monkeypatch.setitem(sys.modules, "astrbot.api.provider", provider_module)

    star_module = types.ModuleType("astrbot.api.star")

    class Context:
        pass

    class Star:
        def __init__(self, context: Context):
            self.context = context

    star_module.Context = Context
    star_module.Star = Star
    monkeypatch.setitem(sys.modules, "astrbot.api.star", star_module)

    web_control_module = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.web_control"
    )
    web_control_module.register_web_control_page = lambda *_args: False
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.web_control",
        web_control_module,
    )



def test_main_plugin_normalizes_output_and_binds_persona_tts_identity(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    _install_main_astrbot_stubs(install_fake_astrbot, monkeypatch)

    # Stub plugin runtime side effects
    plugin_runtime = types.ModuleType("astrbot_plugin_ag99live_adapter.runtime.plugin_runtime")
    plugin_runtime.ADAPTER_DISPLAY_NAME = "AG99live 桌宠适配器"
    plugin_runtime.ADAPTER_PLATFORM_NAME = "olv_pet_adapter"
    plugin_runtime.get_live_control_platform = lambda *_args: None
    plugin_runtime.get_plugin_context = lambda: None
    plugin_runtime.reconcile_control_platforms = lambda _context: []
    plugin_runtime.prune_retired_plugin_config_fields = lambda _config: []
    plugin_runtime.set_plugin_config = lambda _config, **_kwargs: None
    plugin_runtime.set_plugin_context = lambda _context: None
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.runtime.plugin_runtime",
        plugin_runtime,
    )

    middleware_module = types.ModuleType("astrbot_plugin_ag99live_adapter.middleware")
    middleware_module.__path__ = []
    middleware_module.register_ag99live_interaction_contributors = (
        lambda _context, **_options: True
    )
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.middleware",
        middleware_module,
    )
    bound_tts_requests: list[dict[str, object]] = []
    interaction_motion_module = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion"
    )

    def bind_persona_tts_request(_event, **identity) -> None:
        bound_tts_requests.append(identity)

    interaction_motion_module.bind_persona_tts_request = bind_persona_tts_request
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion",
        interaction_motion_module,
    )
    feature_prompt_module = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.adapters.astrbot.feature_prompt_messages"
    )
    feature_prompt_module.FeaturePromptMessagesCollector = type(
        "FeaturePromptMessagesCollector",
        (),
        {},
    )
    feature_prompt_module.ReadingViewerContext = type(
        "ReadingViewerContext",
        (),
        {},
    )
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.adapters.astrbot.feature_prompt_messages",
        feature_prompt_module,
    )

    platform_adapter_module = types.ModuleType("astrbot_plugin_ag99live_adapter.platform_adapter")
    platform_adapter_module.OLVPetPlatformAdapter = object
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.platform_adapter",
        platform_adapter_module,
    )

    sys.modules.pop("astrbot_plugin_ag99live_adapter.main", None)
    module = importlib.import_module("astrbot_plugin_ag99live_adapter.main")
    MyPlugin = module.MyPlugin
    TTSState = sys.modules["astrbot.api.event"].TTSState

    plugin = MyPlugin(context=module.Context(), config={})

    extras: dict[str, object] = {}

    class ResultStub:
        def __init__(self) -> None:
            self.chain = [
                module.Plain(
                    'hello <system_reminder>private</system_reminder>'
                    '<@anim {"mode":"inline","intent":{}}>'
                )
            ]

    class EventStub:
        def get_platform_name(self) -> str:
            return "olv_pet_adapter"

        def get_result(self):
            return self.result

        def get_extra(self, key: str, default=None):
            return extras.get(key, default)

        def set_extra(self, key: str, value: object) -> None:
            extras[key] = value

    event = EventStub()
    event.result = ResultStub()
    asyncio.run(plugin.sanitize_hidden_output_markup(event))

    assert extras.get("ag99live_raw_reply_text") == (
        'hello <system_reminder>private</system_reminder>'
        '<@anim {"mode":"inline","intent":{}}>'
    )
    assert event.result.chain[0].text == (
        'hello <@anim {"mode":"inline","intent":{}}>'
    )

    asyncio.run(
        plugin.handle_tts_generation_state(event, TTSState(status="requested"))
    )
    asyncio.run(
        plugin.handle_tts_generation_state(event, TTSState(status="generating"))
    )
    asyncio.run(
        plugin.handle_tts_generation_state(event, TTSState(status="succeeded"))
    )

    expected_identity = {
        "turn_id": "turn-1",
        "message_id": "message-1",
        "tts_request_id": "tts-1",
        "external_correlation_id": "frontend-turn-1",
        "parent_message_id": "parent-1",
        "persona_result_id": "persona-result-1",
        "persona_segment_index": 2,
        "persona_segment_count": 3,
    }
    assert bound_tts_requests == [
        expected_identity,
        expected_identity,
    ]


def test_main_plugin_registers_interaction_contributors_during_init(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    _install_main_astrbot_stubs(install_fake_astrbot, monkeypatch)

    plugin_runtime = types.ModuleType("astrbot_plugin_ag99live_adapter.runtime.plugin_runtime")
    plugin_runtime.ADAPTER_DISPLAY_NAME = "AG99live 桌宠适配器"
    plugin_runtime.ADAPTER_PLATFORM_NAME = "olv_pet_adapter"
    plugin_runtime.get_live_control_platform = lambda *_args: None
    plugin_runtime.get_plugin_context = lambda: None
    plugin_runtime.reconcile_control_platforms = lambda _context: []
    plugin_runtime.prune_retired_plugin_config_fields = lambda _config: []
    plugin_runtime.set_plugin_config = lambda _config, **_kwargs: None
    plugin_runtime.set_plugin_context = lambda _context: None
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.runtime.plugin_runtime",
        plugin_runtime,
    )

    registered_contexts: list[object] = []
    registered_effect_enabled: list[bool] = []
    middleware_module = types.ModuleType("astrbot_plugin_ag99live_adapter.middleware")
    middleware_module.__path__ = []

    def register_contributors(context, *, persona_effect_enabled: bool = True) -> bool:
        registered_contexts.append(context)
        registered_effect_enabled.append(persona_effect_enabled)
        return True

    middleware_module.register_ag99live_interaction_contributors = register_contributors
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.middleware",
        middleware_module,
    )

    platform_adapter_module = types.ModuleType("astrbot_plugin_ag99live_adapter.platform_adapter")
    platform_adapter_module.OLVPetPlatformAdapter = object
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.platform_adapter",
        platform_adapter_module,
    )
    feature_prompt_module = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.adapters.astrbot.feature_prompt_messages"
    )
    feature_prompt_module.FeaturePromptMessagesCollector = type(
        "FeaturePromptMessagesCollector",
        (),
        {},
    )
    feature_prompt_module.ReadingViewerContext = type(
        "ReadingViewerContext",
        (),
        {},
    )
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.adapters.astrbot.feature_prompt_messages",
        feature_prompt_module,
    )

    sys.modules.pop("astrbot_plugin_ag99live_adapter.main", None)
    module = importlib.import_module("astrbot_plugin_ag99live_adapter.main")
    context = module.Context()
    module.MyPlugin(
        context=context,
        config={"independent_motion": {"enabled": True}},
    )

    assert registered_contexts == [context]
    assert registered_effect_enabled == [False]


def test_persona_segment_ready_starts_motion_future_for_that_index(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    _install_main_astrbot_stubs(install_fake_astrbot, monkeypatch)

    plugin_runtime = types.ModuleType("astrbot_plugin_ag99live_adapter.runtime.plugin_runtime")
    plugin_runtime.ADAPTER_DISPLAY_NAME = "AG99live 桌宠适配器"
    plugin_runtime.ADAPTER_PLATFORM_NAME = "olv_pet_adapter"
    plugin_runtime.get_live_control_platform = lambda *_args: None
    plugin_runtime.get_plugin_context = lambda: None
    plugin_runtime.reconcile_control_platforms = lambda _context: []
    plugin_runtime.prune_retired_plugin_config_fields = lambda _config: []
    plugin_runtime.set_plugin_config = lambda _config, **_kwargs: None
    plugin_runtime.set_plugin_context = lambda _context: None
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.runtime.plugin_runtime",
        plugin_runtime,
    )

    middleware_module = types.ModuleType("astrbot_plugin_ag99live_adapter.middleware")
    middleware_module.__path__ = []
    middleware_module.register_ag99live_interaction_contributors = (
        lambda *_args, **_kwargs: True
    )
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.middleware",
        middleware_module,
    )
    motion_package = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion"
    )
    motion_package.__path__ = []
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion",
        motion_package,
    )

    result = types.SimpleNamespace(
        assistant_text="hello",
        motion_payload={
            "motion_steps": [
                {"axis_values": {"Joy": 80.0}, "ms": 400},
            ],
        },
        reason="independent_provider",
        image_count=0,
    )
    prepared_context = object()
    generation_calls: list[dict] = []
    generation_started = asyncio.Event()

    class IndependentMotionResult:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)

    async def prepare_context(event, bundle):
        del event, bundle
        return prepared_context

    async def generate_for_segments(event, bundle, **kwargs):
        del event, bundle
        generation_started.set()
        generation_calls.append(kwargs)
        return {0: result}

    independent_module = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion.independent"
    )
    independent_module.PERSONA_RESULT_ID_METADATA_KEY = (
        "interaction.persona_result_id"
    )
    independent_module.IndependentMotionResult = IndependentMotionResult
    independent_module._dialogue_text = lambda text: text.strip()
    independent_module._prepare_independent_motion_context = prepare_context
    independent_module.await_with_hard_deadline = lambda awaitable, *_args, **_kwargs: awaitable
    independent_module.generate_independent_motion_for_segments = generate_for_segments
    independent_module.is_persona_expression_request = lambda _request: True
    independent_module.persona_expression_intent = lambda _request: {
        "phase": "immediate",
        "kind": "reply",
    }
    independent_module.persona_motion_phase = lambda _request: "immediate"
    independent_module.resolve_stream_motion_budget_seconds = lambda _state: 0.75
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion.independent",
        independent_module,
    )
    shared_module = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion.shared"
    )
    shared_module._resolve_motion_runtime_bundle = lambda _event: bundle
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion.shared",
        shared_module,
    )

    platform_adapter_module = types.ModuleType(
        "astrbot_plugin_ag99live_adapter.platform_adapter"
    )
    platform_adapter_module.OLVPetPlatformAdapter = object
    monkeypatch.setitem(
        sys.modules,
        "astrbot_plugin_ag99live_adapter.platform_adapter",
        platform_adapter_module,
    )

    sys.modules.pop("astrbot_plugin_ag99live_adapter.main", None)
    module = importlib.import_module("astrbot_plugin_ag99live_adapter.main")
    plugin = module.MyPlugin.__new__(module.MyPlugin)
    plugin._enhanced_interaction_unavailable = False
    plugin._independent_motion_tasks = set()

    runtime_state = types.SimpleNamespace(
        independent_motion_enabled=True,
        independent_motion_parallel=False,
        independent_motion_max_concurrency=2,
        independent_motion_segment_timeout_seconds=5,
    )
    recorded_samples: list[dict] = []

    class MotionLabRecorder:
        def enqueue(self, sample: dict, *, on_persisted=None) -> bool:
            recorded_samples.append(sample)
            if on_persisted is not None:
                on_persisted()
            return True

    runtime_state.motion_lab_recorder = MotionLabRecorder()
    from astrbot_plugin_ag99live_adapter.runtime.persona_lifecycle import (
        PersonaTurnIdentity,
        PersonaTurnSessionRegistry,
    )
    runtime_state.persona_sessions = PersonaTurnSessionRegistry()
    bundle = types.SimpleNamespace(runtime_state=runtime_state)
    extras = {
        "_turn_id": "turn-1",
        "_interaction_persona_segment_stream_active": True,
        "provider_request": object(),
    }

    runtime_state.persona_sessions.register_writer(
        PersonaTurnIdentity("turn-1"),
        "result-1",
        types.SimpleNamespace(
            core_turn_id="core-turn-1",
            persona_result_id="result-1",
        ),
    )

    class EventStub:
        message_str = "current user"
        adapter = types.SimpleNamespace(runtime_state=runtime_state)

        def get_platform_name(self) -> str:
            return "olv_pet_adapter"

        def get_extra(self, key: str, default=None):
            return extras.get(key, default)

        def set_extra(self, key: str, value) -> None:
            extras[key] = value

        def stop_event(self) -> None:
            extras["stopped"] = True

    event = EventStub()

    async def run() -> None:
        await plugin.handle_persona_expression_segment_ready(
            event,
            turn_id="turn-1",
            persona_result_id="result-1",
            segment_index=0,
            message_id="stream-parent",
            segment={
                "speech": " hello ",
                "actions": [{"name": "blink"}],
                "tendency": {"Joy": 0.2},
            },
        )
        await asyncio.wait_for(generation_started.wait(), timeout=1)
        work = runtime_state.persona_sessions.get_result(
            PersonaTurnIdentity("turn-1"), "result-1"
        )
        motion = await work.segments[0].result_future
        await asyncio.gather(*tuple(work.tasks))
        assert motion is result
        await plugin.handle_persona_expression_segment_ready(
            event,
            turn_id="turn-1",
            persona_result_id="result-1",
            segment_index=2,
            message_id="stream-parent",
            segment={"speech": "second"},
        )
        assert not extras.get("stopped", False)
        await plugin.handle_persona_expression_result(
            event,
            types.SimpleNamespace(
                metadata={"interaction.persona_result_id": "result-1"},
                segments=[{"speech": "hello"}],
            ),
        )

    asyncio.run(run())
    assert generation_calls[0]["speech_segments"] == (" hello ",)
    assert generation_calls[0]["segment_intents"] == (
        {"actions": [{"name": "blink"}], "tendency": {"Joy": 0.2}},
    )
    assert generation_calls[0]["prepared_context"] is prepared_context
    assert len(generation_calls) == 1
    assert not extras.get("stopped", False)
    assert len(recorded_samples) == 1
    sample = recorded_samples[0]["raw"]
    assert sample["record_stage"] == "persona_segment_ready"
    assert sample["identity"]["core_turn_id"] == "core-turn-1"
    assert sample["identity"]["segment_message_id"] == "stream-parent"
    assert sample["input"]["user_text"] == "current user"
    assert sample["persona_segment"]["speech"] == " hello "
    assert sample["persona_segment"]["speech_state"] == "ready"
