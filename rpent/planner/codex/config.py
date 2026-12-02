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

"""Codex configuration overrides, MCP attachment, and initial reference image helper."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import openai_codex

from rpent.planner.codex.isolation import (
    PROVIDER_ENV_KEY,
    PROVIDER_ID,
    _codex_environment,
)

_REFERENCE_MARKER_RE = re.compile(
    r"\[(?:rpent|[a-z0-9_]+)-reference-sha256:([0-9a-f]{64})\]"
)


def build_codex_config(
    *,
    mcp_url: str | None,
    base_url: str | None,
    api_key: str | None,
    cwd: str,
) -> Any:
    """Build the Codex SDK config shared by the planner and the check."""
    env = _codex_environment()
    if api_key:
        env[PROVIDER_ENV_KEY] = api_key
    config_overrides = _codex_mcp_config_overrides(mcp_url=mcp_url, base_url=base_url)
    # Project development instructions and skills are excluded from planner context.
    config_overrides.append("project_doc_max_bytes=0")
    disabled_skills = [
        f"{{ path = {json.dumps(str(path.resolve()), ensure_ascii=False)}, enabled = false }}"
        for path in sorted((Path(cwd) / ".agents" / "skills").glob("*/SKILL.md"))
        if path.is_file()
    ]
    if disabled_skills:
        config_overrides.append(f"skills.config=[{', '.join(disabled_skills)}]")
    kwargs: dict[str, Any] = {
        "config_overrides": tuple(config_overrides),
        "cwd": cwd,
        "env": env,
        "experimental_api": True,
    }
    if codex_bin := os.environ.get("CODEX_BIN"):
        kwargs["codex_bin"] = codex_bin
    return openai_codex.CodexConfig(**kwargs)


def _codex_mcp_config_overrides(
    *,
    mcp_url: str | None,
    base_url: str | None,
) -> list[str]:
    config: list[tuple[str, Any]] = []
    if mcp_url:
        config.append(("mcp_servers.rpent.url", mcp_url))
    if base_url:
        normalized = base_url.rstrip("/")
        if not normalized.endswith("/v1"):
            normalized = normalized + "/v1"
        config.extend(
            [
                ("model_provider", PROVIDER_ID),
                (f"model_providers.{PROVIDER_ID}.name", PROVIDER_ID),
                (f"model_providers.{PROVIDER_ID}.base_url", normalized),
                (f"model_providers.{PROVIDER_ID}.wire_api", "responses"),
                (f"model_providers.{PROVIDER_ID}.env_key", PROVIDER_ENV_KEY),
            ]
        )
    model_context_window = os.environ.get("CODEX_MODEL_CONTEXT_WINDOW", None)
    if model_context_window is not None:
        config.append(("model_context_window", int(model_context_window)))
    auto_compact_token_limit = os.environ.get("CODEX_AUTO_COMPACT_TOKEN_LIMIT", None)
    if auto_compact_token_limit is not None:
        config.append(("model_auto_compact_token_limit", int(auto_compact_token_limit)))
    return [f"{key}={json.dumps(value)}" for key, value in config]


def _initial_dashboard_input(prompt: str):
    """Attach the operator-configured reference PNG when the instruction names its digest."""
    marker = _REFERENCE_MARKER_RE.search(prompt)
    if marker is None:
        return prompt
    path = os.environ.get("RPENT_REFERENCE_PNG") or next(
        (
            val
            for key, val in os.environ.items()
            if key.startswith("RPENT_") and key.endswith("_REFERENCE_PNG") and val
        ),
        None,
    )
    if not path:
        raise ValueError("Reference image is not configured")
    image = Path(path).read_bytes()
    digest = hashlib.sha256(image).hexdigest()
    if digest != marker.group(1) or not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Reference image does not match the requested PNG")
    return [
        openai_codex.TextInput(prompt),
        openai_codex.ImageInput(
            "data:image/png;base64," + base64.b64encode(image).decode("ascii")
        ),
    ]
