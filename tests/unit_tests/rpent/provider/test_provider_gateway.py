# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.

"""Offline protocol translation, secret redaction, and CodexPlanner gateway contracts."""

from __future__ import annotations

import base64
import gzip
import io
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from PIL import Image

from rpent.planner.codex import CodexPlanner
from rpent.provider import (
    ProviderGateway,
    build_provider_adapter,
    get_model_exchange_error,
    list_provider_profiles,
    open_provider_gateway,
    validate_provider_profile,
)
from rpent.provider.hosting import HttpServer, create_app
from rpent.provider.protocols.sse import decode_events
from tests.unit_tests.rpent.planner.test_codex_contracts import (
    FakeCodex,
    FakeToolkit,
    RecordingSink,
    install_fake_backend,
)


def _tiny_png_data_url() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(12, 34, 56)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def test_provider_registry_covers_all_responses_backends() -> None:
    profiles = set(list_provider_profiles(client_protocol="responses"))
    expected = {
        "passthrough.responses",
        "aliyun.chat_completions",
        "deepseek.chat_completions",
        "omnirouter.chat_completions",
        "omnirouter.messages",
        "moonshot.chat_completions",
        "minimax.chat_completions",
        "volcengine.responses",
        "tencent.responses",
    }
    assert expected <= profiles
    for name in expected:
        adapter = build_provider_adapter(name, client_protocol="responses")
        assert adapter.profile_name == name
    with pytest.raises(ValueError, match="Unknown provider profile"):
        validate_provider_profile("nonexistent.profile", client_protocol="responses")


def test_aliyun_chat_completions_translates_thinking_tools_and_images() -> None:
    adapter = build_provider_adapter("aliyun.chat_completions")
    png_url = _tiny_png_data_url()
    responses_req = {
        "model": "qwen3.8-max",
        "stream": True,
        "instructions": "You control a robot arm.",
        "reasoning": {"effort": "high"},
        "tools": [
            {
                "type": "function",
                "name": "mcp__rpent__view_env_state",
                "description": "Observe camera and EEF state.",
                "parameters": {"type": "object", "properties": {}},
            }
        ],
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Inspect the scene."},
                    {"type": "input_image", "image_url": png_url},
                ],
            },
            {
                "type": "function_call",
                "call_id": "call_obs_1",
                "name": "mcp__rpent__view_env_state",
                "arguments": "{}",
            },
            {
                "type": "function_call_output",
                "call_id": "call_obs_1",
                "output": [
                    {"type": "input_text", "text": '{"step": 0}'},
                    {"type": "input_image", "image_url": png_url},
                ],
            },
        ],
    }

    encoded = adapter.encode_request(responses_req)
    body = encoded.body
    assert (
        adapter.target_url(
            "https://bailian.invalid/compatible-mode/v1", "/v1/responses"
        )
        == "https://bailian.invalid/compatible-mode/v1/chat/completions"
    )
    assert body["model"] == "qwen3.8-max"
    assert body["enable_thinking"] is True
    assert body["messages"][0]["role"] == "system"
    assert body["tools"][0]["function"]["name"] == "mcp__rpent__view_env_state"

    # Simulate DashScope SSE stream with reasoning_content + tool_call
    chunks = [
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "model": "qwen3.8-max",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "reasoning_content": "The bowl is at center.",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_obs_2",
                                "type": "function",
                                "function": {
                                    "name": "mcp__rpent__view_env_state",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "model": "qwen3.8-max",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
        },
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "model": "qwen3.8-max",
            "choices": [],
            "usage": {
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "completion_tokens_details": {"reasoning_tokens": 18},
                "total_tokens": 150,
            },
        },
    ]
    sse_bytes = (
        "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    ).encode()
    decoded = adapter.decode_response(sse_bytes, encoded.decode_state)
    events, _ = decode_events(decoded.body)
    completed = next(e["response"] for e in events if e["type"] == "response.completed")
    item_types = [item["type"] for item in completed["output"]]
    assert "reasoning" in item_types
    assert "function_call" in item_types
    fn_item = next(i for i in completed["output"] if i["type"] == "function_call")
    assert fn_item["name"] == "mcp__rpent__view_env_state"
    assert completed["usage"]["input_tokens"] == 120
    assert completed["usage"]["output_tokens"] == 30


def test_omnirouter_messages_translates_claude_messages_to_responses() -> None:
    adapter = build_provider_adapter("omnirouter.messages")
    responses_req = {
        "model": "claude-sonnet-4-6",
        "stream": True,
        "instructions": "Be safe.",
        "reasoning": {"effort": "high"},
        "tools": [
            {
                "type": "function",
                "name": "mcp__rpent__finish",
                "description": "Finish episode.",
                "parameters": {
                    "type": "object",
                    "properties": {"status": {"type": "string"}},
                    "required": ["status"],
                },
            }
        ],
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Finish now."}],
            }
        ],
    }
    encoded = adapter.encode_request(responses_req)
    assert adapter.target_url("https://omni.invalid/v1", "/v1/responses").endswith(
        "/v1/messages"
    )
    assert encoded.body["model"] == "claude-sonnet-4-6"
    assert encoded.body["tools"][0]["name"] == "mcp__rpent__finish"

    anthropic_sse = (
        'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1","model":"claude-sonnet-4-6","usage":{"input_tokens":42,"output_tokens":1}}}\n\n'
        'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"toolu_1","name":"mcp__rpent__finish","input":{}}}\n\n'
        'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"status\\":\\"success\\"}"}}\n\n'
        'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
        'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":12}}\n\n'
        'event: message_stop\ndata: {"type":"message_stop"}\n\n'
    ).encode()
    decoded = adapter.decode_response(anthropic_sse, encoded.decode_state)
    events, _ = decode_events(decoded.body)
    completed = next(e["response"] for e in events if e["type"] == "response.completed")
    fn_item = next(i for i in completed["output"] if i["type"] == "function_call")
    assert fn_item["name"] == "mcp__rpent__finish"
    assert json.loads(fn_item["arguments"]) == {"status": "success"}


