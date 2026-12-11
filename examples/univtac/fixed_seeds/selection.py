# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Tool selections used by the fixed-seed UniVTAC study."""

import json
from pathlib import Path

from robots.univtac import toolkit
from rpent.tools.generated_library import digest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def axis():
    definition = json.loads((HERE / "axis.json").read_text(encoding="utf-8"))
    definition["source"] = (HERE / "visible_bore.py.txt").read_text(encoding="utf-8")
    return definition


def selection(task, variant):
    evolved = variant != "native"
    tools = toolkit.native_catalog(
        include_memory=evolved, include_centering=evolved and task == 1
    )
    if not evolved or task == 2:
        tools = [item for item in tools if item["name"] != "depth_points"]
    if evolved:
        source = ROOT / "examples/univtac/tools/tactile_change_audit"
        audit = json.loads(source.with_suffix(".json").read_text(encoding="utf-8"))
        audit["source"] = source.with_suffix(".py").read_text(encoding="utf-8")
        sensors = [audit]
        if variant in ("boreskill", "height"):
            sensors.append(axis())
        for sensor in sensors:
            tools.append(
                dict(
                    sensor,
                    id="generated:" + sensor["name"],
                    category="perception",
                    origin="generated",
                    version=digest([sensor]),
                    dependencies=[],
                )
            )
    return tools
