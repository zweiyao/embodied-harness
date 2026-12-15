# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Offline observations only. Each question starts a fresh, tool-free thread."""

import base64
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import openai_codex as sdk
from openai_codex.generated.v2_all import ReasoningEffort

root = Path(__file__).resolve().parent
archive = root.parent / "astra-five-capabilities-20261203"
sys.path.insert(0, str(archive / "source"))
from rpent.planner.codex.isolation import _isolated_codex_environment  # noqa: E402
from rpent.planner.codex.recorder import _message_to_json  # noqa: E402

writer, question = (root / "probe.txt").read_text().splitlines()
binary = root.parent / "codex-image-window-20261119/candidate/bin/codex"
assert (
    hashlib.sha256(binary.read_bytes()).hexdigest()
    == json.loads((archive / "protocol.json").read_text())["codex_binary_sha256"]
)


def prefix(layout, stop):
    case = json.loads(
        (archive / f"candidate/cover_blocks/{layout}/result.json").read_text()
    )
    run = Path(case["path"])
    history, images = [], []
    with (run / "events.jsonl").open() as events:
        for line in events:
            event = json.loads(line)
            kind, p = event["kind"], event["payload"]
            if kind == "sdk_event" and p["method"] == "item/completed":
                item = p["payload"]["item"]
                if item["type"] == "agentMessage":
                    history.append(item["text"])
                if item["type"] == "commandExecution":
                    history.append([item["command"], item.get("aggregated_output")])
            if kind == "tool_request":
                history.append([p["name"], p["arguments"]])
            if kind == "tool_response":
                result = p["result"]
                history.append([p["name"], result])
                if not isinstance(result, dict):
                    continue
                if result.get("task_language"):
                    instruction = result["task_language"]
                for name, image in zip(
                    result.get("artifacts", []), p.get("images") or []
                ):
                    images.append((f"{result['step']} {name}", run / image["artifact"]))
                if result.get("step") == stop and p["name"] == "move_eef":
                    assert len(p["images"]) == 3
                    assert all(label.startswith(f"{stop} ") for label, _ in images[-3:])
                    return (
                        instruction,
                        json.dumps(history, ensure_ascii=False, separators=(",", ":")),
                        images[-10:],
                    )
    raise ValueError("Missing cutoff")


def ask(path, prompt, context, images):
    parts = [sdk.TextInput(prompt + "\n" + context)]
    for label, image in images:
        parts += [
            sdk.TextInput(label),
            sdk.ImageInput(
                "data:image/png;base64," + base64.b64encode(image.read_bytes()).decode()
            ),
        ]
    key = hashlib.sha256((prompt + "\n" + context + str(images)).encode()).hexdigest()
    if path.exists():
        result = json.loads(path.read_text())
        assert result["key"] == key
        return result["reply"]
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        env, options = _isolated_codex_environment(dict(os.environ), home, ())
        opts = (
            "project_doc_max_bytes=0",
            "features.shell_tool=false",
            "features.unified_exec=false",
            'web_search="disabled"',
            "features.code_mode=false",
            "features.apply_patch_freeform=false",
        )
        cfg = sdk.CodexConfig(
            codex_bin=str(binary),
            cwd=tmp,
            env=env,
            config_overrides=options + opts,
            experimental_api=True,
        )
        with sdk.Codex(config=cfg) as cli:
            thread = cli.thread_start(
                model="gpt-6-astra",
                sandbox=sdk.Sandbox.read_only,
                approval_mode=sdk.ApprovalMode.deny_all,
                ephemeral=True,
            )
            replies = []
            for e in thread.turn(parts, effort=ReasoningEffort.high).stream():
                msg = _message_to_json(e)
                p = msg["payload"]
                if msg["method"] == "item/completed":
                    item = p["item"]
                    assert item["type"] in (
                        "agentMessage",
                        "userMessage",
                        "reasoning",
                    ), item["type"]
                    if item["type"] == "agentMessage":
                        replies.append(item["text"])
                if msg["method"] == "thread/tokenUsage/updated":
                    usage = p["token_usage"]["total"]
                if msg["method"] == "turn/completed":
                    assert p["turn"]["status"] == "completed", str(
                        p["turn"].get("error")
                    )[:280]
    assert replies and usage["input_tokens"] > 0
    result = {
        "key": key,
        "reply": "\n".join(replies),
        "usage": usage,
        "images": len(images),
        "seconds": round(time.monotonic() - start, 2),
    }
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(path.name, usage, result["seconds"], flush=True)
    return result["reply"]


for layout, stop in [(0, 33), (1, 38)]:
    task, raw, frames = prefix(layout, stop)
    assert len(frames) == 10
    print(layout, stop, len(raw), [label for label, _ in frames], flush=True)
    record = ask(root / f"{layout}-record.json", writer, task + "\n" + raw, frames)
    for arm in json.loads((root / "protocol.json").read_text())["handoff"]:
        history = {"raw10": raw, "board": record, "current_only": ""}[arm]
        ask(
            root / f"{layout}-{arm}.json",
            question,
            task + "\n" + history,
            frames if arm == "raw10" else frames[-3:],
        )
