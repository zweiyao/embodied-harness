# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Write an offline, deterministic HTML replay from a completed RPent run."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, UnidentifiedImageError

_PRIVATE_FIELDS = {
    "api_key",
    "access_token",
    "authorization",
    "password",
    "provider_details",
    "reasoning_content",
    "signature",
}
_SECRET = re.compile(r"(?i)\b(?:sk-[a-z0-9_-]{18,}|bearer\s+[a-z0-9._/-]{16,})\b")
_CAMERAS = {
    "cam_head": "头部",
    "cam_left_wrist": "左腕",
    "cam_right_wrist": "右腕",
    "agentview": "主视角",
    "wrist": "腕部",
    "episode": "任务录像",
}


def _json(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def _decode(value):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def _motion(result):
    if not isinstance(result, dict) or "error" in result:
        return False
    receipt = (result.get("log") or {}).get("result") or {}
    return isinstance(receipt, dict) and any(
        (receipt.get(k) or 0) > 0 for k in ("steps_used", "chunks_used")
    )


class Replay:
    """Resolve journal tool returns and image artifacts within one run."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.media = {}
        self.rows = []
        self.summaries = []
        self.start = None
        self.step = 0
        self.prompts = _json(self.root / "prompts.json")
        self.backend = "journal"
        self.instruction = ""
        self.image_keys = {}
        self.api_calls = {}
        self.native_calls = {}
        self.pending = defaultdict(deque)

    def clean(self, value):
        if isinstance(value, str):
            # Expand neither secrets nor process-local paths in the HTML.
            value = value.replace(str(self.root), "[本次实验]").replace(
                str(Path.home()), "[主目录]"
            )
            return _SECRET.sub("[已隐藏]", value)
        if isinstance(value, list):
            return [self.clean(v) for v in value]
        if isinstance(value, dict):
            return {
                k: self.clean(v)
                for k, v in value.items()
                if k.casefold() not in _PRIVATE_FIELDS
            }
        return value

    def image(self, path):
        path = path.resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            return None
        if path in self.image_keys:
            return self.image_keys[path]
        data = path.read_bytes()
        key = hashlib.sha256(data).hexdigest()
        if key not in self.media:
            try:
                with Image.open(io.BytesIO(data)) as image:
                    image = image.convert("RGB")
            except UnidentifiedImageError:
                return None
            image.thumbnail((1440, 960))
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=83)
            jpeg = base64.b64encode(output.getvalue()).decode()
            self.media[key] = "data:image/jpeg;base64," + jpeg
        self.image_keys[path] = key
        return key

    def attachment(self, item):
        if not isinstance(item, dict):
            return None
        path = item.get("artifact")
        return self.image(self.root / path) if path else None

    def new_row(self, at, label=""):
        self.start = self.start or at
        row = {
            "turn": len(self.rows) + 1,
            "label": label,
            "step_before": self.step,
            "step_after": self.step,
            "from_start": (at - self.start).total_seconds(),
            "reply": [],
            "calls": [],
            "usage": {},
            "items": [],
        }
        self.rows.append(row)
        return row

    def model_request(self, payload, at):
        self.backend = "api"
        row = self.new_row(at)
        row["request_time"] = at.isoformat()
        row["settings"] = self.clean(payload.get("model_settings"))
        row["messages"] = len(payload["messages"])
        for message in payload["messages"]:
            for part in message["parts"]:
                kind = part["part_kind"]
                content = part.get("content")
                if kind in ("tool-call", "tool-return"):
                    linked = self.api_calls.get(part.get("tool_call_id"))
                    if linked:
                        earlier, _ = linked
                        row["items"].append({"kind": kind, "turn": earlier["turn"]})
                if (
                    kind == "user-prompt"
                    and isinstance(content, str)
                    and content
                    and content != self.prompts.get("user")
                ):
                    row["items"].append({"kind": kind, "text": self.clean(content)})
                if kind in ("user-prompt", "tool-return") and isinstance(content, list):
                    for item in content:
                        if isinstance(item, dict) and item.get("kind") == "binary":
                            key = self.attachment(item.get("data"))
                            row["items"].append({"kind": "image", "media": key})
        row["image_count"] = sum(item["kind"] == "image" for item in row["items"])

    def model_response(self, payload, at):
        row = self.rows[-1]
        start = datetime.fromisoformat(row["request_time"])
        row["model_wait"] = (at - start).total_seconds()
        row["usage"] = self.clean(payload["usage"])
        row["reasoning_tokens"] = (payload["usage"].get("details") or {}).get(
            "reasoning_tokens"
        )
        row["finish_reason"] = payload.get("finish_reason")
        for part in payload["parts"]:
            if part["part_kind"] == "text":
                row["reply"].append(self.clean(part.get("content", "")))
            elif part["part_kind"] == "tool-call":
                call = {
                    "name": part["tool_name"],
                    "args": self.clean(_decode(part["args"])),
                    "images": [],
                }
                row["calls"].append(call)
                self.pending[call["name"]].append((row, call))
                if part.get("tool_call_id"):
                    self.api_calls[part["tool_call_id"]] = (row, call)

    def native_request(self, payload, at):
        name = payload["name"]
        if self.backend == "api":
            queue = self.pending[name]
            arguments = self.clean(payload["arguments"])
            for index, candidate in enumerate(queue):
                if candidate[1]["args"] == arguments:
                    del queue[index]
                    self.native_calls[payload["call_id"]] = candidate
                    return
            if queue:
                self.native_calls[payload["call_id"]] = queue.popleft()
                return
            row = self.rows[-1]
        else:
            row = self.new_row(at, name)
        call = {"name": name, "args": self.clean(payload["arguments"]), "images": []}
        row["calls"].append(call)
        self.native_calls[payload["call_id"]] = (row, call)

    def native_response(self, payload):
        link = self.native_calls.pop(payload["call_id"], None)
        if link is None:
            return
        row, call = link
        result = payload["result"]
        self.add_tool_result(row, call, result)
        call["tool_wait"] = payload.get("elapsed_s")
        call["images"] = [
            k for item in payload.get("images", []) if (k := self.attachment(item))
        ]

    def add_tool_result(self, row, call, result):
        call["result"] = self.clean(result)
        if not isinstance(result, dict):
            return
        call["motion"] = _motion(result)
        if isinstance(result.get("step"), int):
            self.step = max(self.step, result["step"])
            row["step_after"] = max(row["step_after"], result["step"])
        self.instruction = self.instruction or result.get("task_language") or ""

    def api_analysis_return(self, payload):
        event = payload.get("payload") or {}
        if self.backend != "api" or "result" not in event:
            return
        name = event.get("tool")
        # Native results use their journal call ID. Analysis tools only emit dashboard events.
        if name not in {"exec_command", "view_image"} or not self.pending[name]:
            return
        row, call = self.pending[name].popleft()
        result = _decode(event["result"])
        if isinstance(result, dict) and "output" in result:
            args = call.get("args") or {}
            if isinstance(args, dict) and "events.jsonl" in args.get("cmd", ""):
                result = {**result, "output": "[日志回读内容省略]"}
        self.add_tool_result(row, call, result)
        if name == "view_image" and isinstance(result, dict) and result.get("path"):
            supplied = Path(result["path"])
            path = (
                supplied if supplied.is_absolute() else self.root / "agent" / supplied
            )
            if key := self.image(path):
                call["images"] = [key]

    def sdk_event(self, record, at):
        method = record.get("method")
        payload = record.get("payload") or {}
        if method == "thread/tokenUsage/updated":
            row = self.new_row(at, "模型用量")
            row["usage"] = self.clean(payload["token_usage"]["last"])
            row["reasoning_tokens"] = row["usage"].get("reasoning_output_tokens")
            return
        if method != "item/completed":
            return
        item = payload.get("item") or {}
        kind = item.get("type")
        if kind == "agentMessage":
            self.new_row(at, "模型回复")["reply"].append(self.clean(item.get("text")))
        elif kind in {"commandExecution", "imageView"}:
            name = "exec_command" if kind == "commandExecution" else "view_image"
            row = self.new_row(at, name)
            call = {"name": name, "images": [], "args": {}, "tool_wait": None}
            row["calls"].append(call)
            if kind == "commandExecution":
                call["args"] = {"cmd": self.clean(item.get("command", ""))}
                self.add_tool_result(
                    row,
                    call,
                    {
                        "exit_status": item.get("exit_code"),
                        "output": "[日志回读内容省略]"
                        if "events.jsonl" in item.get("command", "")
                        else item.get("aggregated_output"),
                    },
                )
            else:
                path = item.get("path") or ""
                call["args"] = {"path": self.clean(path)}
                if key := self.image(Path(item.get("cwd") or self.root) / path):
                    call["images"] = [key]
            if item.get("duration_ms") is not None:
                call["tool_wait"] = item["duration_ms"] / 1000

    def collect(self):
        with (self.root / "events.jsonl").open() as events:
            for line in events:
                event = json.loads(line)
                kind, payload = event["kind"], event["payload"]
                at = datetime.fromisoformat(event["time"])
                if kind == "model_request":
                    self.model_request(payload, at)
                elif kind == "model_response":
                    self.model_response(payload, at)
                elif kind == "tool_request":
                    self.native_request(payload, at)
                elif kind == "tool_response":
                    self.native_response(payload)
                elif kind == "dashboard_event":
                    self.api_analysis_return(payload)
                elif kind == "sdk_request":
                    self.backend = "sdk"
                    self.start = self.start or at
                    if not self.prompts:
                        self.prompts = {key: payload[key] for key in ("system", "user")}
                elif kind == "sdk_event":
                    self.sdk_event(payload, at)
                elif kind == "context_compaction_complete":
                    self.summaries.append(
                        {"before_turn": len(self.rows) + 1, **payload}
                    )
                elif kind == "context_compaction_resumed" and self.summaries:
                    self.summaries[-1]["resumed_input_tokens"] = payload["input_tokens"]
        if not self.rows:
            raise ValueError("The journal contains no replayable interactions")

    def output(self):
        config = _json(self.root / "dashboard_config.json")
        outcome = _json(self.root / "outcome.json")
        manifest = _json(self.root / "manifest.json")
        task = config.get("task") or {}
        frames = defaultdict(dict)
        for family in sorted(self.root.glob("*.png")):
            if not family.is_dir():
                continue
            name = family.stem
            files = [p for p in sorted(family.glob("*.png")) if p.stem.isdigit()]
            if name not in _CAMERAS and (
                len(files) <= 1 or name.endswith(("_high", "_policy"))
            ):
                continue
            for p in files:
                if key := self.image(p):
                    frames[int(p.stem)][_CAMERAS.get(name, name)] = key
        videos = {}
        candidates = sorted((self.root / "videos").glob("*.mp4"))
        episode = self.root / "episode.mp4"
        if episode.is_file():
            candidates.insert(0, episode)
        for p in candidates:
            if p.resolve().is_relative_to(self.root):
                camera = next((k for k in _CAMERAS if p.stem.endswith(k)), p.stem)
                mp4 = base64.b64encode(p.read_bytes()).decode()
                videos[_CAMERAS.get(camera, camera)] = "data:video/mp4;base64," + mp4
        return {
            "id": manifest.get("run_id"),
            "robot": config.get("robot", "RPent"),
            "model": config.get("model"),
            "task": {
                key: task[key]
                for key in ("suite", "task", "layout", "seed")
                if key in task
            },
            "instruction": self.clean(self.instruction),
            "backend": self.backend,
            "outcome": self.clean(outcome),
            "prompts": self.clean(self.prompts),
            "frames": frames,
            "videos": videos,
            "turns": self.rows,
            "summaries": self.summaries,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "run", type=Path, help="Completed task directory with events.jsonl"
    )
    parser.add_argument("output", type=Path, help="Standalone HTML output")
    args = parser.parse_args()
    if args.output.suffix != ".html":
        parser.error("The output filename must end in .html")
    replay = Replay(args.run)
    replay.collect()
    data = {"run": replay.output(), "media": replay.media}
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c"
    )
    template = Path(__file__).with_name("page.html").read_text()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=args.output.parent, delete=False
    ) as output:
        output.write(template.replace("__PAYLOAD__", payload, 1))
    Path(output.name).replace(args.output)
    print(f"{args.output.resolve()} ({len(replay.rows)} entries)")


if __name__ == "__main__":
    main()
