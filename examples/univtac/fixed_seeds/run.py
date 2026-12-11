# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Run one fixed-seed experiment using the configured RPent provider and simulator."""

import argparse
import json
import runpy
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

VARIANTS = {
    "insert_hole": ("native", "evolved", "boreskill", "height"),
    "insert_tube": ("native", "evolved"),
    "pull_out_key": ("generic", "path", "example", "heading", "repeatheading"),
}


def configure(variant):
    from robots.univtac import toolkit

    if variant == "height":
        from bore_height import HeightToolkit
        from bore_skill import install

        install(HeightToolkit)
    elif variant == "boreskill":
        import bore_skill

        bore_skill.install()
    elif variant in ("example", "heading", "repeatheading"):
        from key_example import install_example

        install_example(variant != "example")
    elif variant == "path":
        from key_smooth import install

        initialize = toolkit.UniVTACToolkit.__init__

        def with_substeps(self, **kwargs):
            initialize(self, **kwargs)
            install(self)

        toolkit.UniVTACToolkit.__init__ = with_substeps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=VARIANTS)
    parser.add_argument("variant")
    parser.add_argument("--seed", type=int, choices=range(5), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--univtac-root", type=Path)
    parser.add_argument("--univtac-python", type=Path)
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate and print selection without a reset or API call",
    )
    args = parser.parse_args()
    if args.variant not in VARIANTS[args.task]:
        parser.error(f"Supported variants for {args.task}: {VARIANTS[args.task]}")
    from selection import selection

    from robots.univtac import toolkit
    from robots.univtac.robot_spec import TASKS

    task = TASKS.index(args.task)
    configure(args.variant)
    tools = selection(task, args.variant)
    feedback = "compact-tactile" if task != 2 and args.variant != "native" else "native"
    toolkit.validate_selection(tools, move_feedback=feedback)
    if args.check_only:
        print(json.dumps([t["name"] for t in tools]))
        return
    if args.output_dir.exists() and any(args.output_dir.iterdir()):
        parser.error("Choose a new or empty output directory")
    with tempfile.TemporaryDirectory() as tmp:
        catalog = Path(tmp) / "selection.json"
        catalog.write_text(json.dumps(tools), encoding="utf-8")
        argv = [
            "rpent",
            "--robot",
            "univtac",
            "--task",
            str(task),
            "--seed",
            str(args.seed),
            "--planner",
            "codex",
            "--model",
            "qwen3.8-max",
            "--reasoning-effort",
            "high",
            "--max-turns",
            "60",
            "--planner-timeout-s",
            "3600",
            "--no-codex-analysis",
            "--no-codex-full-access",
            "--provider-profile",
            "aliyun.chat_completions",
            "--tool-selection-json",
            str(catalog),
            "--output-dir",
            str(args.output_dir),
        ]
        if args.variant != "native":
            memory = HERE / "key_memory" if task == 2 else ROOT / "memory/univtac"
            argv.extend(
                [
                    "--memory-profile",
                    "local",
                    "--memory-dir",
                    str(memory),
                    "--univtac-json-depth-regions",
                ]
            )
        if feedback != "native":
            argv.extend(["--univtac-move-feedback", feedback])
        for flag, value in (
            ("--univtac-root", args.univtac_root),
            ("--univtac-python", args.univtac_python),
        ):
            if value is not None:
                argv.extend([flag, str(value)])
        sys.argv = argv
        runpy.run_module("rpent.cli.main", run_name="__main__")


if __name__ == "__main__":
    main()
