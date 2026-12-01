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

"""Offline contract tests for the external Krita studio CLI skill script."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image

SCRIPT_PATH = (
    Path(__file__).resolve().parents[4]
    / "deploy"
    / "flexiv"
    / "skills"
    / "krita-board"
    / "scripts"
    / "krita_board.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("krita_board", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_png(width: int = 40, height: int = 30) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=(240, 240, 240))
    for x in range(10, 25):
        for y in range(5, 17):
            img.putpixel((x, y), (20, 40, 200))
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def fake_studio():
    png_bytes = _make_png(40, 30)
    recorded: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            recorded.append(
                {
                    "method": "GET",
                    "path": parsed.path,
                    "query": query,
                    "studio_header": self.headers.get("X-Studio-Request"),
                }
            )
            if self.headers.get("X-Studio-Request") != "1":
                self._send(403, {"error": "missing X-Studio-Request"})
                return
            if query.get("session_id") == ["stale-session"]:
                self._send(409, {"error": "session mismatch"})
                return
            if parsed.path == "/api/status":
                self._send(
                    200,
                    {
                        "canvas": {"state": "live", "width": 40, "height": 30},
                        "run": {
                            "id": "ext-01",
                            "mode": "external",
                            "media": {"brushes": ["fineliner", "marker"]},
                        },
                        "pen": {
                            "phase": "probe_ready",
                            "layout_ready": True,
                            "contact": True,
                            "contact_id": 2,
                            "roi": [10, 5, 15, 12],
                            "last_lift": [18, 12],
                        },
                        "timeline": {"steps": [{"step": 1}]},
                    },
                )
                return
            if parsed.path == "/api/ext/canvas":
                self._send(
                    200,
                    {
                        "mime": "image/png",
                        "image_b64": base64.b64encode(png_bytes).decode("ascii"),
                        "size_px": [40, 30],
                        "last_lift": [18, 12],
                        "contact_id": 2,
                    },
                )
                return
            if parsed.path == "/api/result/ext-01":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.end_headers()
                self.wfile.write(png_bytes)
                return
            self._send(404, {"error": "not found"})

        def do_POST(self):
            parsed = urlsplit(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            recorded.append(
                {
                    "method": "POST",
                    "path": parsed.path,
                    "body": body,
                    "studio_header": self.headers.get("X-Studio-Request"),
                    "content_type": self.headers.get("Content-Type"),
                }
            )
            if (
                self.headers.get("X-Studio-Request") != "1"
                or self.headers.get("Content-Type") != "application/json"
            ):
                self._send(403, {"error": "bad headers"})
                return
            if parsed.path == "/api/ext/setup_selection":
                self._send(
                    200,
                    {
                        "roi": [10, 5, 15, 12],
                        "corners": [[10, 5], [25, 5], [25, 17], [10, 17]],
                    },
                )
                return
            if parsed.path == "/api/ext/brush":
                self._send(
                    200,
                    {
                        "brush": body["brush"],
                        "preset": "1 rectMarker",
                        "size": body["size"],
                    },
                )
                return
            if parsed.path == "/api/ext/verify_point":
                self._send(
                    200,
                    {
                        "ok": False,
                        "actual": [body["target_x"] + 4, body["target_y"] - 2],
                        "contact_id": body.get("contact_id", 2),
                        "dx": 4,
                        "dy": -2,
                        "undo": "pending_lift",
                    },
                )
                return
            if parsed.path == "/api/ext/export":
                self._send(
                    200,
                    {
                        "roi": [10, 5, 15, 12],
                        "path": "/remote/out.png",
                        "url": "/api/result/ext-01",
                    },
                )
                return
            self._send(404, {"error": "not found"})

        def _send(self, code: int, data: dict) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}", recorded
    finally:
        server.shutdown()
        server.server_close()


def test_krita_board_cli_commands_and_roi_crop(
    tmp_path: Path, fake_studio, monkeypatch
):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    base_url, recorded = fake_studio
    mod = _load_module()

    status = mod.run_cli(["--base-url", base_url, "status", "--session-id", "ext-01"])
    assert status["run"]["id"] == "ext-01"
    assert "timeline" not in status

    sel = mod.run_cli(
        ["--base-url", base_url, "setup-selection", "--session-id", "ext-01"]
    )
    assert sel["roi"] == [10, 5, 15, 12]

    brush = mod.run_cli(
        [
            "--base-url",
            base_url,
            "brush",
            "--session-id",
            "ext-01",
            "--brush",
            "marker",
            "--size",
            "12",
        ]
    )
    assert brush["size"] == 12.0

    verify = mod.run_cli(
        [
            "--base-url",
            base_url,
            "verify-point",
            "--session-id",
            "ext-01",
            "--target-x",
            "20",
            "--target-y",
            "10",
            "--tolerance",
            "3",
            "--contact-id",
            "2",
        ]
    )
    assert verify["ok"] is False
    assert (verify["dx"], verify["dy"]) == (4, -2)
    assert verify["undo"] == "pending_lift"

    canvas_out = tmp_path / "canvas.png"
    roi_out = tmp_path / "roi.png"
    canvas = mod.run_cli(
        [
            "--base-url",
            base_url,
            "canvas",
            "--session-id",
            "ext-01",
            "--out",
            str(canvas_out),
            "--crop-roi",
            str(roi_out),
        ]
    )
    assert canvas["roi"] == [10, 5, 15, 12]
    with Image.open(canvas_out) as full_img, Image.open(roi_out) as crop_img:
        assert full_img.size == (40, 30)
        assert crop_img.size == (15, 12)

    final_out = tmp_path / "final.png"
    exported = mod.run_cli(
        [
            "--base-url",
            base_url,
            "export",
            "--session-id",
            "ext-01",
            "--download-to",
            str(final_out),
        ]
    )
    assert Path(exported["downloaded_to"]).is_file()
    assert all(entry["studio_header"] == "1" for entry in recorded)

    with pytest.raises(SystemExit) as excinfo:
        mod.run_cli(["--base-url", base_url, "status", "--session-id", "stale-session"])
    err_payload = json.loads(str(excinfo.value))
    assert err_payload["http_error"] == 409
