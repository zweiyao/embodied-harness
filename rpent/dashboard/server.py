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

"""Dashboard HTTP server for the live monitor.

The FastAPI app runs on an OS-picked free port inside a daemon thread, so it can
sit alongside the agent run loop and keep serving after the run finishes, until
the process is stopped.

Routes mirror the fixed frontend contract in ``rpent/dashboard/index.html``.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Body, FastAPI
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from rpent.dashboard.interaction import (
    DashboardMessageConflictError,
    InteractionUnavailableError,
    UnknownDashboardMessageError,
)
from rpent.dashboard.state import (
    DashboardState,
    PrimitiveArgumentError,
    PrimitiveConfigError,
)
from rpent.utils.daemon import pick_free_port
from rpent.utils.logging import get_logger

logger = get_logger("dashboard_server")


class DashboardServer:
    """Threaded FastAPI server exposing one Dashboard Session."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        language: str = "en",
        state: DashboardState,
        planner: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        robot_name: str | None = None,
        run_options: dict[str, Any] | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self._state = state
        self._planner_config = {
            "planner": planner,
            "model": model,
            **(run_options or {}),
        }
        setup_path = os.environ.get("RPENT_DASHBOARD_SETUP")
        self._setup = json.loads(Path(setup_path).read_text()) if setup_path else None
        self._workbench = getattr(state, "workbench", None)
        if self._workbench is not None:
            self._setup = self._workbench.config["setup"]
            first = next(iter(self._workbench.profiles))
            fixed = self._workbench.profiles[first].get("fixed_tools")
            self._planner_config.update(
                model_profile=first,
                tools=[t["id"] for t in self._workbench.selection(fixed)],
            )
            if self._workbench.pilot is not None:
                defaults = {
                    **self._workbench.pilot_defaults,
                    "pilot_cell": self._workbench.pilot_cell,
                }
                self._planner_config.update(defaults)
                if self._workbench.pilot_defaults:
                    self._state.set_next_config(self._workbench.pilot_defaults)
        self._robot_name = robot_name
        self._operator_extension = None
        if robot_name:
            from rpent.robots.base import get_robot_spec

            try:
                self._operator_extension = get_robot_spec(robot_name).operator_extension
            except ValueError:
                self._operator_extension = None
        # Server-side context the page cannot supply. The check keeps its own
        # short timeouts; the run's is never reused.
        self._llm_check_base_url = base_url
        self._llm_check_lock = threading.Lock()
        dashboard_dir = Path(__file__).parent
        self._language = "zh-cn" if language == "zh-cn" else "en"
        self._index_html = (dashboard_dir / "index.html").read_text(encoding="utf-8")
        self._static_dir = dashboard_dir / "static"
        self._app = self._build_app()
        self._server: uvicorn.Server | None = None

    def start(self) -> str:
        """Launch uvicorn in a daemon thread; return the base URL once serving."""
        port = self.port or pick_free_port(self.host)
        config = uvicorn.Config(
            self._app, host=self.host, port=port, log_level="warning"
        )
        self._server = uvicorn.Server(config)
        threading.Thread(target=self._server.run, daemon=True).start()

        t0 = time.time()
        while not self._server.started and time.time() - t0 < 10:
            time.sleep(0.05)
        if not self._server.started:
            raise RuntimeError(f"dashboard server did not start on {self.host}:{port}")
        self.port = port
        return f"http://{self.host}:{port}"

    def _catalog(self) -> list[dict[str, Any]]:
        """Reuse the tool-library schema for selectable and read-only catalogs."""
        if self._workbench is not None:
            return self._workbench.catalog()
        ext = self._operator_extension
        if ext is not None and ext.readonly_catalog is not None:
            return ext.readonly_catalog(
                planner_config=self._planner_config,
                declarations=self._state.tool_declarations(),
            )
        return []

    # -- routes ------------------------------------------------------------

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="RPent dashboard")
        operator_lock = threading.Lock()
        ext = self._operator_extension
        interlock_motion = bool(ext is not None and ext.interlock_motion)
        interrupt_stop = (
            ext.install_routes(
                app,
                session_state=lambda: self._state.session_state,
                operator_lock=operator_lock,
            )
            if ext is not None and ext.install_routes is not None
            else None
        )
        app.mount(
            "/static",
            StaticFiles(directory=self._static_dir),
            name="dashboard-static",
        )

        @app.get("/")
        def index() -> HTMLResponse:
            if self._setup is not None:
                return HTMLResponse(
                    (Path(__file__).parent / "setup.html").read_text(encoding="utf-8")
                )
            return console()

        @app.get("/api/setup")
        def api_setup() -> JSONResponse:
            return JSONResponse(
                {
                    **(self._setup or {}),
                    "robot": self._robot_name,
                    "task_spec": self._state.dashboard_spec["task"],
                    "workbench": self._workbench is not None,
                    "tool_catalog": self._workbench is not None
                    or bool(ext is not None and ext.readonly_catalog is not None),
                    "model_profiles": self._workbench.public_profiles()
                    if self._workbench
                    else [],
                    "pilot": self._workbench.pilot_setup(
                        self._planner_config.get("pilot_cell")
                    )
                    if self._workbench
                    else None,
                }
            )

        @app.get("/tools")
        @app.get("/runs")
        def workbench_page() -> HTMLResponse:
            return HTMLResponse((Path(__file__).parent / "workbench.html").read_text())

        @app.get("/api/models/status")
        def model_status() -> JSONResponse:
            return JSONResponse(self._workbench.checks if self._workbench else {})

        @app.get("/api/tools/{tool_id}")
        def tool_details(tool_id: str) -> JSONResponse:
            for item in self._catalog():
                if item["id"] == tool_id:
                    return JSONResponse(item)
            return JSONResponse({"error": "Unknown tool/version"}, status_code=404)

        @app.get("/api/tools")
        def tool_catalog() -> JSONResponse:
            return JSONResponse(
                {
                    "tools": self._catalog(),
                    "selectable": self._workbench is not None,
                    "scope": "已配置环境的 RPent 工具；仅适配当前环境的工具可选。",
                    "robot": self._robot_name,
                }
            )

        @app.get("/api/runs")
        def runs() -> JSONResponse:
            return JSONResponse(
                {"runs": self._workbench.runs() if self._workbench else []}
            )

        @app.get("/api/runs/{run_id}")
        def run_details(run_id: str) -> JSONResponse:
            try:
                if self._workbench is None:
                    raise ValueError("Workbench unavailable")
                return JSONResponse(self._workbench.run(run_id))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)

        @app.delete("/api/runs/{run_id}")
        def delete_run(
            run_id: str, payload: dict[str, Any] = Body(default={})
        ) -> JSONResponse:
            if payload.get("confirm_run_id") != run_id:
                return JSONResponse(
                    {"error": "请明确确认要永久删除的记录"}, status_code=400
                )
            try:
                self._state.delete_run(run_id)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)
            except RuntimeError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            except PermissionError as exc:
                return JSONResponse({"error": str(exc)}, status_code=403)
            except OSError as exc:
                return JSONResponse({"error": f"删除失败：{exc}"}, status_code=500)
            return JSONResponse({"deleted": run_id})

        @app.get("/api/runs/{run_id}/artifact/{name:path}")
        def run_artifact(run_id: str, name: str):
            try:
                if self._workbench is None:
                    raise ValueError("Workbench unavailable")
                path = self._workbench.artifact(run_id, name)
                if name == "replay.html" or path.name == "replay.html":
                    return FileResponse(
                        path,
                        media_type="text/html; charset=utf-8",
                        headers={
                            "Cache-Control": "no-store",
                            "Content-Security-Policy": (
                                "sandbox allow-scripts; default-src 'none'; "
                                "img-src data:; media-src data:; "
                                "style-src 'unsafe-inline'; script-src 'unsafe-inline'"
                            ),
                        },
                    )
                return FileResponse(path, headers={"Cache-Control": "no-store"})
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)

        @app.get("/console")
        def console() -> HTMLResponse:
            html = self._index_html.replace(
                "__DASHBOARD_LANGUAGE__",
                self._language,
            )
            if ext is not None and ext.console_scripts:
                tags = "".join(
                    f'<script type="module" src="{src}"></script>'
                    for src in ext.console_scripts
                )
                html = html.replace("</body>", f"{tags}</body>")
            return HTMLResponse(html)

        @app.get("/healthz")
        def healthz() -> JSONResponse:
            return JSONResponse({"ok": True})

        @app.get("/api/commands")
        def api_commands() -> JSONResponse:
            return JSONResponse(self._state.dashboard_spec)

        @app.get("/api/session/config")
        def api_session_config() -> JSONResponse:
            return JSONResponse(self._planner_config)

        @app.post("/api/session/config")
        def api_update_session_config(
            payload: dict[str, Any] = Body(default={}),
        ) -> JSONResponse:
            if self._planner_config.get("planner") == "flash":
                return JSONResponse(
                    {"error": "Flash replay has no language model"}, status_code=422
                )
            if self._workbench is not None:
                profile_id = payload.get(
                    "model_profile", self._planner_config.get("model_profile")
                )
                fixed = self._workbench.profiles.get(profile_id, {}).get("fixed_tools")
                if fixed:
                    payload = {**payload, "tools": fixed}
            try:
                self._state.set_next_config(payload)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=422)
            if "model" in payload:
                payload = {**payload, "model": payload["model"].strip()}
            self._planner_config = {**self._planner_config, **payload}
            if self._workbench is not None:
                selected = self._workbench.profiles[
                    self._planner_config["model_profile"]
                ]
                self._planner_config.update(
                    {
                        k: selected.get(k)
                        for k in ("model", "planner", "reasoning_effort")
                    }
                )
            return JSONResponse(self._planner_config)

        @app.post("/api/llm/check")
        def api_llm_check(payload: dict[str, Any] = Body(default={})) -> JSONResponse:
            if self._workbench is not None:
                if (
                    self._state.session_state != "ready"
                    or not self._llm_check_lock.acquire(blocking=False)
                ):
                    return JSONResponse(
                        {"error": "请在没有实验运行时检查连接"}, status_code=409
                    )
                try:
                    return JSONResponse(
                        self._workbench.check(
                            payload.get(
                                "model_profile", self._planner_config["model_profile"]
                            )
                        )
                    )
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, status_code=422)
                finally:
                    self._llm_check_lock.release()
            # Single-flight: the button is a diagnostic, not a load generator.
            if not self._llm_check_lock.acquire(blocking=False):
                return JSONResponse(
                    {"error": "a check is already running"}, status_code=409
                )
            try:
                # Imported here so the module's import cost stays unchanged.
                from rpent.planner.check import LlmCheckRequest, check_llm

                configured = self._planner_config
                result = check_llm(
                    LlmCheckRequest(
                        planner=str(
                            payload.get("planner") or configured.get("planner") or "api"
                        ),
                        model=(payload.get("model") or configured.get("model") or None),
                        base_url=self._llm_check_base_url or None,
                        provider_profile=(
                            payload.get("provider_profile")
                            or configured.get("provider_profile")
                            or None
                        ),
                    )
                )
            finally:
                self._llm_check_lock.release()
            # A failed check is still a successful request; the body carries ok.
            return JSONResponse(result.as_dict())

        @app.post("/api/session/messages")
        def api_submit_message(
            payload: dict[str, Any] = Body(default={}),
        ) -> JSONResponse:
            if interlock_motion and not operator_lock.acquire(blocking=False):
                return JSONResponse(
                    {"error": "操作员动作正在执行，请等待完成后再开始实验"},
                    status_code=409,
                )
            try:
                self._state.submit_input(
                    payload.get("text"),
                    operator_context=payload.get("operator_context"),
                )
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=422)
            except InteractionUnavailableError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            finally:
                if interlock_motion:
                    operator_lock.release()
            return JSONResponse({"ok": True}, status_code=202)

        @app.delete(
            "/api/session/messages/{message_id}",
        )
        def api_withdraw_message(
            message_id: str,
        ) -> JSONResponse:
            try:
                self._state.withdraw_message(message_id)
            except UnknownDashboardMessageError as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)
            except (DashboardMessageConflictError, InteractionUnavailableError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            return JSONResponse({"ok": True})

        @app.post("/api/session/abort")
        def abort_experiment() -> JSONResponse:
            try:
                self._state.abort_workbench_task()
                return JSONResponse({"ok": True})
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)

        @app.post("/api/session/interrupt")
        def api_interrupt() -> JSONResponse:
            if interrupt_stop is not None:
                try:
                    interrupt_stop()
                except Exception as exc:
                    return JSONResponse(
                        {"error": f"Physical stop unconfirmed: {exc}"}, status_code=502
                    )
            try:
                result = self._state.request_interrupt()
            except InteractionUnavailableError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            if result == "noop":
                return JSONResponse(
                    {
                        "status": "noop",
                        "interrupt_requested": False,
                    }
                )
            return JSONResponse(
                {
                    "status": "requested",
                    "interrupt_requested": True,
                    "deduplicated": result == "duplicate",
                },
                status_code=202,
            )

        @app.get("/api/session/state")
        def api_session_state(timeline_since: int = 0) -> JSONResponse:
            return JSONResponse(
                self._state.session_detail(timeline_since=timeline_since)
            )

        @app.get("/api/session/primitives")
        def api_primitives() -> JSONResponse:
            try:
                primitives = self._state.primitive_specs()
            except InteractionUnavailableError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            return JSONResponse({"primitives": primitives})

        @app.post("/api/session/primitive")
        def api_execute_primitive(
            payload: Any = Body(default=None),
        ) -> JSONResponse:
            if not isinstance(payload, dict):
                return JSONResponse(
                    {"error": "request body must be a JSON object"},
                    status_code=422,
                )
            name = payload.get("name")
            arguments = payload.get("arguments")
            if not isinstance(name, str) or not name.strip():
                return JSONResponse(
                    {"error": "name must be a non-empty string"},
                    status_code=422,
                )
            if not isinstance(arguments, dict):
                return JSONResponse(
                    {"error": "arguments must be a JSON object"},
                    status_code=422,
                )
            if interlock_motion and not operator_lock.acquire(blocking=False):
                return JSONResponse(
                    {"error": "操作员动作正在执行，请等待完成后再执行动作"},
                    status_code=409,
                )
            try:
                tool_result = self._state.execute_primitive(name, arguments)
            except InteractionUnavailableError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            except PrimitiveArgumentError as exc:
                return JSONResponse({"error": str(exc)}, status_code=422)
            except PrimitiveConfigError as exc:
                logger.error("Dashboard primitive configuration error: %s", exc)
                return JSONResponse({"error": str(exc)}, status_code=500)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=403)
            finally:
                if interlock_motion:
                    operator_lock.release()
            result = tool_result.to_dict()
            if isinstance(result, dict) and result.get("error") is not None:
                error = " ".join(str(result["error"]).split())[:500]
                return JSONResponse(
                    {"error": error or "primitive execution failed"},
                    status_code=422,
                )
            return JSONResponse({"ok": True})

        @app.get("/api/session/transcript")
        def api_transcript(since: int = 0) -> JSONResponse:
            return JSONResponse({"events": self._state.events_since(since)})

        @app.get("/api/session/frame")
        def api_frame(kind: str) -> Response:
            frame = self._state.frame(kind)
            if frame is None:
                return Response(status_code=404)
            return Response(frame, media_type="image/png")

        @app.get("/api/session/video")
        def api_video() -> Response:
            if not self._state.has_video():
                return Response(status_code=404)
            return FileResponse(
                self._state.video_path,
                media_type="video/mp4",
                headers={"Cache-Control": "no-store, max-age=0"},
            )

        @app.get("/api/session/action-video")
        def api_action_video(step: int) -> Response:
            path = self._state.action_video_path(step)
            if path is None:
                return Response(status_code=404)
            return FileResponse(
                path,
                media_type="video/mp4",
                headers={"Cache-Control": "no-store, max-age=0"},
            )

        @app.get("/api/session/stream")
        def api_stream() -> StreamingResponse:
            async def gen():
                version = -1
                while True:
                    version, snapshot = await asyncio.to_thread(
                        self._state.wait_for_snapshot,
                        version,
                        timeout=15.0,
                    )
                    if snapshot is None:
                        yield ": keepalive\n\n"
                    else:
                        yield f"data: {json.dumps(snapshot)}\n\n"

            return StreamingResponse(gen(), media_type="text/event-stream")

        return app
