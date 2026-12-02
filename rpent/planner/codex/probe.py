# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tool-free Codex connectivity and grounding probe execution."""

from __future__ import annotations

import base64
import os
import threading
from typing import Any

import openai_codex

from rpent.planner.codex.config import build_codex_config
from rpent.planner.codex.recorder import _get, _interrupt
from rpent.utils.config import get_repo_root


def build_probe_config(base_url: str | None = None) -> Any:
    """Build a Codex config for the connectivity probe (no MCP server attached)."""
    effective_url = base_url or os.environ.get("CODEX_BASE_URL", None)
    api_key = os.environ.get("CODEX_API_KEY", None) or (
        os.environ.get("OPENAI_API_KEY", None) if effective_url else None
    )
    return build_codex_config(
        mcp_url=None,
        base_url=effective_url,
        api_key=api_key,
        cwd=str(get_repo_root()),
    )


def run_probe_turn(
    config: Any,
    *,
    prompt: str,
    model: str | None,
    timeout_s: int,
    image_bytes: bytes | None = None,
    output_schema: dict[str, Any] | None = None,
) -> str:
    """Run one tool-free Codex turn and return its final assistant text."""
    options: dict[str, Any] = {
        "approval_mode": openai_codex.ApprovalMode.deny_all,
        "sandbox": openai_codex.Sandbox.read_only,
    }
    if model:
        options["model"] = model
    if service_tier := os.environ.get("CODEX_SERVICE_TIER", None):
        options["service_tier"] = service_tier

    state: dict[str, Any] = {}

    def _worker() -> None:
        try:
            with openai_codex.Codex(config=config) as codex:
                state["codex"] = codex
                thread = codex.thread_start(**options)
                turn_input: Any = prompt
                turn_options = dict(options)
                if image_bytes is not None:
                    turn_input = [
                        openai_codex.TextInput(prompt),
                        openai_codex.ImageInput(
                            "data:image/png;base64,"
                            + base64.b64encode(image_bytes).decode("ascii")
                        ),
                    ]
                if output_schema is not None:
                    turn_options["output_schema"] = output_schema
                turn = thread.turn(turn_input, **turn_options)
                state["turn"] = turn
                state["result"] = turn.run()
        except Exception as exc:  # surfaced to the caller below
            state["error"] = exc

    worker = threading.Thread(target=_worker, name="codex-probe", daemon=True)
    worker.start()
    worker.join(timeout=timeout_s)

    if worker.is_alive():
        _interrupt(state)
        worker.join(timeout=15)
        raise TimeoutError(f"the Codex SDK did not finish within {timeout_s}s.")

    if (exc := state.get("error")) is not None:
        raise exc

    result = state.get("result")
    if result is None:
        raise RuntimeError("the Codex SDK returned no turn result")

    status = str(_get(result, "status", "") or "")
    if status == "failed":
        error = _get(result, "error")
        raise RuntimeError(f"Codex turn failed: {_get(error, 'message', error)}")
    return str(_get(result, "final_response", "") or "")
