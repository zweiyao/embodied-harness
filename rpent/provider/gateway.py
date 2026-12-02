# Copyright (c) 2026 uni-robot-agent contributors (MIT License).
# Adapted for RPent unified Codex provider gateway.

"""Loopback Responses-API gateway translating Codex SDK traffic to any upstream LLM."""

from __future__ import annotations

import asyncio
import json
import time
import traceback
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from rpent.provider.client import ModelClient
from rpent.provider.contracts import (
    DecodedResponse,
    EncodedRequest,
    LocalRequestProtocol,
    ModelBinding,
    ModelProtocol,
    PreparedReply,
    ProviderAdapter,
    RequestContext,
    RoutedModelProtocol,
)
from rpent.provider.hosting import (
    HttpServer,
    IdentityContextManager,
    PreparedContext,
    create_app,
)
from rpent.provider.protocols.responses import ResponsesProtocol
from rpent.provider.recording.exchanges import ExchangeStore, attach_wire_views
from rpent.provider.registry import build_provider_adapter
from rpent.utils.logging import get_logger

logger = get_logger("provider.gateway")

_HOP_BY_HOP_HEADERS = {
    "connection",
    "content-length",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


class ProviderGateway:
    """Forward Codex Responses requests to upstream Responses/Chat/Messages providers."""

    def __init__(
        self,
        upstream_base_url: str,
        *,
        host: str = "127.0.0.1",
        trace_dir: Path | str | None = None,
        artifacts: Any = None,
        save_raw_request: bool = False,
        save_exchanges: bool = True,
        adapter: ProviderAdapter | None = None,
        provider_profile: str | None = None,
        protocol: ModelProtocol | None = None,
        context_manager: Any = None,
        request_timeout_s: float = 600,
        max_retries: int = 0,
        retry_backoff_initial_s: float = 2,
        model_parallel_tool_calls: bool = True,
        model_binding: ModelBinding | None = None,
    ) -> None:
        if not upstream_base_url or not upstream_base_url.strip():
            raise ValueError("ProviderGateway requires a non-empty upstream_base_url")
        self._upstream_base_url = upstream_base_url.rstrip("/")
        self._host = host
        self._protocol = protocol or ResponsesProtocol()
        if adapter is None:
            profile_name = provider_profile or f"passthrough.{self._protocol.name}"
            adapter = build_provider_adapter(
                profile_name, client_protocol=self._protocol.name
            )
        self._adapter = adapter
        self._context_manager = context_manager or IdentityContextManager()
        self._trace = ExchangeStore(
            trace_dir,
            artifacts=artifacts,
            save_raw_request=save_raw_request,
            save_exchanges=save_exchanges,
            client_name=self._protocol.trace_client,
            usage_reader=self._protocol.response_usage,
        )
        self._client = ModelClient(
            upstream_base_url,
            adapter=self._adapter,
            protocol=self._protocol,
            context_manager=self._context_manager,
            request_timeout_s=request_timeout_s,
            max_retries=max_retries,
            retry_backoff_initial_s=retry_backoff_initial_s,
        )
        self._model_parallel_tool_calls = model_parallel_tool_calls
        self._model_binding = model_binding
        self._server: HttpServer | None = None

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("Provider gateway is not running")
        return f"http://{self._host}:{self._server.server_port}/v1"

    @property
    def trace_records(self) -> list[dict[str, Any]]:
        return self._trace.records

    def start(self) -> str:
        if self._server is not None:
            raise RuntimeError("Provider gateway is already running")
        router = APIRouter()

        @router.post("/{path:path}")
        async def forward(request: Request, path: str):
            del path
            raw_request = await request.body()
            request_path = request.url.path
            if request.url.query:
                request_path += "?" + request.url.query

            def forward_buffered():
                return self._forward(
                    request_path, raw_request, request.headers, request
                )

            if self._protocol.matches(request_path):
                response = self._protocol.buffered_stream_response(
                    _decode_json(raw_request),
                    request,
                    forward_buffered,
                )
                if response is not None:
                    return response
            return await run_in_threadpool(forward_buffered)

        app = create_app(
            router,
            on_close=self._client.close,
            max_request_bytes=512 * 1024 * 1024,
        )
        self._server = HttpServer(app, self._host)
        self._server.start_background()
        return self.base_url

    def _forward(self, request_path, raw_request, incoming_headers, request):
        if isinstance(self._protocol, LocalRequestProtocol):
            local = self._protocol.local_response(request_path)
            if local is not None:
                path = urlsplit(request_path).path
                logger.info(
                    "Local %s response: path=%s status=%s",
                    self._protocol.name,
                    path,
                    local.status,
                )
                return Response(
                    content=local.body,
                    status_code=local.status,
                    headers=dict(local.headers),
                )
        target = self._adapter.target_url(self._upstream_base_url, request_path)
        headers = {
            key: value
            for key, value in incoming_headers.items()
            if key.lower() not in _HOP_BY_HOP_HEADERS
            and key.lower() not in {"host", "accept-encoding"}
        }
        headers["Accept-Encoding"] = "identity"

        exchange: dict[str, Any] | None = None
        prepared: PreparedContext | None = None
        encoded: EncodedRequest | None = None
        reply: PreparedReply | None = None
        request_bytes = raw_request

        try:
            normalized = None
            routed = isinstance(self._protocol, RoutedModelProtocol)
            if routed or self._protocol.matches(request_path):
                request_json = _decode_json(raw_request)
                exchange = {
                    "wire_profile": self._adapter.profile_name,
                    "request_url": target,
                    "response": b"",
                    "response_headers": {},
                    "status": None,
                    "provider_complete": False,
                    "delivered": False,
                    "complete": False,
                    "client_disconnected": False,
                    "delivery_error": None,
                    "error": None,
                    "error_traceback": None,
                    "provider_attempts": [],
                    "started_at": time.time(),
                    "finished_at": None,
                    "persistence_error": None,
                    "context_policy": self._context_manager.policy_metadata,
                }
                attach_wire_views(
                    exchange,
                    client_request=request_json,
                    request_after_context=None,
                    request_to_provider=None,
                    response_from_provider=b"",
                    client_response=b"",
                    profile=self._adapter.profile_name,
                )
                self._trace.begin(exchange, request_bytes=raw_request)
                request_context = (
                    self._model_binding.request_context(request_json)
                    if self._model_binding
                    else RequestContext()
                )
                exchange["agent_metadata"] = request_context.metadata
                if routed:
                    normalized = self._protocol.normalize_request(
                        request_path, request_json
                    )
                source = self._protocol.generation_request(
                    normalized if normalized is not None else request_json,
                    self._model_parallel_tool_calls,
                )
                prepared, encoded = self._client.prepare_request(
                    source,
                    preserve_history=request_context.preserve_history,
                )
                provider_request = encoded.body
                exchange["context_policy"] = prepared.decision.to_dict()
                attach_wire_views(
                    exchange,
                    client_request=request_json,
                    request_after_context=prepared.effective,
                    request_to_provider=provider_request,
                    response_from_provider=b"",
                    client_response=b"",
                    profile=self._adapter.profile_name,
                )
                exchange["request"] = encoded.training_body
                try:
                    self._client.prepare_wire(provider_request, headers, exchange)
                finally:
                    self._trace.prepared(exchange)
                request_bytes = _encode_json(provider_request)

            status, response_headers, provider_response = self._client.send(
                target=target,
                request_bytes=request_bytes,
                headers=headers,
                exchange=exchange,
            )
            if exchange is not None:
                exchange["status"] = status
                exchange["response_headers"] = dict(response_headers.items())

            failure = exchange.get("response_error") if exchange is not None else None
            decoded = (
                self._adapter.decode_response(provider_response, encoded.decode_state)
                if encoded is not None and status == 200 and not failure
                else DecodedResponse(provider_response, provider_response)
            )
            client_response = (
                _encode_json(self._protocol.error_response(failure))
                if failure
                else decoded.body
            )
            if (
                exchange is not None
                and status == 200
                and not failure
                and self._model_binding
            ):
                reply = self._model_binding.prepare_response(
                    client_response,
                    f"exchange_{exchange['index']:04d}",
                    exchange["agent_metadata"],
                )
                client_response = reply.body
            if exchange is not None and encoded is not None:
                attach_wire_views(
                    exchange,
                    client_request=exchange.get("client_request"),
                    request_after_context=exchange.get("request_after_context"),
                    request_to_provider=exchange.get("request_to_provider"),
                    response_from_provider=provider_response,
                    client_response=client_response,
                    profile=self._adapter.profile_name,
                )
                exchange["request"] = encoded.training_body
                exchange["response"] = decoded.training_body
                exchange["provider_complete"] = True

            if normalized is not None and not failure and status == 200:
                response_headers = self._protocol.response_headers(
                    normalized, response_headers
                )

            return _GatewayResponse(
                self,
                request,
                exchange,
                reply,
                status=502 if failure else status,
                headers={"Content-Type": "application/json"}
                if failure
                else response_headers,
                body=client_response,
                complete=not failure,
            )
        except Exception as exc:  # noqa: BLE001
            if exchange is not None:
                exchange["error"] = f"{type(exc).__name__}: {exc}"
                exchange["error_traceback"] = traceback.format_exc()
            return _GatewayResponse(
                self,
                request,
                exchange,
                reply,
                status=502,
                headers={"Content-Type": "application/json"},
                body=_encode_json(self._protocol.exception_response(exc)),
                complete=False,
            )

    def stop(self, *, drain_timeout_s: float = 5) -> None:
        self._client.cancel()
        if self._server is None:
            self._client.close()
            return
        try:
            self._server.stop(timeout_s=drain_timeout_s)
        except TimeoutError as exc:
            raise TimeoutError(
                "Provider gateway still has active request(s); model traces are not frozen"
            ) from exc
        self._server = None

    def persist_report(self, report: dict[str, Any]) -> None:
        self._trace.persist_report(report)

    def __enter__(self) -> ProviderGateway:
        self.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.stop()


class _GatewayResponse(Response):
    """Commit response bindings only after the final ASGI body send succeeds."""

    def __init__(
        self,
        gateway: ProviderGateway,
        request: Request,
        exchange: dict[str, Any] | None,
        reply: PreparedReply | None,
        *,
        status: int,
        headers: Any,
        body: bytes,
        complete: bool,
    ):
        outgoing = {
            key: value
            for key, value in headers.items()
            if key.lower() not in _HOP_BY_HOP_HEADERS | {"content-encoding"}
        }
        super().__init__(content=body, status_code=status, headers=outgoing)
        self.gateway = gateway
        self.request = request
        self.exchange = exchange
        self.reply = reply
        self.complete = complete

    async def __call__(self, scope, receive, send):
        async def checked_send(message):
            if await self.request.is_disconnected():
                raise ConnectionResetError(
                    "Client disconnected before response delivery"
                )
            await send(message)

        try:
            await super().__call__(scope, receive, checked_send)
        except (Exception, asyncio.CancelledError) as exc:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(self._failed, exc, traceback.format_exc())
            if isinstance(exc, asyncio.CancelledError):
                raise
        else:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(self._written)
        finally:
            if self.exchange is not None:
                self.exchange["finished_at"] = time.time()
                with anyio.CancelScope(shield=True):
                    await run_in_threadpool(self.gateway._trace.finish, self.exchange)

    def _failed(self, error: BaseException, error_traceback: str) -> None:
        if self.exchange is not None:
            self.exchange["client_disconnected"] = isinstance(error, ConnectionError)
            self.exchange["delivery_error"] = f"{type(error).__name__}: {error}"
            if not isinstance(error, ConnectionError):
                self.exchange["error"] = self.exchange["delivery_error"]
                self.exchange["error_traceback"] = error_traceback
        if self.reply is not None and self.gateway._model_binding:
            self.gateway._model_binding.response_failed(self.reply)

    def _written(self) -> None:
        if self.exchange is not None:
            self.exchange["delivered"] = True
            self.exchange["complete"] = self.complete
        if self.reply is not None and self.gateway._model_binding:
            if self.complete:
                self.gateway._model_binding.response_written(self.reply)
            else:
                self.gateway._model_binding.response_failed(self.reply)


def _decode_json(value: bytes) -> dict[str, Any] | None:
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return None
    return decoded if isinstance(decoded, dict) else None


def _encode_json(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
