# Copyright (c) 2026 uni-robot-agent contributors (MIT License).
# Adapted for RPent unified Codex provider gateway.

"""Cancellable model HTTP requests behind the synchronous provider boundary."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import CancelledError
from typing import Any

import httpx

from rpent.provider.hosting import HttpCallError, NullTracer


class ModelRequestCancelled(RuntimeError):
    def __init__(self, message: str, *, response: httpx.Response | None = None):
        super().__init__(message)
        self.response = response


class ModelTransport:
    """Own one HTTP event loop; cancellation waits for actual request cleanup."""

    def __init__(self, *, timeout_s: float, tracer: NullTracer | None = None):
        self._timeout = httpx.Timeout(timeout_s, connect=10, pool=10)
        self._tracer = tracer or NullTracer()
        self._lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._ready = threading.Event()
        self._cancelled = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client: httpx.AsyncClient | None = None
        self._client_closed = False
        self._startup_error: BaseException | None = None
        self._tasks: set[asyncio.Task] = set()
        self._closed = False
        self._shutdown_future: Any = None
        self._stop_requested = False

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            # Inherit host network environment (never override proxy variables or trust_env).
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=32),
            )
        except BaseException as error:
            self._startup_error = error
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.close()

    async def _request(
        self, method: str, url: str, options: dict[str, object]
    ) -> httpx.Response:
        if self._cancelled.is_set():
            raise asyncio.CancelledError
        task = asyncio.current_task()
        assert task is not None and self._client is not None
        self._tasks.add(task)
        try:
            return await self._client.request(method, url, **options)
        finally:
            self._tasks.remove(task)

    def request(
        self,
        method: str,
        url: str,
        *,
        content: bytes,
        headers: dict[str, str],
        check: bool = True,
    ) -> httpx.Response:
        outgoing = dict(headers)
        with self._lock:
            if self._cancelled.is_set():
                raise ModelRequestCancelled("Model request cancelled")
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="provider-http", daemon=True
                )
                self._thread.start()
                self._ready.wait()
            if self._startup_error is not None:
                raise RuntimeError(
                    "Model HTTP transport failed to start"
                ) from self._startup_error
            assert self._loop is not None
            future = asyncio.run_coroutine_threadsafe(
                self._request(method, url, {"content": content, "headers": outgoing}),
                self._loop,
            )
        try:
            response = future.result()
        except CancelledError as error:
            raise ModelRequestCancelled("Model request cancelled") from error
        if self._cancelled.is_set():
            raise ModelRequestCancelled("Model request cancelled", response=response)
        if check and not 200 <= response.status_code < 300:
            raise HttpCallError(response)
        return response

    def _cancel_active(self) -> None:
        for task in tuple(self._tasks):
            if not task.cancelling():
                task.cancel()

    def cancel(self) -> None:
        with self._lock:
            self._cancelled.set()
            if self._loop is not None and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._cancel_active)

    async def _shutdown(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._client is not None:
            await self._client.aclose()
        self._client_closed = True
        assert self._loop is not None
        await self._loop.shutdown_asyncgens()
        await self._loop.shutdown_default_executor()

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self.cancel()
            if self._thread is not None:
                if self._startup_error is None and self._loop is not None:
                    if (
                        self._client_closed
                        and self._shutdown_future is not None
                        and self._shutdown_future.done()
                        and (
                            self._shutdown_future.cancelled()
                            or self._shutdown_future.exception() is not None
                        )
                    ):
                        self._shutdown_future = None
                    if self._shutdown_future is None:
                        self._shutdown_future = asyncio.run_coroutine_threadsafe(
                            self._shutdown(), self._loop
                        )
                    self._shutdown_future.result(timeout=5)
                    if not self._stop_requested:
                        self._loop.call_soon_threadsafe(self._loop.stop)
                        self._stop_requested = True
                self._thread.join(timeout=5)
                if self._thread.is_alive():
                    raise TimeoutError("Model HTTP transport cleanup is still running")
            self._closed = True
