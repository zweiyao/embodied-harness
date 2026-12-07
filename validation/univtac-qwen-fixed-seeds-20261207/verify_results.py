# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Reconcile the fixed-seed report with the published native verdicts and usage."""

import json
import re
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
GROUPS = [
    (1, "native"), (1, "evolved"),
    (0, "native"), (0, "height"),
    (2, "native"), (2, "heading"),
]


def report_group(row):
    if row["variant"] == "depthfeedback":
        assert (row["task"], row["seed"], row["run"]) == (
            1, 2, "qmax-dec07-t1s2-depthfeedback-a1"
        )
        return (1, "evolved")
    return (row["task"], row["variant"])


def main():
    records = json.loads((HERE / "runs.json").read_text(encoding="utf-8"))
    report = (HERE / "results.md").read_text(encoding="utf-8")
    lines = [line for line in report.splitlines() if line.startswith("| ")][1:]
    assert len(records) == len({row["run"] for row in records}) == 30
    for (task, variant), line in zip(GROUPS, lines, strict=True):
        rows = [
            row for row in records if report_group(row) == (task, variant)
        ]
        assert sorted(row["seed"] for row in rows) == list(range(5))
        wins = sorted(
            (row for row in rows if row["official_success"]), key=lambda r: r["seed"]
        )
        _, _, score, winners, seconds, tokens = (
            cell.strip() for cell in line.strip("|").split("|")
        )
        assert score == f"{len(wins)}/5"
        assert winners == ("、".join(str(r["seed"]) for r in wins) or "无")
        for row in rows:
            assert type(row["official_success"]) is bool
            assert (row["elapsed_s_on_success"] is not None) == row["official_success"]
            if not (task == 2 and variant == "native"):
                assert re.fullmatch("[0-9a-f]{64}", row["evaluator_sha256"])
        if wins:
            assert (
                abs(
                    float(seconds.replace(",", ""))
                    - mean(r["elapsed_s_on_success"] for r in wins)
                )
                <= 0.05
            )
            assert (
                abs(
                    float(tokens.replace(",", ""))
                    - mean(r["total_tokens"] for r in wins)
                )
                <= 0.05
            )
        else:
            assert seconds == tokens == "—"
    print("Verified six report rows, 30 outcomes and all success-only means.")


if __name__ == "__main__":
    main()
