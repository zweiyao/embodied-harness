# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Run one paired cell at a time, using the frozen December 3 workbench."""

import fcntl
import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parent
old = root.parent / "astra-five-capabilities-20261203"
sys.path.insert(0, str(old))
from memory_reads import find_reads  # noqa: E402

lock = (root / "queue.lock").open("a")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def api(endpoint, data=None):
    url = f"http://127.0.0.1:{port}/api/{endpoint}"
    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode() if data else None,
        headers={"Content-Type": "application/json"},
    )
    return json.load(urllib.request.urlopen(req, timeout=110))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


plan = read(root / "protocol.json")
frozen = read(root / "freeze.json")
cfg = read(old / "candidate-runtime-config.json")
reference = read(old / "candidate-config-audit.json")["verified_runs"][0]
runs = Path(read(root / "workbench.json")["runs_root"])
ports = dict(zip(plan["memory"], (60561, 60562)))
rows = []
for index, layout in enumerate(plan["align_blocks"]):
    for group in plan["memory"][:: -1 if index % 2 else 1]:
        port = ports[group]
        dest = root / "results" / f"{group}-{layout}"
        dest.mkdir(parents=True, exist_ok=True)
        result = dest / "result.json"
        if result.exists():
            rows.append(read(result))
            continue
        if api("session/config") != cfg:
            selected = {
                k: cfg[k]
                for k in (
                    "model_profile",
                    "max_tokens",
                    "max_turns",
                    "planner_timeout_s",
                    "tools",
                )
            }
            actual = api("session/config", selected)
            assert actual == cfg, (actual, cfg)
        memory = root / group
        assert {
            str(f.relative_to(memory)): sha(f) for f in memory.rglob("*") if f.is_file()
        } == frozen[group]
        folder = runs / f"session-{group}" / "tasks"
        ticket = dest / "ticket.json"
        if not ticket.exists():
            assert not list(folder.glob(f"*_align_blocks_l{layout}"))
            assert (
                api("session/state?timeline_since=2147483647")["session_state"]
                == "ready"
            )
            if not api("models/status").get("gpt-6-astra", {}).get("ok"):
                check = api("llm/check", {"model_profile": "gpt-6-astra"})
                save(dest / "provider.json", check)
                assert check["ok"], check["status"]
            save(ticket, {"group": group, "layout": layout, "time": time.time()})
            api("session/messages", {"text": f"/rpent-task align_blocks {layout}"})
        while True:
            state = api("session/state?timeline_since=2147483647")
            paths = list(folder.glob(f"*_align_blocks_l{layout}"))
            assert len(paths) <= 1
            run = paths[0] if paths else None
            save(
                root / "progress.json",
                {
                    "group": group,
                    "layout": layout,
                    "completed": len(rows),
                    "run_id": state.get("run_id"),
                    "state": state["session_state"],
                    "steps": state.get("n_steps"),
                },
            )
            if (
                run
                and (run / "outcome.json").is_file()
                and state["session_state"] == "ready"
            ):
                break
            assert state["session_state"] != "fatal"
            assert run or time.time() - read(ticket)["time"] < 180
            time.sleep(8)
        out = read(run / "outcome.json")
        if (run / "events.jsonl").exists():
            subprocess.run(
                [
                    str(Path.home() / "work/harnessvla/.venv/bin/python"),
                    str(old / "source/deploy/experiment-replay/export.py"),
                    str(run),
                    str(run / "replay.html"),
                ],
                check=True,
            )
        assert type(out.get("environment_success")) is bool
        assert out["status"] in ("completed", "budget_exhausted")
        assert not out.get("error") or out["status"] == "budget_exhausted"
        man = read(run / "manifest.json")
        src = read(run / "prompt-sources.json")["memory"]
        assert (
            Path(src["root"]).resolve() == memory
            and src["index_sha256"] == frozen[group]["MEMORY.md"]
        )
        assert {t["name"]: t["version"] for t in man["tools"]} == reference[
            "tool_versions"
        ]
        files = {
            k: v
            for k, v in man["code"]["files"].items()
            if k.startswith(("rpent/", "robots/robodojo/"))
        }
        assert (
            hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
            == reference["source_sha256"]
        )
        assert man["task"]["layout"] == layout and man["task"]["task"] == "align_blocks"
        seeds = re.findall(
            r"Environment seed\s*:\s*(\d+)",
            (run / "robodojo_env_server.log").read_text(errors="replace"),
        )
        assert seeds and all(int(s) == layout for s in seeds)
        stats = out["stats"]
        assert 0 < stats["turns_used"] <= 200
        reads = find_reads(
            {
                "path": str(run),
                "task": "align_blocks",
                "layout": layout,
                "run_id": man["run_id"],
            }
        )
        row = dict(
            **reads,
            group=group,
            success=out["environment_success"],
            status=out["status"],
            turns=stats["turns_used"],
            elapsed_s=out["elapsed_s"],
            input=stats["total_input_tokens"],
            output=stats["total_output_tokens"],
            replay_sha256=sha(run / "replay.html"),
        )
        save(result, row)
        rows.append(row)
        save(root / "paired.json", rows)
        print(row, flush=True)
save(root / "progress.json", {"state": "completed", "completed": len(rows)})
