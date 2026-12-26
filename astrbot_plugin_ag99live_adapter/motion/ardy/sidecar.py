from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


logger = logging.getLogger(__name__)
ARDY_CHUNK_SCHEMA = "ardy.motion_chunk.v1"
ARDY_CHUNK_TYPE = "motion_chunk"
ARDY_FRAME_COUNT = 40
ARDY_FPS = 20
MAX_PROMPT_LENGTH = 512
MAX_JSON_LINE_BYTES = 8 * 1024 * 1024
CORE27_JOINT_NAMES = (
    "Hips",
    "Spine",
    "Spine1",
    "Spine2",
    "Spine3",
    "Neck",
    "Head",
    "RightShoulder",
    "RightArm",
    "RightForeArm",
    "RightHand",
    "RightHandEnd",
    "RightHandThumb1",
    "LeftShoulder",
    "LeftArm",
    "LeftForeArm",
    "LeftHand",
    "LeftHandEnd",
    "LeftHandThumb1",
    "RightUpLeg",
    "RightLeg",
    "RightFoot",
    "RightToeBase",
    "LeftUpLeg",
    "LeftLeg",
    "LeftFoot",
    "LeftToeBase",
)


class ArdyMotionError(RuntimeError):
    pass


def normalize_ardy_prompt(prompt: Any) -> str:
    if not isinstance(prompt, str):
        raise ArdyMotionError("ardy_prompt_invalid")
    normalized = prompt.strip()
    if (
        not normalized
        or len(normalized) > MAX_PROMPT_LENGTH
        or "\n" in normalized
        or "\r" in normalized
    ):
        raise ArdyMotionError("ardy_prompt_invalid")
    return normalized


@dataclass(frozen=True)
class ArdyMotionSettings:
    enabled: bool
    executable_path: Path | None
    model_dir: Path | None
    device: str
    timeout_seconds: int

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> ArdyMotionSettings:
        values = raw if isinstance(raw, Mapping) else {}
        enabled = values.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ArdyMotionError("ardy_settings_enabled_invalid")

        device = values.get("device", "cuda")
        if not isinstance(device, str) or device not in {"cpu", "dml", "cuda", "auto"}:
            raise ArdyMotionError("ardy_settings_device_invalid")

        timeout = values.get("timeout_seconds", 120)
        if type(timeout) is not int or not 10 <= timeout <= 300:
            raise ArdyMotionError("ardy_settings_timeout_invalid")

        executable_raw = values.get("executable_path", "")
        model_dir_raw = values.get("model_dir", "")
        if not isinstance(executable_raw, str) or not isinstance(model_dir_raw, str):
            raise ArdyMotionError("ardy_settings_path_invalid")
        executable_path = Path(executable_raw.strip()) if executable_raw.strip() else None
        model_dir = Path(model_dir_raw.strip()) if model_dir_raw.strip() else None
        return cls(
            enabled=enabled,
            executable_path=executable_path,
            model_dir=model_dir,
            device=device,
            timeout_seconds=timeout,
        )

    def require_paths(self) -> tuple[Path, Path]:
        if self.executable_path is None:
            raise ArdyMotionError("ardy_executable_path_required")
        if self.model_dir is None:
            raise ArdyMotionError("ardy_model_dir_required")
        if not self.executable_path.is_file():
            raise ArdyMotionError("ardy_executable_not_found")
        if not self.model_dir.is_dir():
            raise ArdyMotionError("ardy_model_dir_not_found")
        return self.executable_path, self.model_dir


def validate_ardy_motion_chunk(
    record: Any,
    *,
    expected_start_frame: int,
) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise ArdyMotionError("ardy_chunk_not_object")
    if record.get("type") != ARDY_CHUNK_TYPE:
        raise ArdyMotionError("ardy_chunk_type_invalid")
    if record.get("schema_version") != ARDY_CHUNK_SCHEMA:
        raise ArdyMotionError("ardy_chunk_schema_invalid")
    if type(record.get("start_frame")) is not int or record["start_frame"] != expected_start_frame:
        raise ArdyMotionError("ardy_chunk_start_frame_invalid")
    if type(record.get("frame_count")) is not int or record["frame_count"] != ARDY_FRAME_COUNT:
        raise ArdyMotionError("ardy_chunk_frame_count_invalid")
    if type(record.get("fps")) is not int or record["fps"] != ARDY_FPS:
        raise ArdyMotionError("ardy_chunk_fps_invalid")

    joint_names = record.get("joint_names")
    if (
        type(record.get("joint_count")) is not int
        or record["joint_count"] != len(CORE27_JOINT_NAMES)
        or not isinstance(joint_names, list)
        or len(joint_names) != len(CORE27_JOINT_NAMES)
        or any(not isinstance(name, str) for name in joint_names)
        or len(set(joint_names)) != len(joint_names)
        or set(joint_names) != set(CORE27_JOINT_NAMES)
    ):
        raise ArdyMotionError("ardy_chunk_joint_layout_invalid")

    expected_lengths = {
        "posed_joints": ARDY_FRAME_COUNT * len(CORE27_JOINT_NAMES) * 3,
        "local_rotations": ARDY_FRAME_COUNT * len(CORE27_JOINT_NAMES) * 9,
        "root_positions": ARDY_FRAME_COUNT * 3,
        "foot_contacts": ARDY_FRAME_COUNT * 4,
    }
    for field, expected_length in expected_lengths.items():
        values = record.get(field)
        if not isinstance(values, list) or len(values) != expected_length:
            raise ArdyMotionError(f"ardy_chunk_{field}_invalid")
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in values
        ):
            raise ArdyMotionError(f"ardy_chunk_{field}_non_finite")
    if any(value not in (0, 1) for value in record["foot_contacts"]):
        raise ArdyMotionError("ardy_chunk_foot_contacts_invalid")
    return record


