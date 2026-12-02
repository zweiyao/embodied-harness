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

"""Codex SDK planner and controllable Dashboard turn session."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import queue
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import openai_codex
from openai_codex.generated.v2_all import ReasoningEffort

from rpent.cli.tui import next_user_line
from rpent.dashboard.events import DashboardEventSink, TranscriptEvent
from rpent.dashboard.interaction import DashboardInteractionPort, DashboardMessage
from rpent.dashboard.planner_control import DashboardPlannerControl
from rpent.planner.base import (
    REASONING_EFFORTS,
    Planner,
    PlannerResult,
    cancel_and_wait,
)
from rpent.planner.codex.config import _initial_dashboard_input, build_codex_config
from rpent.planner.codex.isolation import (
    _isolated_codex_environment,
    _mount_configured_skills,
)
from rpent.planner.codex.recorder import (
    _get,
    _interrupt,
    _is_tool_item,
    _message_to_json,
    _Recorder,
    _status,
    _write_jsonl,
)
from rpent.planner.codex.workspace import analysis_overrides, prepare_workspace
from rpent.planner.request_timeout import (
    ModelRequestTimeout,
    ModelWaitClock,
    TimedToolkit,
    request_timeout,
    timed_sdk_events,
)
from rpent.provider import (
    get_model_exchange_error,
    open_provider_gateway,
    validate_provider_profile,
)
from rpent.tools.toolkit import Toolkit
from rpent.utils.config import get_repo_root
from rpent.utils.logging import get_logger

logger = get_logger("codex")


class CodexPlanner(Planner):
    """Planner backed by the OpenAI Codex Python SDK."""

    def __init__(
        self,
        *,
        output_dir: str,
        dashboard_events: DashboardEventSink,
        repo_root: str | Path | None = None,
        timeout_s: int = 600,
        extra_dirs: list[str] | None = None,
        output_path: str | Path | None = None,
        model: str | None = None,
        base_url: str | None = None,
        provider_profile: str | None = None,
        api_key: str | None = None,
        reasoning_effort: str = "none",
        analysis_enabled: bool = False,
        full_access: bool = False,
    ):
        """Initialize the Codex SDK backend."""
        self._output_dir = str(output_dir)
        self._repo_root = str(repo_root) if repo_root else str(get_repo_root())
        self._timeout_s = None if timeout_s == 0 else timeout_s
        self._extra_dirs = extra_dirs or []
        self._output_path = Path(output_path) if output_path else None
        self._model = model or os.environ.get("CODEX_MODEL", None)
        self._analysis_enabled = analysis_enabled
        if full_access and not analysis_enabled:
            raise ValueError("--codex-full-access requires --codex-analysis")
        self._full_access = full_access
        self._analysis_workspace: Path | None = None
        self._analysis_memory: Path | None = None
        self._source_root = Path(self._repo_root)
        self._base_url = base_url or os.environ.get("CODEX_BASE_URL", None)
        self._provider_profile = provider_profile or os.environ.get(
            "RPENT_PROVIDER_PROFILE", None
        )
        if self._provider_profile:
            validate_provider_profile(
                self._provider_profile, client_protocol="responses"
            )
            if not self._base_url:
                raise ValueError(
                    f"provider_profile={self._provider_profile!r} requires base_url or CODEX_BASE_URL"
                )
        self._api_key = (
            api_key
            or os.environ.get("CODEX_API_KEY", None)
            or (
                os.environ.get("OPENAI_API_KEY", None)
                if (self._base_url or self._provider_profile)
                else None
            )
        )
        self._service_tier = os.environ.get("CODEX_SERVICE_TIER", None)
        self._dashboard_events = dashboard_events
        if reasoning_effort not in REASONING_EFFORTS:
            raise ValueError(f"unsupported reasoning effort: {reasoning_effort}")
        self._thread_options = {
            "approval_mode": openai_codex.ApprovalMode.deny_all,
            "cwd": self._repo_root,
            "model": self._model,
            "sandbox": openai_codex.Sandbox.full_access,
        }
        if self._service_tier:
            self._thread_options["service_tier"] = self._service_tier
        self._turn_options = {
            **self._thread_options,
            "effort": getattr(ReasoningEffort, reasoning_effort),
        }
        self._active_base_url: str | None = None
        self._active_gateway: Any = None

    def solve(
        self,
        *,
        system_prompt: str,
        user_message: str,
        toolkit: Toolkit,
        max_turns: int,
        input_queue: queue.Queue[str | None] | None = None,
        dashboard_interaction: DashboardInteractionPort | None = None,
    ) -> PlannerResult:
        """Keep fixed instructions separate and scope optional native analysis."""
        kwargs = {
            "system_prompt": system_prompt,
            "user_message": user_message,
            "toolkit": toolkit,
            "max_turns": max_turns,
            "input_queue": input_queue,
            "dashboard_interaction": dashboard_interaction,
        }
        journal = getattr(toolkit, "journal", None)
        if journal is not None:
            journal.append(
                "sdk_request",
                {
                    "system": system_prompt,
                    "user": user_message,
                    "options": self._turn_options,
                    "model": self._model,
                    "fixed_instruction_role": "developer_instructions",
                    "analysis_enabled": self._analysis_enabled,
                },
            )
        old_root, old_thread, old_turn = (
            self._repo_root,
            self._thread_options,
            self._turn_options,
        )
        self._thread_options = {**old_thread, "developer_instructions": system_prompt}
        restricted = (
            getattr(toolkit, "planner_tools_only", False) or self._analysis_enabled
        )
        trace_dir = (
            Path(self._output_dir) / "provider_exchanges"
            if self._provider_profile
            else None
        )
        request_timeout_s = max(float(self._timeout_s or 600), 60.0)
        try:
            with open_provider_gateway(
                self._base_url,
                provider_profile=self._provider_profile,
                trace_dir=trace_dir,
                request_timeout_s=request_timeout_s,
            ) as (effective_base_url, gateway):
                self._active_base_url = effective_base_url
                self._active_gateway = gateway
                try:
                    if not restricted:
                        result = self._solve(**kwargs)
                    else:
                        with tempfile.TemporaryDirectory(
                            prefix="rpent-planner-"
                        ) as directory:
                            root = Path(directory)
                            home = root / "codex"
                            home.mkdir()
                            self._restricted_home = home
                            self._restricted_tools = [
                                tool.name for tool in toolkit.list_tools()
                            ]
                            if self._analysis_enabled:
                                memory = getattr(toolkit, "memory", None)
                                self._analysis_memory = (
                                    memory.root if memory is not None else None
                                )
                                cwd = prepare_workspace(
                                    Path(self._output_dir), self._analysis_memory
                                )
                                self._analysis_workspace = cwd
                                if memory is not None:
                                    memory.restrict_writes_to(cwd)
                                self._thread_options = {
                                    k: v
                                    for k, v in self._thread_options.items()
                                    if k != "sandbox"
                                }
                                self._turn_options = {
                                    k: v for k, v in old_turn.items() if k != "sandbox"
                                }
                                self._thread_options["config"] = {
                                    "model_reasoning_effort": self._turn_options[
                                        "effort"
                                    ].value
                                }
                                if self._full_access:
                                    self._thread_options["sandbox"] = (
                                        openai_codex.Sandbox.full_access
                                    )
                                    self._turn_options["sandbox"] = (
                                        openai_codex.Sandbox.full_access
                                    )
                            else:
                                cwd = root / "work"
                                cwd.mkdir()
                                self._thread_options["sandbox"] = (
                                    openai_codex.Sandbox.read_only
                                )
                                self._turn_options = {
                                    **old_turn,
                                    "sandbox": openai_codex.Sandbox.read_only,
                                }
                            self._repo_root = str(cwd)
                            self._thread_options["cwd"] = str(cwd)
                            self._turn_options["cwd"] = str(cwd)
                            result = self._solve(**kwargs)
                finally:
                    self._active_base_url = None
                    self._active_gateway = None
                if gateway is not None:
                    records = gateway.trace_records
                    result.stats["provider_profile"] = self._provider_profile
                    result.stats["provider_exchanges"] = len(records)
                    if result.error:
                        detail = get_model_exchange_error(records, interrupted=True)
                        if detail and detail not in result.error:
                            result.error = f"{result.error} ({detail})"
                return result
        finally:
            self._repo_root, self._thread_options, self._turn_options = (
                old_root,
                old_thread,
                old_turn,
            )
            self._restricted_home = None
            self._restricted_tools = []
            self._analysis_workspace = None
            self._analysis_memory = None

    def _solve(
        self,
        *,
        system_prompt: str,
        user_message: str,
        toolkit: Toolkit,
        max_turns: int,
        input_queue: queue.Queue[str | None] | None = None,
        dashboard_interaction: DashboardInteractionPort | None = None,
    ) -> PlannerResult:
        """Run one or more Codex SDK turns for the given prompt."""
        import rpent.planner.codex as _codex_pkg

        if input_queue is not None and dashboard_interaction is not None:
            raise ValueError(
                "input_queue and dashboard_interaction cannot be used together"
            )
        prompt = user_message
        if dashboard_interaction is not None:
            return asyncio.run(
                self._solve_dashboard(
                    prompt=prompt,
                    initial_user_text=user_message,
                    toolkit=toolkit,
                    max_turns=max_turns,
                    interaction=dashboard_interaction,
                )
            )
        output_path, raw_stream_path, last_message_path = self._output_paths()
        recorder = _Recorder(
            max_turns=max_turns,
            dashboard_events=self._dashboard_events,
        )
        timeout = request_timeout(toolkit)
        wait_clock = ModelWaitClock(timeout) if timeout is not None else None
        state: dict[str, Any] = {"model_wait_clock": wait_clock}

        mcp_server = _codex_pkg.HttpMcpServer(
            TimedToolkit(toolkit, wait_clock) if wait_clock else toolkit
        )
        mcp_url = mcp_server.start()
        logger.info("mcp http endpoint: %s", mcp_url)

        model_desc = self._model or "(configured default)"
        logger.info("prompt: %d chars", len(prompt))
        logger.info("output_dir: %s", self._output_dir)
        logger.info(
            "invoking Codex SDK model %s (episode timeout seconds: %s)",
            model_desc,
            self._timeout_s,
        )

        started = time.time()
        worker = _codex_pkg.threading.Thread(
            target=self._run_session,
            args=(
                prompt,
                output_path,
                raw_stream_path,
                last_message_path,
                recorder,
                state,
                mcp_url,
                toolkit,
                input_queue,
            ),
            name="codex-sdk",
            daemon=True,
        )
        if wait_clock is not None:
            wait_clock.reset()
        worker.start()
        error: str | None = None
        try:
            if wait_clock is None:
                worker.join(timeout=self._timeout_s)
            else:
                deadline = (
                    time.monotonic() + self._timeout_s
                    if self._timeout_s is not None
                    else None
                )
                while worker.is_alive():
                    interval = 0.05
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        interval = min(interval, remaining)
                    if wait_clock.remaining() == 0:
                        error = str(wait_clock.error())
                        break
                    worker.join(timeout=interval)

            if worker.is_alive():
                error = error or f"Codex SDK timed out after {self._timeout_s}s"
                try:
                    toolkit.cancel_active_and_wait()
                except Exception as cancel_error:
                    logger.warning(
                        "failed to cancel toolkit work after Codex timeout: %s",
                        cancel_error,
                    )
                _interrupt(state)
                rendered = f"\n[codex-planner] {error}\n"
                with open(output_path, "a") as out_f:
                    out_f.write(rendered)
                with open(raw_stream_path, "a") as raw_f:
                    _write_jsonl(raw_f, {"type": "timeout", "message": error})
                logger.info(rendered.rstrip())
                worker.join(timeout=15)
            elif "error" in state:
                exc = state["error"]
                error = f"{type(exc).__name__}: {exc}"
                rendered = f"\n[codex-planner] {error}\n"
                with open(output_path, "a") as out_f:
                    out_f.write(rendered)
                with open(raw_stream_path, "a") as raw_f:
                    _write_jsonl(raw_f, {"type": "error", "message": error})
                logger.info(rendered.rstrip())
        finally:
            try:
                toolkit.cancel_active_and_wait()
            except Exception as exc:
                logger.exception("Codex toolkit cleanup failed")
                error = error or f"Toolkit cleanup failed: {exc}"
            finally:
                mcp_server.stop()

        elapsed = time.time() - started
        text = state.get("text", "") or output_path.read_text(errors="replace")
        error = error or recorder.error

        logger.info("Codex SDK finished in %.1fs", elapsed)
        logger.info("output: %s", output_path)
        logger.info("raw stream: %s", raw_stream_path)

        return PlannerResult(
            finish_result=recorder.finish_result,
            messages=[{"role": "codex_sdk", "content": text}],
            stats={
                "backend": "codex_sdk",
                "elapsed_s": round(elapsed, 1),
                "output_chars": len(text),
                "output_path": str(output_path),
                "raw_stream_path": str(raw_stream_path),
                "last_message_path": str(last_message_path),
                "last_message_chars": len(recorder.final_response or ""),
                **recorder.stats(),
            },
            error=error,
        )

    def _output_paths(self) -> tuple[Path, Path, Path]:
        if self._output_path is None:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".out", prefix="codex_sdk_task_", delete=False
            ) as file_obj:
                output_path = Path(file_obj.name)
        else:
            output_path = self._output_path
            output_path.parent.mkdir(parents=True, exist_ok=True)
        return (
            output_path,
            output_path.with_suffix(output_path.suffix + ".stream.jsonl"),
            output_path.with_suffix(output_path.suffix + ".last"),
        )

    def _run_session(
        self,
        prompt: str,
        output_path: Path,
        raw_stream_path: Path,
        last_message_path: Path,
        recorder: _Recorder,
        state: dict[str, Any],
        mcp_url: str,
        toolkit: Toolkit,
        input_queue: "queue.Queue[str | None] | None" = None,
    ) -> None:
        try:
            chunks: list[str] = []
            with openai_codex.Codex(config=self._build_config(mcp_url)) as codex:
                state["codex"] = codex
                thread = codex.thread_start(**self._thread_options)
                state["thread"] = thread

                with (
                    open(output_path, "w") as out_f,
                    open(raw_stream_path, "w") as raw_f,
                ):
                    write_lock = threading.Lock()

                    turn = thread.turn(prompt, **self._turn_options)
                    state["turn"] = turn

                    stop_steer: threading.Event | None = None
                    if input_queue is not None:
                        stop_steer = threading.Event()

                        def _steer() -> None:
                            while True:
                                nxt = next_user_line(input_queue)
                                if stop_steer.is_set():
                                    return
                                if nxt is None:
                                    toolkit.cancel_active_and_wait()
                                    try:
                                        turn.interrupt()
                                    except Exception:
                                        pass
                                    return
                                rendered = f"\n[user] {nxt}\n"
                                with write_lock:
                                    chunks.append(rendered)
                                    out_f.write(rendered)
                                    out_f.flush()
                                logger.info(rendered.strip())
                                try:
                                    turn.steer(nxt)
                                except Exception as e:
                                    rendered = f"\n[codex-planner] steer failed: {e}\n"
                                    with write_lock:
                                        chunks.append(rendered)
                                        out_f.write(rendered)
                                        out_f.flush()
                                    logger.info(rendered.strip())
                                    return

                        threading.Thread(
                            target=_steer,
                            name="codex-steer",
                            daemon=True,
                        ).start()

                    limit_reached = False
                    journal = getattr(toolkit, "journal", None)
                    try:
                        for event in turn.stream():
                            payload_json = _message_to_json(event)
                            if journal is not None:
                                journal.append("sdk_event", payload_json)
                            _write_jsonl(raw_f, payload_json)
                            previous_turns = recorder.turns
                            if rendered := recorder.observe(event):
                                with write_lock:
                                    chunks.append(rendered)
                                    out_f.write(rendered)
                                    out_f.flush()
                                logger.info(rendered.strip())
                            if (
                                recorder.turns > previous_turns
                                and state.get("model_wait_clock") is not None
                            ):
                                state["model_wait_clock"].reset()
                            stop_result = getattr(toolkit, "planner_stop_result", None)
                            if stop_result is not None:
                                recorder.finish_result = stop_result
                            if (
                                str(_get(event, "method", "")) != "turn/completed"
                                and not limit_reached
                                and (
                                    stop_result is not None
                                    or (
                                        recorder.finish_result is None
                                        and recorder.turns >= recorder.max_turns
                                    )
                                )
                            ):
                                limit_reached = True
                                try:
                                    turn.interrupt()
                                except openai_codex.JsonRpcError as exc:
                                    if exc.message != "no active turn to interrupt":
                                        raise
                    finally:
                        if stop_steer is not None:
                            stop_steer.set()
                            if input_queue is not None:
                                input_queue.put(None)

            state["text"] = "".join(chunks)
            if recorder.final_response is not None:
                last_message_path.write_text(recorder.final_response)
        except Exception as e:
            state["error"] = e

    async def _solve_dashboard(
        self,
        *,
        prompt: str,
        initial_user_text: str,
        toolkit: Toolkit,
        max_turns: int,
        interaction: DashboardInteractionPort,
    ) -> PlannerResult:
        """Run a controllable sequence of turns on one Codex thread."""
        import rpent.planner.codex as _codex_pkg

        output_path, raw_stream_path, last_message_path = self._output_paths()
        recorder = _Recorder(
            max_turns=max_turns, dashboard_events=self._dashboard_events
        )
        chunks: list[str] = []
        error: str | None = None
        started = time.time()

        timeout = request_timeout(toolkit)
        wait_clock = ModelWaitClock(timeout) if timeout is not None else None
        mcp_server = _codex_pkg.HttpMcpServer(
            TimedToolkit(toolkit, wait_clock) if wait_clock else toolkit
        )
        mcp_url = mcp_server.start()
        try:
            with open(output_path, "w") as out_f, open(raw_stream_path, "w") as raw_f:

                def emit_event(event: Any) -> None:
                    journal = getattr(toolkit, "journal", None)
                    if journal is not None:
                        journal.append("sdk_event", _message_to_json(event))
                    _write_jsonl(raw_f, _message_to_json(event))
                    rendered = recorder.observe(event)
                    stop_result = getattr(toolkit, "planner_stop_result", None)
                    if stop_result is not None:
                        recorder.finish_result = stop_result
                    if rendered:
                        chunks.append(rendered)
                        out_f.write(rendered)
                        out_f.flush()

                def emit_user(text: str, *, initial: bool = False) -> None:
                    display = (
                        "[initial task instructions submitted]" if initial else text
                    )
                    rendered = f"\n[user] {display}\n"
                    chunks.append(rendered)
                    out_f.write(rendered)
                    out_f.flush()
                    self._dashboard_events.emit(
                        TranscriptEvent(
                            {"type": "initial_prompt"}
                            if initial
                            else {"type": "user", "text": text}
                        )
                    )

                control = DashboardPlannerControl(
                    interaction=interaction,
                    cancel_active_and_wait=toolkit.cancel_active_and_wait,
                    resume_calls=toolkit.resume_calls,
                    emit_user=emit_user,
                    emit_initial_user=lambda: emit_user(
                        initial_user_text, initial=True
                    ),
                )
                session = _CodexDashboardSession(
                    config=self._build_config(mcp_url),
                    thread_options=self._thread_options,
                    turn_options=self._turn_options,
                    recorder=recorder,
                    emit_event=emit_event,
                    control=control,
                    wait_clock=wait_clock,
                )
                try:
                    await asyncio.wait_for(session.run(prompt), timeout=self._timeout_s)
                except asyncio.TimeoutError:
                    error = f"Codex SDK timed out after {self._timeout_s}s"
                    control.end()
                    _write_jsonl(raw_f, {"type": "timeout", "message": error})
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    control.end()
                    _write_jsonl(raw_f, {"type": "error", "message": error})
                finally:
                    try:
                        await control.cancel_active_toolkit()
                    except Exception as exc:
                        cleanup_error = (
                            "Codex toolkit cancellation failed: "
                            f"{type(exc).__name__}: {exc}"
                        )
                        logger.warning(cleanup_error)
                        error = error or cleanup_error
                    await session.close()
        finally:
            try:
                await cancel_and_wait(toolkit.cancel_active_and_wait)
            except Exception as exc:
                logger.exception("Codex toolkit cleanup failed")
                error = error or f"Toolkit cleanup failed: {exc}"
            finally:
                await asyncio.to_thread(mcp_server.stop)

        if recorder.final_response is not None:
            last_message_path.write_text(recorder.final_response)
        text = "".join(chunks)
        return PlannerResult(
            finish_result=recorder.finish_result,
            messages=[{"role": "codex_sdk", "content": text}],
            stats={
                "backend": "codex_sdk",
                "elapsed_s": round(time.time() - started, 1),
                "output_chars": len(text),
                "output_path": str(output_path),
                "raw_stream_path": str(raw_stream_path),
                "last_message_path": str(last_message_path),
                "last_message_chars": len(recorder.final_response or ""),
                **recorder.stats(),
            },
            error=error or session.error or recorder.error,
        )

    def _build_config(self, mcp_url: str) -> Any:
        effective_base_url = (
            self._active_base_url
            if self._active_base_url is not None
            else self._base_url
        )
        config = build_codex_config(
            mcp_url=mcp_url,
            base_url=effective_base_url,
            api_key=self._api_key,
            cwd=self._repo_root,
        )
        home = getattr(self, "_restricted_home", None)
        if home is None:
            return config
        if (home / "auth.json").is_symlink():
            (home / "auth.json").unlink()
        env, overrides = _isolated_codex_environment(
            config.env, home, config.config_overrides
        )
        disabled = (
            "shell_tool",
            "unified_exec",
            "view_image",
            "view_image_tool",
            "js_repl",
            "code_mode",
            "multi_agent",
            "multi_agent_v2",
            "image_generation",
            "goals",
            "hooks",
            "browser_use",
            "computer_use",
        )
        analysis = ()
        if self._analysis_enabled:
            mounted_skills = _mount_configured_skills(home)
            analysis = analysis_overrides(
                self._analysis_workspace,
                self._analysis_memory,
                self._source_root,
                full_access=self._full_access,
            )
            manifest = {
                "requested_model": self._model,
                "requested_effort": self._turn_options["effort"].value,
                "analysis_enabled": True,
                "permission_profile": "full_access"
                if self._full_access
                else "rpent_analysis",
                "approval_policy": "never",
                "workspace": str(self._analysis_workspace),
                "robot_tools": self._restricted_tools,
                "requested_features": ["shell", "python_execution", "image_viewing"],
                "mounted_skills": mounted_skills,
                "fixed_instruction_role": "developer_instructions",
            }
            (Path(self._output_dir) / "codex-capabilities.json").write_text(
                json.dumps(manifest, indent=2) + "\n"
            )
        return replace(
            config,
            env=env,
            config_overrides=overrides
            + config.config_overrides
            + tuple(f"features.{name}=false" for name in disabled)
            + (
                'mcp_servers.rpent.default_tools_approval_mode="approve"',
                "mcp_servers.rpent.enabled_tools=" + json.dumps(self._restricted_tools),
                "tools.update_plan.enabled=false",
                "tools.experimental_request_user_input.enabled=false",
                'web_search="disabled"',
                "apps._default.enabled=false",
            )
            + analysis,
        )


class _CodexDashboardSession:
    """Own one Codex thread and its current interruptible turn."""

    def __init__(
        self,
        *,
        config: Any,
        thread_options: dict[str, Any],
        turn_options: dict[str, Any],
        recorder: _Recorder,
        emit_event,
        control: DashboardPlannerControl,
        wait_clock: ModelWaitClock | None = None,
    ) -> None:
        self._config = config
        self._thread_options = thread_options
        self._turn_options = turn_options
        self._recorder = recorder
        self._emit_event = emit_event
        self._control = control
        self._wait_clock = wait_clock
        self._codex: Any | None = None
        self._thread: Any | None = None
        self._turn: Any | None = None
        self._turn_done: asyncio.Event | None = None
        self._turn_task: asyncio.Task[Any] | None = None
        self._closing = False
        self.error: str | None = None

    async def run(self, prompt: str) -> None:
        self._codex = openai_codex.AsyncCodex(self._config)
        self._thread = await self._codex.thread_start(**self._thread_options)
        await self._submit_text(_initial_dashboard_input(prompt))
        await self._control.start()
        await self._control.run(self)

    async def submit(self, message: DashboardMessage) -> int:
        """Steer the active turn or start a turn in the same conversation."""
        return await self._submit_text(message.text)

    async def _submit_text(self, text: str | list) -> int:
        if self._closing or self._thread is None:
            raise RuntimeError("Codex conversation is closed")
        if self._turn is not None:
            await self._turn.steer(text)
            return 0
        if self._wait_clock is None:
            self._turn = await self._thread.turn(text, **self._turn_options)
        else:
            self._wait_clock.reset()
            try:
                self._turn = await asyncio.wait_for(
                    self._thread.turn(text, **self._turn_options),
                    timeout=self._wait_clock.seconds,
                )
            except asyncio.TimeoutError as exc:
                raise self._wait_clock.error() from exc
        self._turn_done = asyncio.Event()
        self._turn_task = asyncio.create_task(
            self._consume_turn(self._turn, self._turn_done)
        )
        return 1

    async def interrupt(self) -> int:
        turn = self._turn
        done = self._turn_done
        if turn is None or done is None:
            return 0
        await turn.interrupt()
        try:
            await asyncio.wait_for(done.wait(), timeout=15)
        except asyncio.TimeoutError:
            raise RuntimeError("Codex did not finish the interrupted turn") from None
        return 0

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        turn = self._turn
        done = self._turn_done
        if turn is not None and done is not None:
            with contextlib.suppress(Exception):
                await turn.interrupt()
            try:
                await asyncio.wait_for(done.wait(), timeout=15)
            except asyncio.TimeoutError:
                if self._turn_task is not None:
                    self._turn_task.cancel()
        if self._turn_task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._turn_task
        if self._codex is not None:
            with contextlib.suppress(Exception):
                await self._codex.close()

    async def _consume_turn(self, turn: Any, done: asyncio.Event) -> None:
        limit_reached = False
        events = timed_sdk_events(turn.stream(), self._wait_clock)
        try:
            async for event in events:
                previous_turns = self._recorder.turns
                self._emit_event(event)
                if (
                    self._wait_clock is not None
                    and self._recorder.turns > previous_turns
                ):
                    self._wait_clock.reset()
                method = str(_get(event, "method", ""))
                payload = _get(event, "payload")

                if (
                    method == "item/completed"
                    and _is_tool_item(_get(payload, "item"))
                    and self._recorder.finish_result is None
                    and self._recorder.turns < self._recorder.max_turns
                ):
                    await self._control.tool_completed(self)

                if (
                    method != "turn/completed"
                    and not limit_reached
                    and (
                        (self._recorder.finish_result or {}).get("environment_stopped")
                        or (
                            self._recorder.finish_result is None
                            and self._recorder.turns >= self._recorder.max_turns
                        )
                    )
                ):
                    limit_reached = True
                    try:
                        await turn.interrupt()
                    except openai_codex.JsonRpcError as exc:
                        if exc.message != "no active turn to interrupt":
                            raise

                if method != "turn/completed":
                    continue
                status = _status(_get(payload, "turn"))
                self._turn = None
                self._turn_done = None
                done.set()
                if self._closing:
                    return
                if status == "failed":
                    self.error = self._recorder.error or "Codex turn failed"
                if (
                    self.error is not None
                    or self._recorder.finish_result is not None
                    or self._recorder.turns >= self._recorder.max_turns
                ):
                    self._control.end()
                else:
                    await self._control.complete(self)
                return
            raise RuntimeError("Codex turn stream ended without turn/completed")
        except Exception as exc:
            if isinstance(exc, ModelRequestTimeout):
                self._emit_event(
                    {
                        "method": "model_wait_timeout",
                        "payload": {
                            "message": str(exc),
                            "scope": "sdk_wait_excluding_native_tools",
                        },
                    }
                )
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(turn.interrupt(), timeout=15)
            self._turn = None
            self._turn_done = None
            done.set()
            self.error = f"{type(exc).__name__}: {exc}"
            if not self._closing:
                self._control.end()
        finally:
            await events.aclose()
