# Copyright (c) 2026 uni-robot-agent contributors (MIT License).
# Adapted for RPent unified Codex provider gateway.

"""Loopback ASGI host, inherited-network HTTP transport, and identity context policy."""

from __future__ import annotations

import asyncio
import copy
import math
import socket
import threading
import time
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool


class HttpCallError(RuntimeError):
    """HTTP failure retaining status, body bytes, and headers for diagnostics."""

    def __init__(self, response: httpx.Response):
        super().__init__(f"HTTP {response.status_code}: {response.text[:300]}")
        self.response = response
        self.status = response.status_code
        self.content = response.content
        self.headers = response.headers


class ServiceError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 409,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}

    def payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": str(self),
                "details": self.details,
            }
        }


class NullTracer:
    """No-op span tracer keeping provider transport free of telemetry deps."""

    enabled = False

    def span(self, _name: str, **_attrs: Any):
        return nullcontext()

    def use_context(self, _ctx: Any):
        return nullcontext()


@dataclass(frozen=True)
class ContextDecision:
    policy: str = "identity"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"policy": self.policy, **self.metadata}


@dataclass(frozen=True)
class PreparedContext:
    effective: dict[str, Any]
    decision: ContextDecision = field(default_factory=ContextDecision)


class IdentityContextManager:
    """Pass-through context manager; 10-image pruning is owned by the Codex binary."""

    policy_metadata: dict[str, Any] = {"policy": "identity"}

    def prepare(
        self,
        request: dict[str, Any],
        *,
        preserve_history: bool = False,
        wire_format: str = "responses",
    ) -> PreparedContext:
        del preserve_history, wire_format
        return PreparedContext(effective=copy.deepcopy(request))


class HttpTransport:
    """Synchronous HTTP client strictly inheriting host proxy/network settings."""

    def __init__(
        self,
        base_url: str = "",
        *,
        timeout_s: float = 450,
        connect_timeout_s: float = 10,
        max_connections: int = 32,
    ):
        if not all(
            math.isfinite(value) and value > 0
            for value in (timeout_s, connect_timeout_s)
        ):
            raise ValueError("HTTP timeouts must be positive finite seconds")
        self.connect_timeout_s = connect_timeout_s
        if base_url:
            parsed = urlsplit(base_url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("Service URL must be an absolute HTTP(S) base URL")
        self.base_url = base_url.rstrip("/")
        # Inherit host network environment (never set trust_env=False or proxy overrides).
        self.client = httpx.Client(
            timeout=httpx.Timeout(
                timeout_s, connect=connect_timeout_s, pool=connect_timeout_s
            ),
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_connections,
            ),
            follow_redirects=False,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        check: bool = True,
        timeout_s: float | None = None,
        data: Any = None,
        files: Any = None,
    ) -> httpx.Response:
        url = (
            path
            if path.startswith(("http://", "https://"))
            else self.base_url + "/" + path.lstrip("/")
        )
        options: dict[str, Any] = {}
        if timeout_s is not None:
            if not math.isfinite(timeout_s) or timeout_s <= 0:
                raise ValueError("HTTP timeout must be positive finite seconds")
            options["timeout"] = httpx.Timeout(
                timeout_s,
                connect=min(timeout_s, self.connect_timeout_s),
                pool=min(timeout_s, self.connect_timeout_s),
            )
        response = self.client.request(
            method,
            url,
            content=content,
            headers=dict(headers or {}),
            data=data,
            files=files,
            **options,
        )
        if check and not 200 <= response.status_code < 300:
            raise HttpCallError(response)
        return response

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> HttpTransport:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class _RequestBoundary:
    def __init__(self, app: Any, *, max_request_bytes: int):
        self.app = app
        self.limit = max_request_bytes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        try:
            length = int(headers.get(b"content-length", b"0"))
        except ValueError:
            await JSONResponse(
                {
                    "error": {
                        "code": "invalid_length",
                        "message": "Invalid Content-Length",
                    }
                },
                400,
            )(scope, receive, send)
            return
        body = bytearray()
        if length < 0 or length > self.limit:
            await self._too_large(scope, receive, send)
            return
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > self.limit:
                await self._too_large(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {
                    "type": "http.request",
                    "body": bytes(body),
                    "more_body": False,
                }
            return await receive()

        await self.app(scope, replay, send)

    async def _too_large(self, scope: Any, receive: Any, send: Any) -> None:
        await JSONResponse(
            {
                "error": {
                    "code": "request_too_large",
                    "message": "Request body exceeds service limit",
                }
            },
            413,
        )(scope, receive, send)


def create_app(
    router: Any,
    *,
    on_close: Any = None,
    max_request_bytes: int = 512 * 1024 * 1024,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            if on_close is not None:
                try:
                    await run_in_threadpool(on_close)
                except BaseException as error:
                    _app.state.shutdown_error = error
                    raise

    app = FastAPI(lifespan=lifespan, redirect_slashes=False)
    app.include_router(router)

    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, error: ServiceError):
        return JSONResponse(error.payload(), status_code=error.status)

    app.add_middleware(_RequestBoundary, max_request_bytes=max_request_bytes)
    return app


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config):
        super().__init__(config)
        self.startup_aborted = False
        self._serve_loop: asyncio.AbstractEventLoop | None = None
        self._serve_task: asyncio.Task[Any] | None = None

    @contextmanager
    def capture_signals(self):
        yield

    async def serve(self, sockets: Any = None) -> None:
        self._serve_loop = asyncio.get_running_loop()
        self._serve_task = asyncio.current_task()
        try:
            if self.startup_aborted:
                raise asyncio.CancelledError
            await super().serve(sockets=sockets)
        finally:
            self._serve_loop = self._serve_task = None

    def abort_startup(self) -> None:
        self.startup_aborted = self.should_exit = True
        loop, task = self._serve_loop, self._serve_task
        if loop is not None and task is not None:

            def cancel_if_starting() -> None:
                if not self.started:
                    task.cancel()

            try:
                loop.call_soon_threadsafe(cancel_if_starting)
            except RuntimeError:
                if not loop.is_closed():
                    raise


