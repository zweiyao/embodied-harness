# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
import hashlib
import json
import os
import shutil
from pathlib import Path

root = Path(__file__).resolve().parent
base = root.parents[1]
old = root.parent / "astra-five-capabilities-20261203"
plan = json.loads((root / "protocol.json").read_text())
assets = (
    Path(os.environ["ROBODOJO_ASSETS_ROOT"]) / "Assets/Eval_Layout/RoboDojo/arx_x5/0"
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


client = root.parent / "codex-image-window-20261119/candidate/bin/codex"
assert (
    sha(client)
    == json.loads((old / "protocol.json").read_text())["codex_binary_sha256"]
)
cfg = json.loads((old / "workbench.json").read_text())
cfg.update(runs_root=str(base / "research-runs" / root.name), history_roots=[])
(root / "workbench.json").write_text(json.dumps(cfg, indent=2))
launch = old / "candidate-start.sh"
assert sha(launch) == "23325d6a33e66ed3e4500b41e08046464222f1d7938d7290b21d55da88f53092"
freeze = {
    p.name: sha(p)
    for p in (assets / f"align_blocks_{i}.json" for i in plan["align_blocks"])
}
for port, group in enumerate(plan["memory"], 60561):
    dest = root / group
    if not dest.exists():
        if group == "empty":
            dest.mkdir()
            shutil.copyfile(
                base / "native-robodojo/empty-memory/MEMORY.md", dest / "MEMORY.md"
            )
        else:
            shutil.copytree(old / "candidate-memory", dest)
    freeze[group] = {
        str(f.relative_to(dest)): sha(f) for f in dest.rglob("*") if f.is_file()
    }
    expected = (
        {"MEMORY.md": sha(base / "native-robodojo/empty-memory/MEMORY.md")}
        if group == "empty"
        else json.loads((old / "candidate-memory-hashes.json").read_text())
    )
    assert freeze[group] == expected
    for f in dest.rglob("*"):
        f.chmod(0o555 if f.is_dir() else 0o444)
    dest.chmod(0o555)
    script = (
        launch.read_text()
        .replace("$study/source", str(old / "source"))
        .replace("$study/candidate-memory", str(dest))
        .replace("60541", str(port))
        .replace("43751", "48811")
        .replace("35491", "42265")
        .replace(old.name + "/session-candidate", root.name + "/session-" + group)
    )
    (root / f"{group}.sh").write_text(script)
(root / "freeze.json").write_text(json.dumps(freeze, indent=2))
print("Frozen", list(freeze))
