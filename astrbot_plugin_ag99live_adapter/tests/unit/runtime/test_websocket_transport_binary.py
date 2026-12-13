from __future__ import annotations

import asyncio


def test_websocket_transport_routes_binary_payload_to_binary_handler(install_fake_astrbot) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.transport.websocket_server import WebSocketTransport

    handled: list[bytes] = []
    sent: list[dict] = []

    async def handle_binary_message(payload: bytes) -> None:
        handled.append(payload)

    async def send_json(payload: dict) -> bool:
        sent.append(payload)
        return True

    async def noop_async(*_args, **_kwargs) -> None:
        return None

    transport = WebSocketTransport(
        bind_host="127.0.0.1",
        advertised_host="127.0.0.1",
        port=1,
        static_server=object(),
        auto_start_mic=False,
        handle_message=noop_async,
        handle_binary_message=handle_binary_message,
        refresh_runtime_settings_async=noop_async,
        send_current_model_and_conf=noop_async,
        send_motion_tuning_samples_state=noop_async,
        synchronize_desktop_settings=noop_async,
        on_disconnect=noop_async,
    )
    transport.send_json = send_json  # type: ignore[method-assign]

    asyncio.run(transport._handle_binary_payload(b"binary-audio"))

    assert handled == [b"binary-audio"]
    assert sent == []


def test_server_info_uses_advertised_host_when_binding_all_interfaces(
    install_fake_astrbot,
) -> None:
    install_fake_astrbot()
    from types import SimpleNamespace

    from astrbot_plugin_ag99live_adapter.transport.websocket_server import WebSocketTransport

    sent: list[dict] = []

    async def send_json(payload: dict) -> bool:
        sent.append(payload)
        return True

    async def noop_async(*_args, **_kwargs) -> None:
        return None

    async def succeed_async(*_args, **_kwargs) -> bool:
        return True

    transport = WebSocketTransport(
        bind_host="0.0.0.0",
        advertised_host="192.168.1.3",
        port=12396,
        static_server=SimpleNamespace(host="0.0.0.0", port=12397),
        auto_start_mic=False,
        handle_message=noop_async,
        refresh_runtime_settings_async=noop_async,
        send_current_model_and_conf=succeed_async,
        send_motion_tuning_samples_state=succeed_async,
        synchronize_desktop_settings=noop_async,
        on_disconnect=noop_async,
    )
    transport.send_json = send_json  # type: ignore[method-assign]

    asyncio.run(transport._send_initial_messages())

    assert sent[0]["payload"]["ws_url"] == "ws://192.168.1.3:12396"
    assert sent[0]["payload"]["http_base_url"] == "http://192.168.1.3:12397"
