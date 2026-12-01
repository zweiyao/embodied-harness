# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""UniVTAC pilot ledger hooks consumed by the shared Dashboard Workbench."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from robots.univtac.pilot import Pilot
from robots.univtac.pilot.execution import (
    BUDGET,
    restore_from_output,
    tools_match_for_execution,
)
from robots.univtac.robot_spec import TASKS


def bind_pilot(
    bench: Any,
    root: str | Path,
    cell: str,
    *,
    freeze_id: str | None = None,
    run_options: dict[str, Any] | None = None,
) -> None:
    """Bind server-owned pilot settings; HTTP may change only the cell."""
    pilot = Pilot(root)
    pilot._cell(cell)
    if not (pilot.root / "events.jsonl").is_file():
        raise ValueError("Pilot ledger does not exist")
    bench.pilot = pilot
    bench.pilot_cell = cell
    bench.pilot_freeze = freeze_id
    bench.pilot_defaults = dict(run_options or {})


def frozen_bundle(bench: Any) -> dict[str, Any]:
    frozen = bench.pilot._transaction(
        lambda events: (
            next((event["id"] for event in events if event["kind"] == "frozen"), None),
            None,
        )
    )
    if not bench.pilot_freeze or bench.pilot_freeze != frozen:
        raise ValueError("Configure the matching frozen bundle before validation")
    return bench.pilot.load_freeze(bench.pilot_freeze)


def pilot_setup(bench: Any, selected_cell: str | None = None) -> dict[str, Any] | None:
    """Read current protocol slots and usage without reserving an episode."""
    if bench.pilot is None:
        return None
    summary = bench.pilot.summary()
    used = {row["id"] for row in summary["rows"]}
    finished = {row["id"] for row in summary["rows"] if "termination_reason" in row}
    active = summary["episodes_reserved"] > summary["finished"]
    freeze_error = None
    try:
        frozen_bundle(bench)
    except (OSError, ValueError) as exc:
        freeze_error = str(exc)
    cells = []
    for cell in bench.pilot.manifest["cells"]:
        reason = None
        status = "available"
        if cell["id"] in used:
            status, reason = "used", "This pilot cell has already been used"
        elif cell["model"] == "script":
            status, reason = "script_only", "Script smoke cells are not model runs"
        elif cell["stage"] == "holdout":
            status = "blocked"
            reason = "Held-out experiments are not enabled in this dashboard"
        elif active:
            status, reason = "blocked", "Finish the active pilot episode first"
        elif summary["episodes_reserved"] >= summary["episode_limit"]:
            status, reason = "blocked", "Pilot episode budget exhausted"
        elif cell.get("optional") and summary["frozen"]:
            status, reason = "blocked", "Optional repair is closed after freezing"
        elif cell["stage"] in ("provisional", "validate"):
            required = 4 if cell["stage"] == "provisional" else 6
            if any(
                previous["id"] not in finished
                for previous in bench.pilot.manifest["cells"][:required]
            ):
                status = "blocked"
                reason = f"Finish the first {required} development attempts first"
            elif cell["stage"] == "validate" and freeze_error:
                status, reason = "blocked", freeze_error
        cells.append(
            {
                **cell,
                "task_index": TASKS.index(cell["task"]),
                "available": reason is None,
                "status": status,
                "reason": reason,
            }
        )
    return {
        "selected_cell": selected_cell or bench.pilot_cell,
        **{
            key: summary[key]
            for key in (
                "episodes_reserved",
                "episode_limit",
                "finished",
                "offline_requests",
                "offline_limit",
                "schema_version",
                "development_limit",
                "holdout_limits",
            )
        },
        "cells": cells,
    }


def available_pilot_cell(bench: Any, cell_id: Any) -> dict[str, Any]:
    if bench.pilot is None:
        raise ValueError("This dashboard has no server-configured pilot")
    if not isinstance(cell_id, str) or not cell_id:
        raise ValueError("pilot_cell must be a non-empty protocol cell ID")
    setup = pilot_setup(bench)
    assert setup is not None
    cell = next((c for c in setup["cells"] if c["id"] == cell_id), None)
    if cell is None:
        raise ValueError("Unknown pilot cell")
    if not cell["available"]:
        raise ValueError(cell["reason"])
    return cell


def validate_pilot_request(bench: Any, request: dict[str, Any]) -> None:
    """Check the effective claimed configuration before any run starts."""
    if bench.pilot is None:
        if "pilot_cell" in request:
            raise ValueError("This dashboard has no server-configured pilot")
        return
    cell = available_pilot_cell(bench, request.get("pilot_cell"))
    profile = bench.profiles[request["model_profile"]]
    if (
        request.get("suite") != "univtac"
        or type(request.get("task")) is not int
        or request["task"] != cell["task_index"]
        or type(request.get("seed")) is not int
        or request["seed"] != cell["seed"]
        or profile["model"].removeprefix("openai-chat:") != cell["model"]
    ):
        raise ValueError("Task, seed and model must match the selected pilot cell")
    if any(
        request.get(key) != BUDGET[key] for key in ("max_turns", "planner_timeout_s")
    ):
        raise ValueError(
            "Pilot requires 60 responses and a 3600-second planner budget"
        )
    if cell["stage"] == "provisional":
        generated = [
            tool
            for tool in request["frozen_tools"]
            if tool["origin"] == "generated"
        ]
        if not generated or any(
            tool.get("category") != "perception"
            or tool.get("validation") != "replay_passed"
            for tool in generated
        ):
            raise ValueError("Select replay-validated generated perception tools")
    elif cell["stage"] == "validate":
        expected = frozen_bundle(bench)["conditions"][cell["condition"]]["tools"]
        if not tools_match_for_execution(request["frozen_tools"], expected):
            raise ValueError(
                "Selected tools differ from the frozen validation condition"
            )


def after_task_finish(output_dir: Path) -> None:
    """Record terminal outcome in the pilot ledger when a pilot attempt exists."""
    if (output_dir / "pilot-attempt.json").exists():
        execution = restore_from_output(output_dir)
        if execution is not None and (output_dir / "outcome.json").is_file():
            execution.after_finish(
                json.loads((output_dir / "outcome.json").read_text())
            )
