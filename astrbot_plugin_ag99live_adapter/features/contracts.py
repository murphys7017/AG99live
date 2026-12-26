from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeAlias

from .events import FeatureEvent, FeatureEventHandler
from .state import FeatureStateEntry, FeatureStatePool

FEATURE_PROMPT_MESSAGES_EXTRA_KEY = "_ag99live_feature_prompt_messages"


FeatureTaskSpawner: TypeAlias = Callable[
    [Awaitable[Any], str | None],
    asyncio.Task[Any],
]


@dataclass(frozen=True, slots=True, kw_only=True)
class Commentary:
    request_id: str
    target: str
    title: str
    preceding: str
    played_comments: tuple[str, ...]
    can_present: Callable[[], bool]


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureInputContextLease:
    """Prompt context held until the inbound Turn is committed or rejected."""

    text: str
    acknowledge: Callable[[], Awaitable[None]] = field(repr=False)
    rollback: Callable[[], Awaitable[None]] = field(repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureCandidate:
    text: str
    purpose: str
    ttl_seconds: float = 300.0
    priority: int = 0
    dedup_key: str = ""
    cooldown_seconds: float = 0.0
    commentary: Commentary | None = None


@dataclass(frozen=True, slots=True)
class FeatureResult:
    status: Literal[
        "queued",
        "suppressed",
        "played",
        "silent",
        "busy",
        "rejected",
        "failed",
        "unknown",
    ]
    accepted: bool = False
    turn_id: str | None = None
    delivery_turn_id: str | None = None
    text: str = ""
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class FeatureResultRecord:
    """A bounded runtime record for one Feature submission."""

    result_id: str
    feature_id: str
    platform_id: str
    purpose: str
    submitted_at_epoch_ms: int
    finished_at_epoch_ms: int
    status: str
    accepted: bool
    reason: str | None = None
    turn_id: str | None = None
    delivery_turn_id: str | None = None
    text_preview: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "result_id": self.result_id,
            "feature_id": self.feature_id,
            "platform_id": self.platform_id,
            "purpose": self.purpose,
            "submitted_at_epoch_ms": self.submitted_at_epoch_ms,
            "finished_at_epoch_ms": self.finished_at_epoch_ms,
            "status": self.status,
            "accepted": self.accepted,
            "reason": self.reason,
            "turn_id": self.turn_id,
            "delivery_turn_id": self.delivery_turn_id,
            "text_preview": self.text_preview,
        }


@dataclass(frozen=True, slots=True)
class Judgment:
    allow: bool | None
    reason: str


FeatureJudge = Callable[[str, str], Awaitable[Judgment]]
FeatureCommentarySubmitter = Callable[
    [Commentary, str, Callable[[], bool]], Awaitable[FeatureResult]
]


@dataclass(frozen=True, slots=True)
class FeatureCommandDescriptor:
    id: str
    label: str
    description: str = ""

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("feature_command_id_required")
        if not self.label.strip():
            raise ValueError("feature_command_label_required")

    def to_json(self) -> dict[str, str]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
        }


@dataclass(frozen=True, slots=True)
class FeatureDescriptor:
    id: str
    label: str
    description: str
    config_section: str | None = None
    commands: tuple[FeatureCommandDescriptor, ...] = ()

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("feature_id_required")
        if not self.label.strip():
            raise ValueError("feature_label_required")
        command_ids = [command.id for command in self.commands]
        if len(command_ids) != len(set(command_ids)):
            raise ValueError("feature_command_id_duplicate")

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "config_section": self.config_section,
            "commands": [command.to_json() for command in self.commands],
        }


@dataclass(frozen=True, slots=True)
class FeatureStatus:
    phase: str
    enabled: bool
    available: bool
    message: str = ""
    updated_at_epoch_ms: int | None = None
    attributions: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "enabled": self.enabled,
            "available": self.available,
            "message": self.message,
            "updated_at_epoch_ms": self.updated_at_epoch_ms,
            "attributions": list(self.attributions),
        }