def test_gateway_loopback_roundtrip_redacts_secrets_and_externalizes_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEX_API_KEY", "sk-super-secret-bailian-token-123456")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    seen_upstream: list[dict[str, Any]] = []
    router = APIRouter()

    @router.post("/compatible-mode/v1/chat/completions")
    async def fake_bailian(request: Request):
        seen_upstream.append(
            {
                "auth": request.headers.get("authorization"),
                "body": json.loads(await request.body()),
            }
        )
        sse = (
            'data: {"id":"cmpl-1","object":"chat.completion.chunk","model":"qwen3.8-flash",'
            '"choices":[{"index":0,"delta":{"role":"assistant","content":"ok"},"finish_reason":null}]}\n\n'
            'data: {"id":"cmpl-1","object":"chat.completion.chunk","model":"qwen3.8-flash",'
            '"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
            'data: {"id":"cmpl-1","object":"chat.completion.chunk","model":"qwen3.8-flash",'
            '"choices":[],"usage":{"prompt_tokens":15,"completion_tokens":2,"total_tokens":17}}\n\n'
            "data: [DONE]\n\n"
        )
        return Response(content=sse, media_type="text/event-stream")

    @router.post("/compatible-mode/v1/fail-401")
    async def fake_401(request: Request):
        auth = request.headers.get("authorization", "")
        return JSONResponse(
            {"error": {"code": "invalid_api_key", "message": f"Rejected {auth}"}},
            status_code=401,
        )

    upstream = HttpServer(create_app(router))
    upstream_url = upstream.start_background()
    trace_dir = tmp_path / "provider_exchanges"
    png_url = _tiny_png_data_url()
    try:
        with ProviderGateway(
            f"{upstream_url}/compatible-mode/v1",
            provider_profile="aliyun.chat_completions",
            trace_dir=trace_dir,
            save_raw_request=True,
        ) as gateway:
            resp = httpx.post(
                f"{gateway.base_url}/responses",
                headers={
                    "Authorization": f"Bearer {os.environ['CODEX_API_KEY']}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": "qwen3.8-flash",
                    "stream": True,
                    "input": [
                        {
                            "type": "message",
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_text",
                                    "text": f"key={os.environ['CODEX_API_KEY']}",
                                },
                                {"type": "input_image", "image_url": png_url},
                            ],
                        }
                    ],
                },
                timeout=10.0,
            )
            assert resp.status_code == 200
            events, _ = decode_events(resp.content)
            completed = next(
                e["response"] for e in events if e["type"] == "response.completed"
            )
            assert completed["output"][0]["content"][0]["text"] == "ok"
            assert len(seen_upstream) == 1
            assert seen_upstream[0]["auth"].startswith("Bearer sk-super-secret")

        records = gateway.trace_records
        assert len(records) == 1 and records[0]["complete"] is True
        assert get_model_exchange_error(records) is None

        # Verify persisted traces externalized images and redacted secrets
        stored_images = list((trace_dir / "images").glob("*.png"))
        assert len(stored_images) == 1
        for gz in (trace_dir / "exchange_0000").glob("*.gz"):
            text = gzip.decompress(gz.read_bytes()).decode("utf-8")
            assert "sk-super-secret-bailian-token-123456" not in text
        meta_text = (trace_dir / "exchange_0000" / "meta.json").read_text()
        assert "sk-super-secret-bailian-token-123456" not in meta_text
    finally:
        upstream.stop()


