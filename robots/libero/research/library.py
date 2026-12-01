# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Content-addressed perception tools; generated code only runs in Docker."""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from rpent.tools.generated_library import Library, digest, validate_tools

__all__ = ["Library", "Sandbox", "digest", "validate_tools"]


class Sandbox:
    """Run NumPy tools with only a read-only sensor bundle and no network/GPU."""

    def __init__(self, image: str):
        # Resolve the tag once: every call in this process uses the same image.
        self.image = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True
        ).strip()

    def run(self, tool: dict, params: dict, frames: list[dict]) -> dict:
        import numpy as np

        # JSON Schema treats NaN/Infinity as numbers; only parameters must be finite.
        json.dumps(params, allow_nan=False)
        Draft202012Validator(tool["parameters"]).validate(params)
        with tempfile.TemporaryDirectory(prefix="sensor-tool-") as directory:
            root = Path(directory)
            root.chmod(0o755)
            arrays = {}

            def encode(value: Any) -> Any:
                if isinstance(value, np.ndarray):
                    key = f"array_{len(arrays)}"
                    arrays[key] = value
                    return {"__array__": key}
                if isinstance(value, dict):
                    return {k: encode(v) for k, v in value.items()}
                if isinstance(value, list):
                    return [encode(v) for v in value]
                return value

            (root / "input.json").write_text(
                json.dumps({"frames": encode(frames), "params": params})
            )
            np.savez(root / "arrays.npz", **arrays)
            (root / "candidate.py").write_text(tool["source"])
            (root / "worker.py").write_bytes(
                Path(__file__).with_name("worker.py").read_bytes()
            )
            for path in root.iterdir():
                path.chmod(0o644)
            name = f"sensor-tool-{uuid.uuid4().hex}"
            command = [
                "docker",
                "run",
                "--rm",
                "--name",
                name,
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                "65534:65534",
                "--pids-limit",
                "32",
                "--memory",
                "512m",
                "--cpus",
                "1",
                "--ulimit",
                "fsize=65536:65536",
                "-e",
                "OPENBLAS_NUM_THREADS=1",
                "-e",
                "OMP_NUM_THREADS=1",
                "--mount",
                f"type=bind,src={root},dst=/input,readonly",
                "--entrypoint",
                "python",
                self.image,
                "-I",
                "-B",
                "/input/worker.py",
            ]
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            output, errors = bytearray(), bytearray()
            deadline = time.monotonic() + 15
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ, output)
                    selector.register(process.stderr, selectors.EVENT_READ, errors)
                    while selector.get_map():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("sensor tool exceeded 15 seconds")
                        for key, _ in selector.select(min(remaining, 1)):
                            chunk = os.read(key.fileobj.fileno(), 8192)
                            if not chunk:
                                selector.unregister(key.fileobj)
                            else:
                                key.data.extend(chunk)
                                if len(output) + len(errors) > 65536:
                                    raise ValueError(
                                        "sensor tool output exceeded 64 KiB"
                                    )
                if process.wait(timeout=1):
                    raise RuntimeError(
                        "sensor tool failed: " + errors.decode(errors="replace")[-1000:]
                    )
            finally:
                subprocess.run(
                    ["docker", "rm", "-f", name], capture_output=True, timeout=10
                )
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                process.stdout.close()
                process.stderr.close()
            if len(output) > 32768:
                raise ValueError("sensor result exceeds 32 KiB")
            result = json.loads(output)
            if not isinstance(result, dict):
                raise ValueError("sensor result must be an object")
            json.dumps(result, allow_nan=False)
            return result
