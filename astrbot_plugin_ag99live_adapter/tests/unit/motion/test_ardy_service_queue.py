from __future__ import annotations

import asyncio
import json


def _chunk(start_frame: int) -> dict:
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_CHUNK_SCHEMA,
        CORE27_JOINT_NAMES,
    )

    return {
        "type": "motion_chunk",
        "schema_version": ARDY_CHUNK_SCHEMA,
        "start_frame": start_frame,
        "frame_count": 40,
        "fps": 20,
        "joint_count": len(CORE27_JOINT_NAMES),
        "joint_names": list(CORE27_JOINT_NAMES),
        "posed_joints": [0.0] * (40 * 27 * 3),
        "local_rotations": [0.0] * (40 * 27 * 9),
        "root_positions": [0.0] * (40 * 3),
        "foot_contacts": [0] * (40 * 4),
    }


def test_ardy_client_reuses_connection_and_serializes_requests(monkeypatch) -> None:
    from astrbot_plugin_ag99live_adapter.motion.ardy import service_client

    class FakeWebSocket:
        def __init__(self) -> None:
            self.closed = False
            self.messages = [
                json.dumps(
                    {
                        "type": "service.ready",
                        "protocol_version": service_client.ARDY_SERVICE_PROTOCOL,
                        "motion_schema": service_client.ARDY_CHUNK_SCHEMA,
                        "queue_capacity": 16,
                    }
                )
            ]
            self.requests: list[str] = []
            self.histories: list[str] = []
            self.next_frame = 0

        async def send(self, raw: str) -> None:
            request = json.loads(raw)
            self.requests.append(request["request_id"])
            self.histories.append(request["history"])
            start_frame = self.next_frame
            self.next_frame += service_client.ARDY_FRAME_COUNT
            session_id = "session-1"
            common = {
                "protocol_version": service_client.ARDY_SERVICE_PROTOCOL,
                "request_id": request["request_id"],
            }
            self.messages.extend(
                json.dumps(message)
                for message in (
                    {
                        **common,
                        "type": "motion.ready",
                        "service_session_id": session_id,
                        "next_start_frame": start_frame,
                        "history": request["history"],
                    },
                    {
                        **common,
                        "type": "motion.chunk",
                        "service_session_id": session_id,
                        "chunk": _chunk(start_frame),
                    },
                    {
                        **common,
                        "type": "motion.completed",
                        "service_session_id": session_id,
                        "start_frame": start_frame,
                        "frame_count": service_client.ARDY_FRAME_COUNT,
                    },
                )
            )

        async def recv(self) -> str:
            return self.messages.pop(0)

        async def close(self) -> None:
            self.closed = True

    websocket = FakeWebSocket()
    connections = 0

    async def fake_connect(*_args, **_kwargs):
        nonlocal connections
        connections += 1
        return websocket

    monkeypatch.setattr(service_client, "connect", fake_connect)

    async def run() -> None:
        client = service_client.ArdyMotionServiceClient()
        settings = service_client.ArdyMotionSettings(
            enabled=True,
            service_url="ws://127.0.0.1:8765",
            timeout_seconds=10,
            angle_mapping_scale=1.0,
        )
        first, second = await asyncio.gather(
            client.generate_one("A person nods.", settings, request_id="first"),
            client.generate_one("A person turns.", settings, request_id="second"),
        )

        assert first["start_frame"] == 0
        assert second["start_frame"] == 40
        assert connections == 1
        assert websocket.requests == ["first", "second"]
        await client.close()

    asyncio.run(run())


def test_ardy_client_keeps_sequence_history_continuous(monkeypatch) -> None:
    from astrbot_plugin_ag99live_adapter.motion.ardy import service_client

    class FakeWebSocket:
        def __init__(self) -> None:
            self.closed = False
            self.messages = [
                json.dumps(
                    {
                        "type": "service.ready",
                        "protocol_version": service_client.ARDY_SERVICE_PROTOCOL,
                        "motion_schema": service_client.ARDY_CHUNK_SCHEMA,
                        "queue_capacity": 16,
                    }
                )
            ]
            self.histories: list[str] = []
            self.next_frame = 0

        async def send(self, raw: str) -> None:
            request = json.loads(raw)
            self.histories.append(request["history"])
            start_frame = self.next_frame
            self.next_frame += service_client.ARDY_FRAME_COUNT
            common = {
                "protocol_version": service_client.ARDY_SERVICE_PROTOCOL,
                "request_id": request["request_id"],
            }
            self.messages.extend(
                json.dumps(message)
                for message in (
                    {
                        **common,
                        "type": "motion.ready",
                        "service_session_id": "session-1",
                        "next_start_frame": start_frame,
                        "history": request["history"],
                    },
                    {
                        **common,
                        "type": "motion.chunk",
                        "service_session_id": "session-1",
                        "chunk": _chunk(start_frame),
                    },
                    {
                        **common,
                        "type": "motion.completed",
                        "service_session_id": "session-1",
                        "start_frame": start_frame,
                        "frame_count": service_client.ARDY_FRAME_COUNT,
                    },
                )
            )

        async def recv(self) -> str:
            return self.messages.pop(0)

        async def close(self) -> None:
            self.closed = True

    websocket = FakeWebSocket()

    async def fake_connect(*_args, **_kwargs):
        return websocket

    monkeypatch.setattr(service_client, "connect", fake_connect)

    async def run() -> None:
        client = service_client.ArdyMotionServiceClient()
        settings = service_client.ArdyMotionSettings(
            enabled=True,
            service_url="ws://127.0.0.1:8765",
            timeout_seconds=10,
            angle_mapping_scale=1.0,
        )
        results = await client.generate_sequence(
            [
                ("A person nods.", "first"),
                ("A person turns left, then right.", "second"),
                ("A person returns to neutral.", "third"),
            ],
            settings,
        )

        assert [result["start_frame"] for result in results] == [0, 40, 80]
        assert websocket.histories == ["isolated", "continuous", "continuous"]
        await client.close()

    asyncio.run(run())
