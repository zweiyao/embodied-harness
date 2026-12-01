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

"""Content-addressed generated perception tool store (never imports candidate code)."""

from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def validate_tools(tools: list[dict]) -> None:
    """Check declarations without importing candidate Python on the host."""
    names = set()
    for tool in tools:
        if set(tool) != {"name", "description", "parameters", "source"}:
            raise ValueError("each tool needs name, description, parameters, source")
        name = tool["name"]
        if not re.fullmatch(r"sensor_[a-z][a-z0-9_]{0,48}", name) or name in names:
            raise ValueError("tool names must be unique and start with sensor_")
        names.add(name)
        if not tool["description"] or len(tool["source"]) > 50000:
            raise ValueError("empty description or oversized source")
        schema = tool["parameters"]
        Draft202012Validator.check_schema(schema)
        if schema.get("type") != "object":
            raise ValueError("parameters must be an object schema")
        # Do not let schemas load external documents through the validator.
        if '"$ref"' in json.dumps(schema) or '"$dynamicRef"' in json.dumps(schema):
            raise ValueError("schema references are not supported")
        tree = ast.parse(tool["source"])
        if not any(
            isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body
        ):
            raise ValueError("source must define run(frames, params)")


class Library:
    """Store immutable snapshots; CURRENT can roll back without deleting evidence."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def save(self, tools: list[dict]) -> str:
        validate_tools(tools)
        version = digest(tools)
        path = self.root / f"{version}.json"
        if not path.exists():
            with path.open("x") as file:
                json.dump(tools, file, indent=2)
        self.load(version)
        return version

    def load(self, version: str) -> list[dict]:
        if not re.fullmatch(r"[0-9a-f]{64}", version):
            raise ValueError("invalid version")
        tools = json.loads((self.root / f"{version}.json").read_text())
        if digest(tools) != version:
            raise ValueError("library hash mismatch")
        validate_tools(tools)
        return tools

    def promote(self, version: str) -> None:
        self.load(version)
        temporary = self.root / ".CURRENT.tmp"
        temporary.write_text(version + "\n")
        temporary.replace(self.root / "CURRENT")