class ArdySidecarClient:
    def __init__(self) -> None:
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[bytes] = deque()
        self._stderr_size = 0
        self._signature: tuple[str, str, str] | None = None
        self._next_start_frame = 0
        self._lock = asyncio.Lock()

    async def generate_one(
        self,
        prompt: str,
        settings: ArdyMotionSettings,
    ) -> dict[str, Any]:
        normalized_prompt = normalize_ardy_prompt(prompt)
        async with self._lock:
            if not settings.enabled:
                await self._stop_process()
                raise ArdyMotionError("ardy_motion_disabled")
            try:
                await self._ensure_process(settings)
                process = self._process
                if process is None or process.stdin is None or process.stdout is None:
                    raise ArdyMotionError("ardy_process_unavailable")
                process.stdin.write((normalized_prompt + "\n").encode("utf-8"))
                await process.stdin.drain()
                try:
                    async with asyncio.timeout(settings.timeout_seconds):
                        line = await process.stdout.readline()
                except (ValueError, asyncio.LimitOverrunError) as exc:
                    raise ArdyMotionError("ardy_stdout_record_too_large") from exc
                if not line:
                    raise ArdyMotionError(self._process_exit_reason(process))
                if len(line) > MAX_JSON_LINE_BYTES or not line.endswith(b"\n"):
                    raise ArdyMotionError("ardy_stdout_record_invalid")
                try:
                    record = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ArdyMotionError("ardy_stdout_json_invalid") from exc
                chunk = validate_ardy_motion_chunk(
                    record,
                    expected_start_frame=self._next_start_frame,
                )
                self._next_start_frame += chunk["frame_count"]
                return chunk
            except TimeoutError as exc:
                await self._stop_process()
                raise ArdyMotionError("ardy_motion_timeout") from exc
            except asyncio.CancelledError:
                await self._stop_process()
                raise
            except ArdyMotionError:
                await self._stop_process()
                raise
            except Exception as exc:
                await self._stop_process()
                raise ArdyMotionError("ardy_process_io_failed") from exc

    async def close(self) -> None:
        async with self._lock:
            await self._stop_process()

    async def reconcile_settings(self, settings: ArdyMotionSettings) -> None:
        async with self._lock:
            if self._process is None:
                return
            if not settings.enabled:
                await self._stop_process()
                return
            try:
                signature = self._settings_signature(settings)
            except ArdyMotionError:
                await self._stop_process()
                return
            if signature != self._signature:
                await self._stop_process()

    async def _ensure_process(self, settings: ArdyMotionSettings) -> None:
        executable, model_dir = settings.require_paths()
        signature = self._settings_signature(settings)
        if self._process is not None and signature == self._signature:
            if self._process.returncode is None:
                return
            await self._stop_process()
        elif self._process is not None:
            await self._stop_process()

        env = os.environ.copy()
        env["PATH"] = (
            str(executable.parent)
            + os.pathsep
            + env.get("PATH", "")
        )
        try:
            process = await asyncio.create_subprocess_exec(
                str(executable),
                "--interactive",
                "--stream-json",
                "--seconds",
                "2",
                "--model-dir",
                str(model_dir),
                "--device",
                settings.device,
                cwd=str(executable.parent),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_JSON_LINE_BYTES + 1,
            )
        except OSError as exc:
            raise ArdyMotionError("ardy_process_start_failed") from exc
        self._process = process
        self._signature = signature
        self._next_start_frame = 0
        self._stderr_tail.clear()
        self._stderr_size = 0
        if process.stderr is not None:
            self._stderr_task = asyncio.create_task(self._drain_stderr(process.stderr))

    @staticmethod
    def _settings_signature(
        settings: ArdyMotionSettings,
    ) -> tuple[str, str, str]:
        executable, model_dir = settings.require_paths()
        return (str(executable.resolve()), str(model_dir.resolve()), settings.device)

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        while True:
            block = await stream.read(4096)
            if not block:
                return
            self._stderr_tail.append(block)
            self._stderr_size += len(block)
            while self._stderr_size > 16 * 1024 and self._stderr_tail:
                removed = self._stderr_tail.popleft()
                self._stderr_size -= len(removed)

    async def _stop_process(self) -> None:
        process = self._process
        self._process = None
        self._signature = None
        self._next_start_frame = 0
        if process is not None:
            if process.returncode is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    async with asyncio.timeout(2):
                        await process.wait()
                except TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()
            if process.stdin is not None:
                process.stdin.close()
        task = self._stderr_task
        self._stderr_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _process_exit_reason(self, process: asyncio.subprocess.Process) -> str:
        stderr_tail = b"".join(self._stderr_tail).decode(
            "utf-8",
            errors="replace",
        )
        if stderr_tail.strip():
            logger.warning(
                "ARDY sidecar exited: returncode=%s stderr_tail=%s",
                process.returncode,
                " ".join(stderr_tail.split())[-1000:],
            )
        return f"ardy_process_exited:{process.returncode}"