def test_codex_planner_routes_through_provider_gateway_only_when_profile_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configs = install_fake_backend(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-provider-key-123456789")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    FakeCodex.events = [
        {
            "method": "turn/completed",
            "payload": {"turn": {"status": "completed", "duration_ms": 10}},
        }
    ]

    # 1. Default OpenAI Codex (no provider_profile): zero gateway hop
    direct_planner = CodexPlanner(
        output_dir=str(tmp_path / "direct"),
        repo_root=tmp_path,
        dashboard_events=RecordingSink(),
        model="gpt-6-astra",
        base_url="https://direct.example/v1",
    )
    direct_res = direct_planner.solve(
        system_prompt="sys",
        user_message="task",
        toolkit=FakeToolkit(),
        max_turns=2,
    )
    assert direct_res.error is None
    assert "provider_profile" not in direct_res.stats
    assert (
        'model_providers.rpent_proxy.base_url="https://direct.example/v1"'
        in configs[0]["config_overrides"]
    )
    assert not (tmp_path / "direct" / "provider_exchanges").exists()

    # 2. External model with provider_profile: routes via loopback ProviderGateway
    configs.clear()
    bridged_planner = CodexPlanner(
        output_dir=str(tmp_path / "bridged"),
        repo_root=tmp_path,
        dashboard_events=RecordingSink(),
        model="qwen3.8-max",
        base_url="https://bailian.example/compatible-mode/v1",
        provider_profile="aliyun.chat_completions",
    )
    bridged_res = bridged_planner.solve(
        system_prompt="sys",
        user_message="task",
        toolkit=FakeToolkit(),
        max_turns=2,
    )
    assert bridged_res.error is None
    assert bridged_res.stats["provider_profile"] == "aliyun.chat_completions"
    assert bridged_res.stats["provider_exchanges"] == 0
    assert any(
        entry.startswith('model_providers.rpent_proxy.base_url="http://127.0.0.1:')
        and entry.endswith('/v1"')
        for entry in configs[0]["config_overrides"]
    )
    report = json.loads(
        (tmp_path / "bridged" / "provider_exchanges" / "report.json").read_text()
    )
    assert report["provider_profile"] == "aliyun.chat_completions"

    # 3. Missing base_url with provider_profile fails fast before runtime
    with pytest.raises(ValueError, match="requires base_url"):
        CodexPlanner(
            output_dir=str(tmp_path / "invalid"),
            repo_root=tmp_path,
            dashboard_events=RecordingSink(),
            model="qwen3.8-max",
            provider_profile="aliyun.chat_completions",
        )
    with open_provider_gateway(None, provider_profile=None) as (url, gw):
        assert url is None and gw is None
