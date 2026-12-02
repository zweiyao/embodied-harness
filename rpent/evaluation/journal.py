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

"""Durable run event journal, secret redaction, and source snapshot helpers."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SECRET_ENV_KEYS = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "ANTHROPIC_API_KEY",
    "RPENT_CODEX_PROVIDER_KEY",
)


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def clean(value: Any) -> Any:
    """Recursively redact API keys, bearer tokens, and secret fields."""
    if isinstance(value, dict):
        return {
            str(k): (
                "[redacted]"
                if re.search(
                    r"api.?key$|authorization|access_token|refresh_token|id_token|password",
                    str(k),
                    re.I,
                )
                else clean(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, str):
        for key in _SECRET_ENV_KEYS:
            secret = os.environ.get(key)
            if secret and len(secret) > 8:
                value = value.replace(secret, "[redacted]")
        return re.sub(
            r"\bsk-[A-Za-z0-9_.-]+|Bearer\s+[A-Za-z0-9_.-]+", "[redacted]", value
        )
    return value


redact_secrets = clean


def write_json(path: str | Path, value: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(clean(value), ensure_ascii=False, indent=2, default=str) + "\n"
    )
    temp.replace(path)


class RunJournal:
    """Flush events before returning; binary model inputs are content-addressed."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def encode(self, value: Any) -> Any:
        if isinstance(value, bytes):
            name = "inputs/" + hashlib.sha256(value).hexdigest() + ".bin"
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            if not path.exists():
                path.write_bytes(value)
            return {"artifact": name, "bytes": len(value)}
        if (
            isinstance(value, str)
            and value.startswith("data:image/")
            and ";base64," in value
        ):
            return {
                "media_type": value.split(";")[0][5:],
                **self.encode(base64.b64decode(value.split(",", 1)[1])),
            }
        if dataclasses.is_dataclass(value):
            return {
                f.name: self.encode(getattr(value, f.name))
                for f in dataclasses.fields(value)
            }
        if hasattr(value, "model_dump"):
            return self.encode(value.model_dump(mode="python"))
        if isinstance(value, dict):
            if value.get("type") == "image" and isinstance(value.get("data"), str):
                return {
                    "type": "image",
                    "mimeType": value.get("mimeType"),
                    **self.encode(base64.b64decode(value["data"])),
                }
            return {str(k): self.encode(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.encode(v) for v in value]
        return value

    def append(self, kind: str, payload: Any) -> None:
        with self.lock:
            record = clean(
                {"time": stamp(), "kind": kind, "payload": self.encode(payload)}
            )
            with (self.root / "events.jsonl").open("a") as f:
                f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                f.flush()
                os.fsync(f.fileno())


def source_snapshot(root: str | Path, output: str | Path) -> dict[str, Any]:
    """Record code, including untracked integration modules but not run data."""
    root, output = Path(root), Path(output)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
    ).stdout.strip()
    diff = subprocess.run(
        ["git", "diff", "HEAD", "--", "rpent", "robots", "tests"],
        cwd=root,
        capture_output=True,
        text=True,
    ).stdout
    (output / "code.diff").write_text(clean(diff))
    files = subprocess.run(
        [
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "rpent",
            "robots",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    hashes: dict[str, str] = {}
    for name in files:
        path = root / name
        if (
            path.name.startswith("._")
            or path.suffix not in {".py", ".html", ".js", ".css"}
            or not path.is_file()
        ):
            continue
        data = clean(path.read_text())
        target = output / "code" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(data)
        hashes[name] = hashlib.sha256(data.encode()).hexdigest()
    return {"revision": revision, "files": hashes}


def termination_reason(
    error: str | None, aborted: bool, finish: Any, solved: Any
) -> str:
    if aborted:
        return "aborted"
    message = (error or "").lower()
    if any(
        term in message
        for term in (
            "connection",
            "network",
            "connecterror",
            "dns",
            "stream disconnected",
        )
    ):
        return "network_failure"
    if "timed out" in message or "timeout" in message:
        return "timeout"
    if "unsupported reasoning" in message or "configuration" in message:
        return "configuration_error"
    if error:
        return "error"
    if finish or solved:
        return "completed"
    return "budget_exhausted"
