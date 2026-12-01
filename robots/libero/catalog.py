# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Read-only LIBERO native tool catalog without constructing simulator state."""

from __future__ import annotations

import hashlib
import inspect


def native_catalog() -> list[dict]:
    from robots.libero import tools
    from robots.libero.eef_control import EefControl
    from robots.libero.research.sensors import ACTIONS
    from rpent.tools import iter_tools
    from rpent.tools.common import CommonTools

    result = []
    for owner in (tools, tools.LiberoPrimitives, CommonTools, EefControl):
        for tool in iter_tools(owner):
            source = inspect.getsource(tool.handler)
            result.append(
                {
                    "id": "native:" + tool.name,
                    "name": tool.name,
                    "origin": "native",
                    "category": "control"
                    if tool.name in ACTIONS or owner is EefControl
                    else "auxiliary"
                    if owner is CommonTools
                    else "perception",
                    "description": tool.description,
                    "parameters": tool.input_schema,
                    "version": hashlib.sha256(source.encode()).hexdigest(),
                    "source": source,
                    "required": tool.name == "finish",
                    "dependencies": [],
                    "validation": "native",
                    "input_contract": "RPent 原生接口；保留原参数、图像与结果反馈",
                    "example": None,
                }
            )
    # Register the API adapter's image reader in the shared toolkit for parity.
    result.append(
        {
            "id": "native:read_image",
            "name": "read_image",
            "origin": "native",
            "category": "perception",
            "description": "Read a saved observation image by artifact name and step.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "step": {"type": "integer", "default": -1},
                },
                "required": ["name"],
            },
            "version": "shared-image-reader-v1",
            "required": False,
            "dependencies": [],
            "validation": "native",
            "source": None,
            "example": None,
        }
    )
    return sorted(result, key=lambda x: (x["category"], x["name"]))


def default_tool_selected(tool: dict) -> bool:
    """Keep optional move_eef unchecked by default until explicitly chosen."""
    return tool["name"] != "move_eef"
