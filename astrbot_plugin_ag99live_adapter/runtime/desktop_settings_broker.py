"""桌面端配置的请求代理与统一配置同步。

这些配置（麦克风设备、按键绑定、渲染参数）物理上属于桌面端所在的那台机器，
但用户要在 AstrBot 的 Web 配置页里改它们。Adapter 保存 canonical snapshot，
并把 Web 页的请求发给当前连接的桌面端，等桌面端回结果，再交回 Web 页。

之所以可行，是因为 WebSocketTransport 是单客户端契约——一个 Adapter 实例只对应
一个桌面端，不存在"发给谁"的问题。

    同时缓存最近一次成功的应答，作为桌面端离线时页面要显示的配置快照。
    canonical snapshot 由 Adapter 配置文件持久化，客户端本地副本只用于应用。
"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Iterable
from uuid import uuid4

from astrbot.api import logger

from ..protocol.builder import build_system_desktop_settings_query

DESKTOP_SETTINGS_QUERY_TIMEOUT_SECONDS = 8.0
DESKTOP_SETTINGS_MIN_ESP32_SET_BUDGET_SECONDS = 7.25
DESKTOP_SETTINGS_SYNC_TIMEOUT_SECONDS = 20.0


class DesktopSettingsError(RuntimeError):
    """桌面端没能满足一次被代理的配置请求。code 直接作为失败原因返回。"""


class DesktopSettingsBroker:
    def __init__(
        self,
        *,
        send_json: Callable[[dict[str, Any]], Awaitable[bool]],
        is_connected: Callable[[], bool],
        get_canonical_snapshot: Callable[[], dict[str, dict[str, Any]]] | None = None,
        persist_entries: Callable[[dict[str, dict[str, Any]], bool], None] | None = None,
        is_allowed_key: Callable[[str], bool] | None = None,
        timeout_seconds: float = DESKTOP_SETTINGS_QUERY_TIMEOUT_SECONDS,
    ) -> None:
        self._send_json = send_json
        self._is_connected = is_connected
        self._get_canonical_snapshot = get_canonical_snapshot
        self._persist_entries = persist_entries
        self._is_allowed_key = is_allowed_key
        self._timeout_seconds = timeout_seconds
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._snapshot: dict[str, dict[str, Any]] = {}
        self._setting_locks: dict[str, asyncio.Lock] = {}
        self._applying_keys: set[str] = set()
        self._deferred_client_updates: dict[str, dict[str, Any]] = {}
        self._esp32_set_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return bool(self._is_connected())

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """最近一次已知的桌面端取值，桌面端离线时页面靠它显示而不是留空。"""
        return {key: dict(value) for key, value in self._snapshot.items()}

    async def query(
        self,
        *,
        key: str,
        action: str,
        value: str | None = None,
    ) -> dict[str, Any]:
        async with self._setting_locks.setdefault(key, asyncio.Lock()):
            if action == "set":
                return await self._apply_setting(key, value, save=True)
            return dict(await self._observe(key, action, value))

    async def _observe(
        self, key: str, action: str, value: str | None = None
    ) -> dict[str, Any]:
        before = self._snapshot.get(key)
        entry = await self._exchange(key=key, action=action, value=value)
        latest = self._snapshot.get(key)
        if action == "list" and latest is not None and latest is not before:
            # A local edit arrived while this read was in flight.
            entry.update(value=latest["value"], reportedAt=latest["reportedAt"])
        self._snapshot[key] = entry
        return entry

    async def _exchange(
        self,
        *,
        key: str,
        action: str,
        value: str | None = None,
    ) -> dict[str, Any]:
        if not self.connected:
            raise DesktopSettingsError("desktop_client_offline")

        request_id = uuid4().hex
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout_seconds
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        esp32_set = action == "set" and key.startswith("esp32_display_")
        lock_acquired = False
        try:
            if esp32_set:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                await asyncio.wait_for(
                    self._esp32_set_lock.acquire(), remaining
                )
                lock_acquired = True
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            if (
                esp32_set
                and remaining < DESKTOP_SETTINGS_MIN_ESP32_SET_BUDGET_SECONDS
            ):
                raise asyncio.TimeoutError
            self._pending[request_id] = future
            sent = await asyncio.wait_for(
                self._send_json(
                    build_system_desktop_settings_query(
                        request_id=request_id,
                        key=key,
                        action=action,
                        value=value,
                    )
                ),
                remaining,
            )
            if not sent:
                raise DesktopSettingsError("desktop_client_send_failed")
            response_timeout = (
                self._timeout_seconds
                if esp32_set
                else deadline - loop.time()
            )
            if response_timeout <= 0:
                raise asyncio.TimeoutError
            result = await asyncio.wait_for(future, response_timeout)
        except asyncio.TimeoutError as exc:
            raise DesktopSettingsError("desktop_client_timeout") from exc
        finally:
            self._pending.pop(request_id, None)
            if lock_acquired:
                self._esp32_set_lock.release()

        if not result.get("ok"):
            raise DesktopSettingsError(
                str(result.get("error") or "desktop_client_rejected")
            )

        return self._entry_from_result(result)

    def record_client_update(self, payload: dict[str, Any]) -> bool:
        """Persist an unsolicited setting update sent by the desktop client."""
        update_id = str(payload.get("update_id") or "").strip()
        if not update_id.startswith("client-setting-"):
            return False
        key = str(payload.get("key") or "").strip()
        if not key or not isinstance(payload.get("value"), str):
            return False
        if self._is_allowed_key is not None and not self._is_allowed_key(key):
            return False
        entry = self._entry_from_result(payload)
        if key in self._applying_keys:
            self._deferred_client_updates[key] = entry
        else:
            self._record_client_edit(key, entry)
        return True

    @staticmethod
    def _entry_from_result(result: dict[str, Any]) -> dict[str, Any]:
        entry = {
            "value": str(result.get("value") or ""),
            "options": [
                {"id": str(item["id"]), "label": str(item["label"])}
                for item in result.get("options") or []
            ],
            "reportedAt": datetime.now(timezone.utc).isoformat(),
        }
        for field in ("minimum", "maximum", "step"):
            bound = result.get(field)
            if (
                isinstance(bound, (int, float))
                and not isinstance(bound, bool)
                and math.isfinite(bound)
            ):
                entry[field] = bound
        return entry

    def _save(
        self, entries: dict[str, dict[str, Any]], *, missing_only: bool = False
    ) -> None:
        if not entries or self._persist_entries is None:
            return
        try:
            self._persist_entries(entries, missing_only)
        except (OSError, RuntimeError) as exc:
            logger.error(
                "Desktop settings persistence failed keys=%s error=%s winerror=%s",
                ",".join(entries),
                type(exc).__name__,
                getattr(exc, "winerror", None),
            )
            raise DesktopSettingsError("desktop_setting_save_failed") from exc

    def _record_client_edit(self, key: str, update: dict[str, Any]) -> None:
        entry = {"options": [], **self._snapshot.get(key, {})}
        entry.update(value=update["value"], reportedAt=update["reportedAt"])
        self._snapshot[key] = entry
        try:
            self._save({key: entry})
        except DesktopSettingsError:
            # The unsolicited update has no save acknowledgement.
            pass

    async def _apply_setting(
        self, key: str, value: str | None, *, save: bool
    ) -> dict[str, Any]:
        self._applying_keys.add(key)
        try:
            entry = await self._observe(key, "set", value)
            superseded = False
            while (edit := self._deferred_client_updates.pop(key, None)) is not None:
                # A local edit supersedes the in-flight set. Restore it on the
                # desktop if the older request applied after the local change.
                self._record_client_edit(key, edit)
                if entry["value"] != edit["value"]:
                    entry = await self._observe(key, "set", edit["value"])
                    if entry["value"] != edit["value"]:
                        logger.warning("Desktop did not reapply local edit key=%s", key)
                superseded = True
            if save:
                if superseded:
                    raise DesktopSettingsError("desktop_setting_superseded")
                self._save({key: entry})
            return dict(entry)
        finally:
            self._applying_keys.discard(key)
            if (edit := self._deferred_client_updates.pop(key, None)) is not None:
                self._record_client_edit(key, edit)

    async def _sync_setting(self, key: str) -> dict[str, Any] | None:
        async with self._setting_locks.setdefault(key, asyncio.Lock()):
            canonical = self._get_canonical_snapshot() if self._get_canonical_snapshot else {}
            saved = canonical.get(key)
            if saved is None or "value" not in saved:
                return await self._observe(key, "list")
            expected = str(saved["value"] or "")
            entry = await self._apply_setting(key, expected, save=False)
            if entry["value"] != expected:
                logger.warning("Desktop settings replay returned a different value key=%s", key)
            return None

    async def synchronize_canonical_settings(self, keys: Iterable[str]) -> None:
        """Load the canonical Adapter settings into the connected desktop.

        The first connection imports the desktop's current values. Later
        connections re-apply the Adapter-owned values, so switching between TS
        and Native does not create a second persistent configuration.
        """
        if not self.connected:
            return
        key_list = [key.strip() for key in keys if key.strip()]
        deadline = asyncio.get_running_loop().time() + DESKTOP_SETTINGS_SYNC_TIMEOUT_SECONDS
        imports: dict[str, dict[str, Any]] = {}
        for key in key_list:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                logger.warning("Canonical desktop settings sync deadline expired")
                break
            try:
                entry = await asyncio.wait_for(self._sync_setting(key), remaining)
                if entry is not None:
                    imports[key] = entry
            except (DesktopSettingsError, asyncio.TimeoutError) as exc:
                # Retain the canonical value for the next compatible desktop runtime.
                log = (
                    logger.debug if str(exc) == "desktop_setting_unsupported"
                    else logger.warning
                )
                log(
                    "Canonical desktop setting was not synchronized key=%s reason=%s",
                    key,
                    exc,
                )
        try:
            # If the desktop reported a newer value while importing other
            # keys, don't persist an observation that is already obsolete.
            self._save(
                {
                    key: entry
                    for key, entry in imports.items()
                    if self._snapshot.get(key, {}).get("value") == entry["value"]
                },
                missing_only=True,
            )
        except DesktopSettingsError:
            # Replay finished; the transport's completion event is not a save receipt.
            pass

    def resolve(self, payload: dict[str, Any]) -> bool:
        """把桌面端的应答交回等待中的请求。返回是否命中了一个等待者。"""
        request_id = str(payload.get("request_id") or "").strip()
        future = self._pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(payload)
        return True

    def fail_pending(self, reason: str) -> None:
        """连接断开时立刻释放等待者，而不是让它们各自等到超时。"""
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(DesktopSettingsError(reason))
        self._pending.clear()
