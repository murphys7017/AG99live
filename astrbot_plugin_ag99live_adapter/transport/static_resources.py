"""Minimal HTTP static resource server for the desktop AG99live body adapter."""

from __future__ import annotations

import json
import mimetypes
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from astrbot.api import logger

from ..avatar3d import Avatar3dProfileError, load_pmx_profile

_PMX_PROFILE_SUFFIX = ".pmx.profile.json"


def _allowed_cors_origin(origin: str | None) -> str | None:
    if not origin:
        return None
    if origin in {"null", "file://"}:
        return origin
    try:
        parsed = urlparse(origin)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if parsed.username or parsed.password:
        return None
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return None
    return origin


def _build_handler(routes: dict[str, Path]):
    normalized_routes = {prefix: path.resolve() for prefix, path in routes.items()}

    class StaticResourceHandler(SimpleHTTPRequestHandler):
        @staticmethod
        def _resolve_case_insensitive_path(root: Path, relative_parts: list[str]) -> Path | None:
            current = root
            for part in relative_parts:
                if not part or part in {".", ".."}:
                    return None
                exact = current / part
                if exact.exists():
                    current = exact
                    continue
                try:
                    matches = [
                        candidate
                        for candidate in current.iterdir()
                        if candidate.name.casefold() == part.casefold()
                    ]
                except OSError:
                    return None
                if len(matches) != 1:
                    return None
                current = matches[0]
            return current

        @classmethod
        def _resolve_pmx_asset_reference(
            cls,
            root: Path,
            relative: str,
        ) -> Path | None:
            parts = [part for part in relative.replace("\\", "/").split("/") if part]
            if len(parts) < 2:
                return None

            model_root = cls._resolve_case_insensitive_path(root, [parts[0]])
            if model_root is None or not model_root.is_dir():
                return None
            model_root = model_root.resolve()
            try:
                model_root.relative_to(root)
            except ValueError:
                return None

            resolved = cls._resolve_case_insensitive_path(model_root, parts[1:])
            if resolved is not None:
                resolved = resolved.resolve()
                try:
                    resolved.relative_to(root)
                except ValueError:
                    return None
                if resolved.is_file():
                    return resolved

            requested_name = parts[-1].casefold()
            try:
                candidates = [
                    candidate
                    for candidate in model_root.rglob("*")
                    if candidate.is_file()
                    and candidate.name.casefold() == requested_name
                ]
            except OSError:
                return None
            if len(candidates) == 1:
                candidate = candidates[0].resolve()
                try:
                    candidate.relative_to(root)
                except ValueError:
                    return None
                return candidate
            return None

        def _resolve_static_path(self, path: str) -> Path | None:
            parsed_path = urlparse(path).path
            request_path = unquote(parsed_path)

            for prefix, root in normalized_routes.items():
                if request_path == prefix or request_path.startswith(prefix + "/"):
                    relative = request_path[len(prefix) :].lstrip("/\\")
                    target = (root / relative).resolve()
                    try:
                        target.relative_to(root)
                    except ValueError:
                        return None
                    if prefix == "/pmx_models" and not target.is_file():
                        target = self._resolve_pmx_asset_reference(root, relative)
                    return target

            return None

        def translate_path(self, path: str) -> str:
            target = self._resolve_static_path(path)
            if target is None:
                return str(Path("__missing__").resolve())
            return str(target)

        def end_headers(self) -> None:
            allowed_origin = _allowed_cors_origin(self.headers.get("Origin"))
            if allowed_origin is not None:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            super().end_headers()

        def do_GET(self) -> None:  # noqa: N802
            self._send_static_file(include_body=True)

        def do_HEAD(self) -> None:  # noqa: N802
            self._send_static_file(include_body=False)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()

        def guess_type(self, path: str) -> str:
            content_type, _ = mimetypes.guess_type(path)
            return content_type or "application/octet-stream"

        def _send_static_file(self, *, include_body: bool) -> None:
            request_path = urlparse(self.path).path
            if request_path.startswith("/pmx_models/") and request_path.lower().endswith(
                _PMX_PROFILE_SUFFIX
            ):
                self._send_pmx_profile(
                    request_path[: -len(".profile.json")],
                    include_body=include_body,
                )
                return
            target = self._resolve_static_path(self.path)
            if target is None:
                self.send_error(404, "Not found.")
                return
            if target.is_dir():
                self.send_error(404, "Not found.")
                return
            if not target.is_file():
                self.send_error(404, "Not found.")
                return

            try:
                file_size = target.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", self.guess_type(str(target)))
                self.send_header("Content-Length", str(file_size))
                self.end_headers()
                if include_body:
                    with target.open("rb") as file_handle:
                        self._copy_file(file_handle)
            except (BrokenPipeError, ConnectionResetError):
                return
            except OSError as exc:
                logger.warning(
                    "Static resource request failed: path=%s error=%s",
                    urlparse(self.path).path,
                    exc,
                )

        def _send_pmx_profile(self, model_path: str, *, include_body: bool) -> None:
            # Resolve the actual PMX file first, within the existing static route.
            target = self._resolve_static_path(model_path)
            if target is None or not target.is_file():
                self.send_error(404, "PMX model not found.")
                return
            try:
                profile = load_pmx_profile(target.parent, require_resolved=True)
                if profile["asset"].get("relative_model_path") != target.name:
                    raise Avatar3dProfileError("Profile belongs to another PMX file.")
                body = json.dumps(
                    {
                        "schema_version": profile["schema_version"],
                        "profile_id": profile["profile_id"],
                        "profile_revision": profile["profile_revision"],
                        "source_hash": profile["source_hash"],
                        "status": profile["status"],
                        "resolved_mappings": profile["resolved_mappings"],
                        "presentation": profile.get("presentation", {}),
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
            except (Avatar3dProfileError, KeyError, OSError, UnicodeError) as exc:
                logger.warning("PMX runtime profile unavailable: %s", exc)
                self.send_error(422, "A valid resolved PMX profile is required.")
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if include_body:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                return

        def _copy_file(self, file_handle) -> None:
            while True:
                chunk = file_handle.read(1024 * 1024)
                if not chunk:
                    return
                self.wfile.write(chunk)

        def log_message(self, format: str, *args) -> None:
            return

    StaticResourceHandler.directory = os.fspath(Path.cwd())
    return StaticResourceHandler


class StaticResourceServer:
    """Threaded HTTP server that exposes a few static directories."""

    def __init__(
        self,
        host: str,
        port: int,
        routes: dict[str, Path],
    ):
        self.host = host
        self.port = port
        self.routes = routes
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._server is not None:
            return

        handler_cls = _build_handler(self.routes)
        self._server = ThreadingHTTPServer((self.host, self.port), handler_cls)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"desktop_ag99live_static_{self.port}",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            f"Desktop AG99live static resources listening on http://{self.host}:{self.port}"
        )

    def stop(self) -> None:
        if self._server is None:
            return

        self._server.shutdown()
        self._server.server_close()
        self._server = None

        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
