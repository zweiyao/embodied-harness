# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Manual experiment catalog, immutable selections and durable run evidence."""

from __future__ import annotations

import copy
import difflib
import hashlib
import inspect
import json
import os
import shutil
import threading
from contextlib import contextmanager
from pathlib import Path

from rpent.evaluation.journal import (
    RunJournal,
    clean,
    redact_secrets,
    source_snapshot,
    stamp,
    termination_reason,
    write_json,
)
from rpent.robots.base import resolve_robot_module, resolve_robot_submodule
from rpent.tools.generated_library import Library

__all__ = [
    "RunJournal",
    "Workbench",
    "clean",
    "native_catalog",
    "publish",
    "redact_secrets",
    "source_snapshot",
    "stamp",
    "termination_reason",
    "write_json",
]


def native_catalog(
    robot: str = "libero", *, control_mode: str = "native"
) -> list[dict]:
    module = resolve_robot_module(robot)
    fn = module.native_catalog
    if "control_mode" in inspect.signature(fn).parameters:
        return fn(control_mode=control_mode)
    return fn()


class Workbench:
    def __init__(self, config, *, robot: str = "libero"):
        from rpent.dashboard.catalog import load_sources

        self.config = config
        self.robot = robot
        if config.get("robot", "libero") != robot:
            raise ValueError("Workbench configuration belongs to another robot")
        self.root = Path(config["runs_root"]).resolve()
        history_roots = config.get("history_roots", [])
        if not isinstance(history_roots, list) or any(
            not isinstance(root, str) or not root for root in history_roots
        ):
            raise ValueError("history_roots must be a list of directory paths")
        self.history_roots = [Path(root).resolve() for root in history_roots]
        self.library = Path(config["library_root"]).resolve()
        self.catalog_sources = load_sources(os.environ.get("RPENT_TOOL_CATALOG"))
        self.profiles = {
            p["id"]: {**p, "reasoning_effort": p.get("reasoning_effort") or "none"}
            for p in config["models"]
        }
        if config.get("bailian_analysis_profiles"):
            bailian = resolve_robot_submodule(robot, "bailian")
            source = self.profiles["qwen3.8-flash"]
            for name in bailian.MODELS:
                profile = {**source, **bailian.model_profile(name)}
                self.profiles[profile["id"]] = profile
        self.checks: dict[str, dict] = {}
        self.environment_lock = threading.RLock()
        self.pilot = None
        self.pilot_cell = None
        self.pilot_freeze = None
        self.pilot_defaults: dict = {}

    def _pilot_adapter(self, *, required: bool = False):
        factory = getattr(resolve_robot_module(self.robot), "pilot_adapter", None)
        if factory is None:
            if required:
                raise ValueError("Pilot cells are available only for UniVTAC")
            return None
        return factory()

    def bind_pilot(self, root, cell, *, freeze_id=None, run_options=None):
        """Bind server-owned pilot settings; HTTP may change only the cell."""
        self._pilot_adapter(required=True).bind_pilot(
            self, root, cell, freeze_id=freeze_id, run_options=run_options
        )

    def pilot_setup(self, selected_cell=None):
        """Read current protocol slots and usage without reserving an episode."""
        if self.pilot is None:
            return None
        adapter = self._pilot_adapter()
        return adapter.pilot_setup(self, selected_cell) if adapter is not None else None

    def _pilot_frozen_bundle(self):
        return self._pilot_adapter(required=True).frozen_bundle(self)

    def _available_pilot_cell(self, cell_id):
        if self.pilot is None:
            raise ValueError("This dashboard has no server-configured pilot")
        return self._pilot_adapter(required=True).available_pilot_cell(self, cell_id)

    def validate_pilot_request(self, request):
        """Check the effective claimed configuration before any run starts."""
        if self.pilot is None:
            if "pilot_cell" in request:
                raise ValueError("This dashboard has no server-configured pilot")
            return
        self._pilot_adapter(required=True).validate_pilot_request(self, request)

    def after_task_finish(self, output_dir: Path) -> None:
        adapter = self._pilot_adapter()
        if adapter is not None:
            adapter.after_task_finish(Path(output_dir))

    def recover_interrupted(self):
        for path in self.root.glob("*/tasks/*/manifest.json"):
            final = path.parent / "outcome.json"
            if not final.exists():
                write_json(
                    final,
                    {
                        "status": "abnormal_exit",
                        "environment_success": None,
                        "error": "Previous server exited before finalization; inspect flushed events and states.",
                    },
                )
            self.after_task_finish(path.parent)

    @classmethod
    def from_env(cls, *, robot: str = "libero"):
        path = os.environ.get("RPENT_WORKBENCH")
        return cls(json.loads(Path(path).read_text()), robot=robot) if path else None

    def public_profiles(self):
        return [
            {
                **{
                    k: p.get(k)
                    for k in ("id", "label", "planner", "model", "reasoning_effort")
                },
                **({"fixed_tools": p["fixed_tools"]} if p.get("fixed_tools") else {}),
            }
            for p in self.profiles.values()
        ]

    def catalog(self):
        from rpent.dashboard.catalog import combined_catalog, generated_catalog

        mode = self.config.get("control_mode")
        result = (
            native_catalog(self.robot, control_mode=mode)
            if mode and mode != "native"
            else native_catalog(self.robot)
        )
        result += generated_catalog(self.library, runs_root=self.root)
        return combined_catalog(result, robot=self.robot, sources=self.catalog_sources)

    def selection(self, ids=None):
        catalog = {t["id"]: t for t in self.catalog()}
        robot_module = resolve_robot_module(self.robot)
        if ids is None:
            default_filter = getattr(robot_module, "default_tool_selected", None)
            ids = [
                i
                for i, t in catalog.items()
                if t["origin"] == "native"
                and t["selectable"]
                and (default_filter(t) if callable(default_filter) else True)
            ]
        if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
            raise ValueError("tools must be a list of catalog IDs")
        if len(ids) != len(set(ids)) or any(i not in catalog for i in ids):
            raise ValueError("Unknown or duplicate tool/version")
        selected = [catalog[i] for i in ids]
        for item in selected:
            if not item["selectable"]:
                raise ValueError(f"{item['name']}: {item['incompatibility_reason']}")
        names = [t["name"] for t in selected]
        if "finish" not in names or len(names) != len(set(names)):
            raise ValueError("finish is required; select one version per tool name")
        for t in selected:
            missing = set(t.get("dependencies", [])) - set(names)
            if missing:
                raise ValueError(f"{t['name']} requires: {', '.join(sorted(missing))}")
        validate = getattr(robot_module, "validate_selection", None)
        if validate is not None:
            validate(selected)
        return selected

    def normalize(self, payload):
        allowed = {
            "model_profile",
            "tools",
            "max_turns",
            "max_tokens",
            "planner_timeout_s",
        }
        if self.pilot is not None:
            allowed.add("pilot_cell")
        if set(payload) - allowed:
            raise ValueError("Use the configured model profile and tool catalog")
        if "model_profile" in payload and payload["model_profile"] not in self.profiles:
            raise ValueError("Unknown model profile")
        if "tools" in payload:
            self.selection(payload["tools"])
        if "pilot_cell" in payload:
            self._available_pilot_cell(payload["pilot_cell"])
        return payload

    def prepare(self, request):
        if {"pilot_root", "pilot_freeze"} & request.keys():
            raise ValueError("Pilot root and frozen bundle are server-owned settings")
        if self.pilot is not None:
            request = {**self.pilot_defaults, "pilot_cell": self.pilot_cell, **request}
        profile_id = request.get("model_profile", next(iter(self.profiles)))
        if not self.checks.get(profile_id, {}).get("ok"):
            raise ValueError("请先在开始页检查所选模型连接")
        profile = next(
            (
                p
                for p in self.config.get("setup", {}).get("profiles", [])
                if p.get("robot") == self.robot
            ),
            {},
        )
        for field in profile.get("task_fields", []):
            values = (
                field["options_by"].get(str(request.get(field["depends_on"])), [])
                if "depends_on" in field
                else field["options"]
            )
            if str(request.get(field["name"])) not in {
                str(value) for value, _ in values
            }:
                raise ValueError(
                    f"Unsupported task field {field['name']}: {request.get(field['name'])}"
                )
        if self.profiles[profile_id].get("bailian_profile"):
            bailian = resolve_robot_submodule(self.robot, "bailian")
            selected = bailian.selected_tools()
        else:
            selected = self.selection(request.get("tools"))
        filter_tools = getattr(
            resolve_robot_module(self.robot), "filter_task_tools", None
        )
        if callable(filter_tools):
            selected = filter_tools(selected, config=self.config, request=request)
        prepared = {
            **request,
            "model_profile": profile_id,
            "tools": [t["id"] for t in selected],
            "frozen_tools": selected,
        }
        self.validate_pilot_request(prepared)
        if (
            self.pilot
            and self.pilot._cell(prepared["pilot_cell"])["stage"] == "validate"
        ):
            prepared["frozen_tools"] = copy.deepcopy(
                self._pilot_frozen_bundle()["conditions"]["E"]["tools"]
            )
        return prepared

    @contextmanager
    def environment(self, profile_id):
        profile = self.profiles[profile_id]
        self.environment_lock.acquire()
        keys = ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_HOME")
        before = {k: os.environ.get(k) for k in keys}
        try:
            for k in keys:
                os.environ.pop(k, None)
            if profile.get("key_file"):
                os.environ["OPENAI_API_KEY"] = (
                    Path(profile["key_file"]).read_text().strip()
                )
            if profile.get("codex_home"):
                os.environ["CODEX_HOME"] = profile["codex_home"]
            yield profile
        finally:
            for k, v in before.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            self.environment_lock.release()

    def check(self, profile_id):
        from rpent.planner.check import LlmCheckRequest, check_llm

        if profile_id not in self.profiles:
            raise ValueError("Unknown model profile")
        request_id = (
            self.pilot.reserve_offline("connectivity", None, []) if self.pilot else None
        )
        try:
            with self.environment(profile_id) as p:
                result = check_llm(
                    LlmCheckRequest(
                        planner=p["planner"],
                        model=p["model"],
                        base_url=p.get("base_url"),
                        timeout_s=60,
                    )
                ).as_dict()
        except BaseException as exc:
            if request_id is not None:
                failure = clean(
                    {
                        "ok": False,
                        "status": "error",
                        "detail": f"{type(exc).__name__}: {exc}",
                        "checked_at": stamp(),
                    }
                )
                self.checks[profile_id] = failure
                self.pilot.finish_offline(
                    request_id, {"model_profile": profile_id, **failure}
                )
            raise
        result["checked_at"] = stamp()
        self.checks[profile_id] = clean(result)
        if request_id is not None:
            self.pilot.finish_offline(
                request_id, {"model_profile": profile_id, **self.checks[profile_id]}
            )
        return self.checks[profile_id]

    def runs(self):
        result = []
        seen = set()
        paths = (
            (source, path)
            for source in [self.root, *self.history_roots]
            for path in source.glob("*/tasks/*/dashboard_config.json")
        )
        for source, path in paths:
            root = path.parent.resolve()
            if root in seen or not root.is_relative_to(source):
                continue
            seen.add(root)
            try:
                config = json.loads(path.read_text())
                if config.get("robot", self.robot) != self.robot:
                    continue
                manifest = root / "manifest.json"
                data = json.loads(manifest.read_text()) if manifest.exists() else {}
                final = root / "outcome.json"
                outcome = json.loads(final.read_text()) if final.exists() else {}
                identity = (
                    str(path.parent.relative_to(self.root))
                    if source == self.root
                    else f"history:{root}"
                )
                result.append(
                    {
                        "id": hashlib.sha256(identity.encode()).hexdigest()[:20],
                        "instruction": self._run_instruction(root),
                        "path": str(root),
                        "config": config,
                        "manifest": data,
                        "outcome": outcome,
                        "has_replay": (root / "replay.html").is_file(),
                        "updated": path.stat().st_mtime,
                    }
                )
            except (OSError, ValueError):
                continue
        return sorted(result, key=lambda x: x["updated"], reverse=True)

    @staticmethod
    def _run_instruction(root):
        try:
            states = json.loads((root / "states.json").read_text())
            for step in states.get("steps", []):
                instruction = step.get("extras", {}).get("task_language")
                if isinstance(instruction, str) and instruction.strip():
                    return instruction
        except (OSError, ValueError):
            pass
        return None

    def run(self, run_id):
        for item in self.runs():
            if item["id"] == run_id:
                root = Path(item["path"])
                item["files"] = sorted(
                    str(p.relative_to(root))
                    for p in root.rglob("*")
                    if p.is_file()
                    and (
                        not p.is_symlink()
                        or (
                            p == root / "episode.mp4"
                            and p.resolve().is_relative_to(root.resolve())
                        )
                    )
                )
                return item
        raise ValueError("Unknown run")

    def delete_run(self, run_id: str) -> None:
        """Permanently remove one finalized record from a configured run root."""
        item = next((run for run in self.runs() if run["id"] == run_id), None)
        if item is None:
            raise ValueError("Unknown run")
        root = Path(item["path"])
        if root.parent.name != "tasks" or root.parent.parent.parent not in (
            self.root,
            *self.history_roots,
        ):
            raise PermissionError("Record is outside the configured task directories")
        if root.is_symlink() or root.resolve() != root:
            raise PermissionError("Record directory changed or contains a symlink")
        if not (root / "outcome.json").is_file():
            raise RuntimeError("记录尚未结束归档，不能删除")
        events = root / "events.jsonl"
        if events.exists():
            with events.open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                stream.seek(max(0, stream.tell() - 65536))
                tail = stream.read().splitlines()
            try:
                ended = bool(tail) and json.loads(tail[-1]).get("kind") == "run_end"
            except (ValueError, AttributeError):
                ended = False
            if not ended:
                raise RuntimeError("记录尚未结束归档，不能删除")
        # rmtree unlinks nested symlinks without deleting their external targets.
        shutil.rmtree(root)

    def artifact(self, run_id, name):
        root = Path(self.run(run_id)["path"]).resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("Unknown artifact")
        return path


