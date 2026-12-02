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

"""Isolated CODEX_HOME environment, loopback proxy bypass, and skill mounting."""

from __future__ import annotations

import json
import os
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

PROVIDER_ID = "rpent_proxy"
PROVIDER_ENV_KEY = "RPENT_CODEX_PROVIDER_KEY"
_LOOPBACK_NO_PROXY_HOSTS = ("127.0.0.1", "localhost")


def _codex_environment() -> dict[str, str]:
    """Build the Codex child environment with direct access to its local MCP."""
    env = {**os.environ}
    entries: list[str] = []
    for key in ("NO_PROXY", "no_proxy"):
        entries.extend(item.strip() for item in env.get(key, "").split(","))
    entries = list(
        dict.fromkeys(item for item in (*entries, *_LOOPBACK_NO_PROXY_HOSTS) if item)
    )
    bypass = ",".join(entries)
    env["NO_PROXY"] = bypass
    env["no_proxy"] = bypass
    return env


def _toml_value(value: object) -> str:
    """Encode provider configuration values for Codex's TOML overrides."""
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(
                f"{json.dumps(key)}={_toml_value(item)}" for key, item in value.items()
            )
            + "}"
        )
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return json.dumps(value)


def _isolated_codex_environment(
    env: dict[str, str], home: Path, config_overrides: tuple[str, ...] = ()
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Reuse only model/provider settings and file credentials in a fresh home."""
    source_home = Path(env.get("CODEX_HOME", str(Path.home() / ".codex")))
    source_config = source_home / "config.toml"
    settings = {}
    if source_config.is_file():
        settings = tomllib.loads(source_config.read_text(encoding="utf-8"))
    # Explicit RPent provider overrides take precedence over these user defaults.
    overrides = []
    for key in (
        "model_provider",
        "model_providers",
        "openai_base_url",
        "chatgpt_base_url",
    ):
        value = settings.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            overrides.append(f"{key}={json.dumps(value)}")
        elif key == "model_providers":
            for name, provider in value.items():
                for field, item in provider.items():
                    # Provider entries are TOML primitives, arrays, or nested tables.
                    overrides.append(
                        f"model_providers.{json.dumps(name)}.{json.dumps(field)}="
                        + _toml_value(item)
                    )
    # Resolve RPent's overrides before deciding whether Codex login is needed.
    provider_name = settings.get("model_provider", "openai")
    providers = dict(settings.get("model_providers", {}))
    for override in config_overrides:
        values = tomllib.loads(override)
        provider_name = values.get("model_provider", provider_name)
        for name, fields in values.get("model_providers", {}).items():
            providers[name] = {**providers.get(name, {}), **fields}
    provider = providers.get(provider_name, {})
    requires_login = provider.get("requires_openai_auth", provider_name == "openai")

    auth = source_home / "auth.json"
    if auth.is_file():
        # Share normal token refresh without copying credentials into artifacts.
        (home / "auth.json").symlink_to(auth.resolve())
    elif requires_login and settings.get("cli_auth_credentials_store") in (
        "keyring",
        "auto",
    ):
        if not env.get("CODEX_API_KEY"):
            raise RuntimeError(
                "isolated grounding requires file-based Codex login or CODEX_API_KEY; "
                "OS keyring credentials cannot be reused under a temporary CODEX_HOME"
            )
    overrides.append('cli_auth_credentials_store="file"')
    return {**env, "CODEX_HOME": str(home)}, tuple(overrides)


def _check_codex_mcp_isolation(config: object) -> None:
    """Reject inherited enabled MCP servers before starting any model turn."""
    from openai_codex.client import CodexClient
    from openai_codex.generated.v2_all import ConfigReadResponse

    with CodexClient(config=config) as client:
        client.initialize()
        response = client.request(
            "config/read",
            {"cwd": config.cwd, "includeLayers": False},
            response_model=ConfigReadResponse,
        )
        effective = response.config.model_dump()
    servers = effective.get("mcp_servers", {})
    enabled = [name for name, server in servers.items() if server.get("enabled", True)]
    if enabled:
        raise RuntimeError(
            "grounding agent refuses inherited MCP servers: " + ", ".join(enabled)
        )


def _mount_configured_skills(home: Path) -> list[str]:
    """Link explicitly configured operator skills into the isolated Codex home."""
    configured = os.environ.get("RPENT_CODEX_SKILLS_DIR", "").strip()
    if not configured:
        return []
    source_root = Path(configured).expanduser().resolve()
    if not source_root.is_dir():
        raise ValueError(f"Configured skills directory does not exist: {configured}")
    skills_home = home / "skills"
    mounted: list[str] = []
    for entry in sorted(source_root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        if not (entry / "SKILL.md").is_file():
            continue
        skills_home.mkdir(parents=True, exist_ok=True)
        link = skills_home / entry.name
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(entry.resolve(), target_is_directory=True)
        mounted.append(entry.name)
    return mounted