@dataclass(frozen=True, slots=True)
class FeatureContext:
    feature_id: str
    platform_id: str
    states: FeatureStatePool
    spawn_task: FeatureTaskSpawner
    publish_handler: Callable[[FeatureEvent], Awaitable[int]] = field(repr=False)
    subscribe_handler: Callable[
        [str, FeatureEventHandler],
        Callable[[], None],
    ] = field(repr=False)
    submit_handler: Callable[[FeatureCandidate], Awaitable[FeatureResult]] = field(
        repr=False
    )
    proactive_allowed: Callable[[], bool] = field(repr=False)
    llm_judge: FeatureJudge = field(repr=False)

    def spawn(
        self,
        awaitable: Awaitable[Any],
        *,
        name: str | None = None,
    ) -> asyncio.Task[Any]:
        return self.spawn_task(awaitable, name)

    async def publish_event(
        self,
        kind: str,
        payload: Mapping[str, Any],
        *,
        ttl_seconds: float = 30.0,
        event_id: str | None = None,
        coalesce_key: str | None = None,
        correlation_id: str | None = None,
    ) -> int:
        event = FeatureEvent.create(
            scope_id=self.platform_id,
            source_id=self.feature_id,
            kind=kind,
            payload=payload,
            ttl_seconds=ttl_seconds,
            event_id=event_id,
            coalesce_key=coalesce_key,
            correlation_id=correlation_id,
        )
        return await self.publish_handler(event)

    def subscribe_event(
        self,
        kind: str,
        handler: FeatureEventHandler,
    ) -> Callable[[], None]:
        return self.subscribe_handler(kind, handler)

    async def submit(self, candidate: FeatureCandidate) -> FeatureResult:
        return await self.submit_handler(candidate)

    async def send_message(
        self,
        text: str,
        *,
        purpose: str,
        ttl_seconds: float = 300.0,
        priority: int = 0,
        dedup_key: str = "",
        cooldown_seconds: float = 0.0,
    ) -> FeatureResult:
        return await self.submit(
            FeatureCandidate(
                text=text,
                purpose=purpose,
                ttl_seconds=ttl_seconds,
                priority=priority,
                dedup_key=dedup_key,
                cooldown_seconds=cooldown_seconds,
            )
        )

    def set_state(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float,
    ) -> FeatureStateEntry:
        return self.states.set(
            scope_id=self.platform_id,
            key=key,
            source_id=self.feature_id,
            value=value,
            ttl_seconds=ttl_seconds,
        )

    def get_state(self, key: str) -> FeatureStateEntry | None:
        return self.states.get(scope_id=self.platform_id, key=key)


class FeatureModule(Protocol):
    descriptor: FeatureDescriptor

    async def start(self, context: FeatureContext) -> None: ...

    async def stop(self) -> None: ...

    async def interrupt(self) -> None: ...

    def status(self) -> FeatureStatus: ...

    async def execute(
        self,
        command_id: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


@dataclass(slots=True)
class ManagedFeature:
    module: FeatureModule
    descriptor: FeatureDescriptor
    phase: str = "registered"
    started: bool = False
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    event_unsubscribers: list[Callable[[], None]] = field(default_factory=list)
    context: FeatureContext | None = None


class FeatureCommandError(ValueError):
    def __init__(self, code: str, *, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


__all__ = [
    "FEATURE_PROMPT_MESSAGES_EXTRA_KEY",
    "Commentary",
    "FeatureCandidate",
    "FeatureCommandDescriptor",
    "FeatureCommandError",
    "FeatureCommentarySubmitter",
    "FeatureContext",
    "FeatureDescriptor",
    "FeatureInputContextLease",
    "FeatureJudge",
    "FeatureModule",
    "FeatureResult",
    "FeatureResultRecord",
    "FeatureStatus",
    "Judgment",
]
