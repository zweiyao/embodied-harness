# Qwen fixed-seed UniVTAC experiments

Run one simulation episode from an RPent environment with the UniVTAC simulator, the configured Aliyun Codex provider, and the UniVTAC sensor sandbox. Use the same planner environment and simulation Python as in the [UniVTAC setup](../../../robots/univtac/README.md). The historical runs used the RPent implementation at `ca517ef` and the sensor image `embodied-sensor:pilot` (ID `sha256:4805980d8dfd259deacfb96d842b35edddb15fc876fed88a3e7be1d775071094`). The portable entry calls RPent’s Docker sensor sandbox directly; the recorded runs forwarded sensor requests to the same sandbox on a second machine. The lab simulator ran on one isolated GPU and resolved public material assets from its local cache after startup. On a new host, verify that UniVTAC can resolve its materials before running a paid episode.

| Task | Variants, in evaluation order |
| --- | --- |
| `insert_tube` | `native`, `evolved` |
| `insert_hole` | `native`, `evolved`, `boreskill`, `height` |
| `pull_out_key` | `generic`, `path`, `example`, `heading`, `repeatheading` |

From the repository root, inspect a configuration without starting a simulator or calling the model:

```sh
python examples/univtac/fixed_seeds/run.py insert_hole height \
    --seed 0 --output-dir runs/hole-height-0 --check-only
```

Run the episode with a fresh output directory:

```sh
python examples/univtac/fixed_seeds/run.py insert_hole height \
    --seed 0 --output-dir runs/hole-height-0 \
    --univtac-root "$UNIVTAC_ROOT" --univtac-python "$UNIVTAC_PYTHON"
```

Each process applies its variant before the normal RPent CLI constructs the toolkit. The entry fixes Qwen3.8-Max/high, 60 model responses, and a 3,600-second planner budget. Use seeds 0–4 once per variant. An actual run uses the configured API account. Read `official_success` in the run's `evaluator.json` for the native verdict. The historical key baseline is recorded separately in the [original cases](../../../validation/univtac-contact-control-20261204/cases.md).

The archived sensor definition combines `axis.json` and the verbatim `visible_bore.py.txt` source. Its program runs in the sensor sandbox.

The two insertion skills use the same native motion executor. `height` adds a branch for an elevated hand that remembers the measured bore in world coordinates, lowers the hand in steps, and measures the shaft again. The key variants use the archived generic memory selection from `f354fb4`; `path` subdivides Qwen's goals, `example` adds an optional grasp-relative demonstration, and `heading` changes its suggested final yaw. `repeatheading` runs the same code as `heading` in a new episode.

[Results by configuration](../../../validation/univtac-qwen-fixed-seeds-20261207/results.md) · [Per-run outcomes](../../../validation/univtac-qwen-fixed-seeds-20261207/runs.json)