def publish(library_root, tool, metadata):
    """Called explicitly by Codex; publication never selects a tool for a run."""
    library = Library(Path(library_root))
    version = library.save([tool])
    path = Path(library_root) / f"{version}.meta.json"
    if not path.exists() and metadata.get("previous_version"):
        (previous,) = library.load(metadata["previous_version"])
        metadata = {
            **metadata,
            "diff": "".join(
                difflib.unified_diff(
                    previous["source"].splitlines(True),
                    tool["source"].splitlines(True),
                    fromfile=metadata["previous_version"],
                    tofile=version,
                )
            ),
        }
    if not path.exists():
        write_json(
            path,
            {
                "created_at": stamp(),
                "dependencies": [],
                "validation": "unverified",
                "input_contract": "Up to 4 recorded frames; calibrated 256x256 RGB/depth/world in metres; proprioception and SAM3 masks.",
                **metadata,
            },
        )
    # Published tools expose only the latest version of each name. Runs own
    # their frozen source, so removing library entries cannot rewrite history.
    for old_meta in list(library.root.glob("*.meta.json")):
        old_version = old_meta.name.removesuffix(".meta.json")
        if old_version != version:
            (old_tool,) = library.load(old_version)
            if old_tool["name"] == tool["name"]:
                old_meta.unlink()
                (library.root / f"{old_version}.json").unlink()
    return version