class HttpServer:
    """Loopback uvicorn server bound to an ephemeral port in a daemon thread."""

    def __init__(self, app: FastAPI, host: str = "127.0.0.1", port: int = 0):
        self.app = app
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind((host, port))
            self.address = self.socket.getsockname()
            self.server_port = self.address[1]
            self._server = _Server(
                uvicorn.Config(
                    app,
                    host=host,
                    port=port,
                    log_level="warning",
                    access_log=False,
                    lifespan="on",
                    proxy_headers=False,
                )
            )
        except BaseException:
            self.socket.close()
            raise
        self._thread: threading.Thread | None = None
        self._failure: BaseException | None = None
        self._start_lock = threading.Lock()
        self._start_claimed = False

    @property
    def url(self) -> str:
        return f"http://{self.address[0]}:{self.address[1]}"

    def _claim_start(self) -> None:
        with self._start_lock:
            if self._start_claimed or self.socket.fileno() == -1:
                raise RuntimeError(
                    "HTTP host cannot be started more than once or after close"
                )
            self._start_claimed = True

    def _run(self) -> None:
        try:
            try:
                self._server.run(sockets=[self.socket])
            except asyncio.CancelledError:
                if not self._server.startup_aborted:
                    raise
            if not self._server.started and not self._server.startup_aborted:
                raise RuntimeError("HTTP host failed to start")
            error = getattr(getattr(self.app, "state", None), "shutdown_error", None)
            if error is not None:
                raise RuntimeError("HTTP service cleanup failed") from error
        except BaseException as error:
            self._failure = error
            raise
        finally:
            self.socket.close()

    def start_background(
        self, *, timeout_s: float = 10, cleanup_timeout_s: float = 5
    ) -> str:
        if not all(
            math.isfinite(value) and value > 0
            for value in (timeout_s, cleanup_timeout_s)
        ):
            raise ValueError("HTTP startup timeouts must be positive finite seconds")
        self._claim_start()

        def run() -> None:
            try:
                self._run()
            except BaseException as error:  # noqa: BLE001
                self._failure = error

        self._thread = threading.Thread(
            target=run, name="provider-gateway", daemon=True
        )
        self._thread.start()
        deadline = time.monotonic() + timeout_s
        while not self._server.started:
            if not self._thread.is_alive():
                raise RuntimeError("HTTP host failed to start") from self._failure
            if time.monotonic() >= deadline:
                self._server.abort_startup()
                self._thread.join(cleanup_timeout_s)
                if self._thread.is_alive() and not self._server.started:
                    self.socket.close()
                raise TimeoutError("HTTP host startup timed out") from self._failure
            time.sleep(0.005)
        return self.url

    def stop(self, *, timeout_s: float = 5) -> None:
        self._server.should_exit = True
        with self._start_lock:
            if not self._start_claimed:
                self.socket.close()
        if self._thread is not None:
            self._thread.join(timeout_s)
            if self._thread.is_alive():
                raise TimeoutError("HTTP host still has active requests")
        if self._failure is not None:
            raise RuntimeError("HTTP host failed") from self._failure
