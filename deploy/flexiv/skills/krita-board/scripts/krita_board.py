#!/usr/bin/env python3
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

"""CLI helper for the external Krita tablet studio API (inherits host networking)."""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "http://10.162.159.30:8765"


def api_call(
    base_url: str,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Send one HTTP request to the Krita studio endpoint without proxy overrides."""
    url = base_url.rstrip("/") + path
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        if clean:
            url = f"{url}?{urlencode(clean)}"
    headers = {"X-Studio-Request": "1"}
    data = None
    if method.upper() == "POST":
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(detail)
        except Exception:
            parsed = {"raw": detail}
        raise SystemExit(
            json.dumps(
                {
                    "http_error": exc.code,
                    "method": method,
                    "path": path,
                    "detail": parsed,
                },
                ensure_ascii=False,
                indent=2,
            )
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise SystemExit(
            json.dumps(
                {"connection_error": str(exc), "method": method, "path": path},
                ensure_ascii=False,
                indent=2,
            )
        ) from exc


def download_bytes(base_url: str, url_or_path: str, timeout: float = 60.0) -> bytes:
    """Download an exported PNG from a studio URL or relative path."""
    url = (
        url_or_path
        if url_or_path.startswith(("http://", "https://"))
        else base_url.rstrip("/") + "/" + url_or_path.lstrip("/")
    )
    req = Request(url, headers={"X-Studio-Request": "1"}, method="GET")
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def compact_status(data: dict[str, Any], full: bool = False) -> dict[str, Any]:
    """Return active canvas, run, and pen state, omitting stale timelines unless requested."""
    if full:
        return data
    return {
        "canvas": data.get("canvas"),
        "run": data.get("run"),
        "pen": data.get("pen"),
    }


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=os.environ.get("KRITA_STUDIO_URL", DEFAULT_BASE_URL),
        help="Krita studio base URL",
    )
    parser.add_argument("--timeout", type=float, default=60.0)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status")
    p_status.add_argument("--session-id")
    p_status.add_argument("--full", action="store_true")

    sub.add_parser("references")
    sub.add_parser("media")

    p_start = sub.add_parser("start")
    p_start.add_argument("--reference", required=True)
    p_start.add_argument("--brushes", required=True, help="Comma-separated brush IDs")
    p_start.add_argument("--paper", default="smooth")
    p_start.add_argument("--wait-ready", action="store_true")

    p_sel = sub.add_parser("setup-selection")
    p_sel.add_argument("--session-id")

    p_brush = sub.add_parser("brush")
    p_brush.add_argument("--brush", required=True)
    p_brush.add_argument("--size", type=float, required=True)
    p_brush.add_argument("--session-id")

    p_ver = sub.add_parser("verify-point")
    p_ver.add_argument("--target-x", type=float, required=True)
    p_ver.add_argument("--target-y", type=float, required=True)
    p_ver.add_argument("--tolerance", type=float, default=3.0)
    p_ver.add_argument("--contact-id", type=int)
    p_ver.add_argument("--session-id")

    p_can = sub.add_parser("canvas")
    p_can.add_argument("--out", required=True, type=Path)
    p_can.add_argument("--crop-roi", type=Path)
    p_can.add_argument("--session-id")

    p_exp = sub.add_parser("export")
    p_exp.add_argument("--download-to", type=Path)
    p_exp.add_argument("--session-id")
    return parser


def run_cli(argv: list[str] | None = None) -> dict[str, Any]:
    """Execute the parsed subcommand and return the structured JSON payload."""
    args = build_parser().parse_args(argv)
    base = args.base_url

    if args.cmd == "status":
        res = api_call(
            base,
            "GET",
            "/api/status",
            params={"session_id": args.session_id},
            timeout=args.timeout,
        )
        return compact_status(res, full=args.full)

    if args.cmd in ("references", "media"):
        return api_call(base, "GET", f"/api/{args.cmd}", timeout=args.timeout)

    if args.cmd == "start":
        body = {
            "mode": "external",
            "reference": args.reference,
            "brushes": [b.strip() for b in args.brushes.split(",") if b.strip()],
            "paper": args.paper,
        }
        res = api_call(base, "POST", "/api/start", payload=body, timeout=args.timeout)
        if args.wait_ready:
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                st = api_call(base, "GET", "/api/status", timeout=10.0)
                if (st.get("run") or {}).get("mode") == "external" and (
                    st.get("pen") or {}
                ).get("layout_ready") is True:
                    return {"start": res, "status": compact_status(st)}
                time.sleep(0.5)
        return res

    if args.cmd == "setup-selection":
        body = {"session_id": args.session_id} if args.session_id else {}
        return api_call(
            base, "POST", "/api/ext/setup_selection", payload=body, timeout=args.timeout
        )

    if args.cmd == "brush":
        body: dict[str, Any] = {"brush": args.brush, "size": args.size}
        if args.session_id:
            body["session_id"] = args.session_id
        return api_call(
            base, "POST", "/api/ext/brush", payload=body, timeout=args.timeout
        )

    if args.cmd == "verify-point":
        body = {
            "target_x": args.target_x,
            "target_y": args.target_y,
            "tolerance": args.tolerance,
        }
        if args.contact_id is not None:
            body["contact_id"] = args.contact_id
        if args.session_id:
            body["session_id"] = args.session_id
        return api_call(
            base, "POST", "/api/ext/verify_point", payload=body, timeout=args.timeout
        )

    if args.cmd == "canvas":
        res = api_call(
            base,
            "GET",
            "/api/ext/canvas",
            params={"session_id": args.session_id},
            timeout=args.timeout,
        )
        png_bytes = base64.b64decode(res["image_b64"])
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(png_bytes)
        out_info: dict[str, Any] = {
            "saved_canvas": str(args.out.resolve()),
            "size_px": res.get("size_px"),
            "last_lift": res.get("last_lift"),
            "contact_id": res.get("contact_id"),
        }
        if args.crop_roi is not None:
            st = api_call(
                base,
                "GET",
                "/api/status",
                params={"session_id": args.session_id},
                timeout=10.0,
            )
            roi = (st.get("pen") or {}).get("roi")
            if isinstance(roi, list) and len(roi) == 4:
                from PIL import Image

                x, y, w, h = [int(round(v)) for v in roi]
                with Image.open(io.BytesIO(png_bytes)) as img:
                    cropped = img.crop((x, y, x + w, y + h))
                    args.crop_roi.parent.mkdir(parents=True, exist_ok=True)
                    cropped.save(args.crop_roi, format="PNG")
                out_info["roi"] = [x, y, w, h]
                out_info["saved_roi_crop"] = str(args.crop_roi.resolve())
            else:
                out_info["roi_crop_skipped"] = "pen.roi is not set yet"
        return out_info

    body = {"session_id": args.session_id} if args.session_id else {}
    res = api_call(base, "POST", "/api/ext/export", payload=body, timeout=args.timeout)
    if args.download_to is not None and res.get("url"):
        img_bytes = download_bytes(base, str(res["url"]), timeout=args.timeout)
        args.download_to.parent.mkdir(parents=True, exist_ok=True)
        args.download_to.write_bytes(img_bytes)
        res["downloaded_to"] = str(args.download_to.resolve())
    return res


def main() -> None:
    """CLI entry point."""
    result = run_cli()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
