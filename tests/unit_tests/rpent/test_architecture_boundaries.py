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

"""Architectural boundary guard tests enforcing unidirectional rpent -> robots layering."""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
RPENT_ROOT = REPO_ROOT / "rpent"
CONCRETE_ROBOTS = frozenset(
    {
        "robodojo",
        "libero",
        "flexiv",
        "univtac",
        "robocasa",
        "robotwin",
        "yam",
        "dual_franka",
    }
)


def test_rpent_never_statically_imports_concrete_robots() -> None:
    """Only rpent/robots/base.py may touch the top-level robots package."""
    allowed = {RPENT_ROOT / "robots" / "base.py"}
    violations: list[str] = []
    for path in sorted(RPENT_ROOT.rglob("*.py")):
        if path in allowed:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "robots" or alias.name.startswith("robots."):
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "robots" or node.module.startswith("robots."):
                    violations.append(f"{rel}:{node.lineno} from {node.module}")
    assert not violations, (
        "Static imports from rpent/ into concrete robots/ violate unidirectional layering:\n"
        + "\n".join(violations)
    )


def test_dashboard_and_planner_have_no_hardcoded_robot_branches() -> None:
    """Shared dashboard, planner, and session orchestration must use RobotSpec hooks."""
    guarded_roots = (
        RPENT_ROOT / "dashboard",
        RPENT_ROOT / "planner",
        RPENT_ROOT / "evaluation",
        RPENT_ROOT / "session",
        RPENT_ROOT / "cli" / "dashboard.py",
    )
    files: list[Path] = []
    for target in guarded_roots:
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            files.extend(sorted(target.rglob("*.py")))

    violations: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            operands = [node.left, *node.comparators]
            mentioned: set[str] = set()
            for expr in operands:
                if isinstance(expr, ast.Constant) and expr.value in CONCRETE_ROBOTS:
                    mentioned.add(str(expr.value))
                elif isinstance(expr, (ast.Set, ast.Tuple, ast.List)):
                    for elt in expr.elts:
                        if (
                            isinstance(elt, ast.Constant)
                            and elt.value in CONCRETE_ROBOTS
                        ):
                            mentioned.add(str(elt.value))
            # Workbench(config, *, robot="libero") checks config.get("robot", "libero") != robot
            if mentioned == {"libero"} and isinstance(node.left, ast.Call):
                continue
            if mentioned:
                violations.append(
                    f"{rel}:{node.lineno} hardcoded comparison against {sorted(mentioned)}"
                )
    assert not violations, (
        "Hardcoded concrete robot comparisons found in shared rpent modules:\n"
        + "\n".join(violations)
    )


def test_planner_never_imports_robot_components() -> None:
    """Planner layer must stay independent of rpent.robots.components."""
    violations: list[str] = []
    for path in sorted((RPENT_ROOT / "planner").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("rpent.robots.components"):
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("rpent.robots.components"):
                    violations.append(f"{rel}:{node.lineno} from {node.module}")
    assert not violations, (
        "Upward imports from rpent/planner into rpent/robots/components:\n"
        + "\n".join(violations)
    )
