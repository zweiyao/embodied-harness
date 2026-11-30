# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Browser journeys against a disposable, read-only workbench."""

import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from rpent.dashboard.server import DashboardServer
from rpent.dashboard.state import DashboardState
from tests.unit_tests.rpent.dashboard.test_server_contracts import DASHBOARD_SPEC
from tests.unit_tests.rpent.dashboard.test_workbench import bench as bench

INSTRUCTION = "Move the synthetic block."


@pytest.fixture(autouse=True)
def isolated_configuration(monkeypatch):
    for key in ("RPENT_DASHBOARD_SETUP", "RPENT_TOOL_CATALOG"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def workbench_url(bench):
    bench.config["setup"] = {
        "profiles": [
            {"robot": "libero", "label": "LIBERO", "suites": {"demo": ["A", "B"]}}
        ]
    }
    root = bench.root / "session/tasks/0001_demo"
    root.mkdir(parents=True)
    for filename, data in {
        "dashboard_config.json": {
            "model": "fixture",
            "task": {"suite": "demo", "task": 0, "seed": 0},
        },
        "outcome.json": {"status": "completed", "environment_success": True},
        "states.json": {
            "steps": [
                {"step_idx": 0, "extras": {"task_language": INSTRUCTION}},
                {"step_idx": 1, "command": {"action": "observe"}},
            ]
        },
    }.items():
        (root / filename).write_text(json.dumps(data))
    state = DashboardState(
        output_dir=bench.root / "session", dashboard_spec=DASHBOARD_SPEC
    )
    state.workbench = bench
    state.shared_services_ready()
    server = DashboardServer(
        state=state, robot_name="libero", planner="api", model="fixture"
    )
    try:
        yield server.start()
    finally:
        if server._server is not None:
            server._server.should_exit = True


@pytest.fixture
def browser_page(workbench_url, tmp_path, request):
    from playwright.sync_api import sync_playwright

    root = Path(os.environ.get("VERIFY_APP_ARTIFACTS", tmp_path))
    root.mkdir(parents=True, exist_ok=True)
    evidence = Path(tempfile.mkdtemp(prefix=request.node.name + "-", dir=root))
    errors = []
    origin = urlsplit(workbench_url)
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        context = browser.new_context(
            service_workers=getattr(request, "param", "block"),
            viewport={"width": 1280, "height": 900},
        )
        context.tracing.start(screenshots=True, snapshots=True, sources=True)
        page = context.new_page()
        page.set_default_timeout(7000)

        def guard(route):
            req = route.request
            url = urlsplit(req.url)
            if (url.scheme, url.netloc) != (
                origin.scheme,
                origin.netloc,
            ) or req.method != "GET":
                errors.append(f"blocked {req.method} {url.path}")
                route.abort()
            else:
                route.continue_()

        context.route("**/*", guard)
        page.on(
            "console",
            lambda msg: (
                errors.append("console: " + msg.text) if msg.type == "error" else None
            ),
        )
        page.on("pageerror", lambda exc: errors.append(f"page: {exc}"))
        page.on(
            "requestfailed",
            lambda req: errors.append(
                f"request: {req.failure} {urlsplit(req.url).path}"
            ),
        )
        page.on(
            "response",
            lambda res: (
                errors.append(f"HTTP {res.status} {urlsplit(res.url).path}")
                if res.status >= 400
                else None
            ),
        )
        try:
            yield page
        finally:
            try:
                page.screenshot(path=evidence / "screen.png")
            finally:
                (evidence / "browser-errors.json").write_text(
                    json.dumps(errors, ensure_ascii=False, indent=2)
                )
                context.tracing.stop(path=evidence / "trace.zip")
                context.close()
            assert not errors, f"{errors} (evidence: {evidence})"


def test_setup_preview(workbench_url, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    page.goto(workbench_url)
    expect(page.locator("#status")).to_contain_text("服务已就绪")
    page.locator("#task").select_option("1")
    page.locator("#seed").select_option("3")
    expect(page.locator("#command")).to_have_text("/rpent-task demo 1 3")
    expect(page.locator("#enter")).to_be_disabled()


def test_tool_details(workbench_url, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    page.goto(workbench_url + "/tools")
    expect(page.locator("#status")).to_contain_text("目录只读查看")
    card = page.locator("article").filter(has=page.get_by_text("move_to", exact=True))
    card.get_by_role("button").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name="move_to", exact=True)).to_be_visible()
    expect(dialog.get_by_role("heading", name="参数", exact=True)).to_be_visible()
    dialog.get_by_role("button", name="关闭").click()
    expect(dialog).to_have_count(0)


def test_run_replay(workbench_url, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    page.goto(workbench_url + "/runs")
    expect(page.locator("#status")).to_contain_text("1 次实验")
    page.get_by_text("demo / task 0 · A · 1 条记录", exact=True).click()
    expect(page.locator(".task-instruction")).to_contain_text(INSTRUCTION)
    expect(page.get_by_text("任务成功", exact=True)).to_be_visible()
    page.get_by_role("link", name="查看过程").click()
    expect(page.locator("#status")).to_contain_text("历史实验")
    expect(page.get_by_text("官方成功：是", exact=False)).to_be_visible()
    expect(page.get_by_role("heading", name="第 1 步 · observe")).to_be_visible()
    page.get_by_role("button", name="0 初始").click()
    expect(page.get_by_role("heading", name="第 0 步 · 初始状态")).to_be_visible()


def test_shared_run_history_entry(workbench_url, browser_page, bench):
    from playwright.sync_api import expect

    page = browser_page
    index_url = workbench_url + "/runs?archive=shared"
    detail_url = workbench_url + "/runs?id=" + bench.runs()[0]["id"]

    def configure_history(route):
        response = route.fetch()
        html = response.text().replace(
            'name="rpent-run-history" content=""',
            f'name="rpent-run-history" content="{index_url}"',
        )
        route.fulfill(response=response, body=html)

    page.route(workbench_url + "/runs", configure_history)
    page.route(detail_url, configure_history)
    page.goto(workbench_url)
    page.get_by_role("link", name="实验记录", exact=True).click()
    expect(page).to_have_url(index_url)
    expect(page.locator("#status")).to_contain_text("1 次实验")

    page.goto(detail_url)
    expect(page.locator(".task-instruction")).to_contain_text(INSTRUCTION)
    expect(page).to_have_url(detail_url)
    page.get_by_role("link", name="返回实验文件夹").click()
    expect(page).to_have_url(index_url)


# Playwright's blocking init script accesses navigator.serviceWorker, which
# the archived page's sandbox already forbids.
@pytest.mark.parametrize("browser_page", ["allow"], indirect=True)
def test_archived_interaction_replay(workbench_url, browser_page, bench):
    from playwright.sync_api import expect

    page = browser_page
    folder = page.get_by_text("demo / task 0 · A · 1 条记录", exact=True)
    replay = page.get_by_role("link", name="逐轮回放")
    page.goto(workbench_url + "/runs")
    folder.click()
    expect(page.get_by_role("link", name="查看过程")).to_be_visible()
    expect(replay).to_have_count(0)

    run = bench.runs()[0]
    replay_path = f"/api/runs/{run['id']}/artifact/replay.html"
    assert page.request.get(workbench_url + replay_path).status == 404
    template_path = (
        Path(__file__).resolve().parents[3] / "deploy/experiment-replay/page.html"
    )
    turns = [
        {
            "turn": n,
            "step_before": 0,
            "step_after": 0,
            "from_start": n - 1,
            "reply": [f"Synthetic reply {n}"],
            "calls": [],
            "items": [],
            "usage": {},
        }
        for n in (1, 2)
    ]
    payload = {
        "run": {
            "robot": "libero",
            "model": "fixture",
            "task": {"task": 0},
            "instruction": INSTRUCTION,
            "backend": "api",
            "outcome": run["outcome"],
            "turns": turns,
            "videos": {},
            "frames": {},
            "summaries": [],
        },
        "media": {},
    }
    (Path(run["path"]) / "replay.html").write_text(
        template_path.read_text().replace("__PAYLOAD__", json.dumps(payload), 1)
    )
    page.reload()
    folder.click()
    expect(replay).to_have_attribute("href", replay_path)
    page.get_by_role("link", name="查看过程").click()
    expect(replay).to_have_attribute("href", replay_path)
    with page.expect_response(workbench_url + replay_path) as opened:
        replay.click()
    assert "sandbox allow-scripts;" in opened.value.headers["content-security-policy"]
    expect(page.get_by_role("heading", name="LIBERO · 任务 0")).to_be_visible()
    expect(page.locator("#panel")).to_contain_text("Synthetic reply 1")
    page.get_by_role("button", name="下一轮").click()
    expect(page).to_have_url(workbench_url + replay_path + "#turn-2")
    expect(page.locator("#panel")).to_contain_text("Synthetic reply 2")
    page.reload()
    expect(page.locator("#panel")).to_contain_text("Synthetic reply 2")


def test_console_stream(workbench_url, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    page.goto(workbench_url + "/console", wait_until="domcontentloaded")
    expect(page.locator("#connMeta")).to_contain_text("live")
    expect(page.locator("#runIdentity")).to_have_text("尚未开始实验")
    expect(page.locator("#abortExperiment")).to_be_disabled()


def test_manual_gripper(workbench_url, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    commands = []

    def setup(route):
        data = route.fetch().json()
        data.update(
            robot="flexiv",
            profiles=[
                {
                    "robot": "flexiv",
                    "label": "Flexiv",
                    "note": "",
                    "inspections": ["仅观察"],
                }
            ],
        )
        route.fulfill(json=data)

    def gripper(route):
        direction = urlsplit(route.request.url).path.rsplit("/", 1)[1]
        commands.append((route.request.method, direction))
        opened = direction == "open"
        route.fulfill(json={"reached": opened, "width_m": 0.086 if opened else 0.02})

    page.route(workbench_url + "/api/setup", setup)
    page.route(
        workbench_url + "/api/flexiv/status",
        lambda route: route.fulfill(
            json={
                "control_backend": "rdk",
                "armed": True,
                "gripper_ready": True,
                "gripper_available": True,
                "state": {
                    "mode": "TEST",
                    "tcp_pose": [0, 0, 0],
                    "gripper_width_m": 0.05,
                },
            }
        ),
    )
    page.route(workbench_url + "/api/flexiv/gripper/*", gripper)
    page.goto(workbench_url)
    toggle = page.get_by_role("button", name="夹爪 ▾")
    expect(toggle).to_be_visible()
    expect(toggle).to_be_disabled()
    page.locator("#physicalMode").select_option("supervised")
    toggle.click()
    expect(page.get_by_role("button", name="张开", exact=True)).to_be_visible()
    assert not commands
    page.get_by_role("button", name="张开", exact=True).evaluate(
        "(b) => { b.click(); b.click(); }"
    )
    expect(page.locator("#gripperResult")).to_have_text("已到位 · 实测开度 86.0 mm")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    page.get_by_role("button", name="闭合", exact=True).click()
    expect(page.locator("#gripperResult")).to_have_text(
        "未到达目标开度 · 实测开度 20.0 mm"
    )
    assert commands == [("POST", "open"), ("POST", "close")]
    toggle.click()


def test_fixed_model_tools_restore_manual_selection(workbench_url, browser_page, bench):
    from playwright.sync_api import expect

    bench.profiles["fixed"] = {
        "id": "fixed",
        "label": "Fixed API fixture",
        "planner": "api",
        "model": "openai-chat:test",
        "fixed_tools": ["native:finish"],
    }
    page = browser_page
    page.goto(workbench_url)
    model = page.locator("#model")
    boxes = page.locator("#toolPicker input[type=checkbox]")
    model.select_option("api")
    page.locator("#nativeTools").click()
    before = boxes.evaluate_all("(xs) => xs.map(x => [x.checked, x.disabled])")
    model.select_option("fixed")
    expect(page.locator("#toolPicker input:checked")).to_have_count(1)
    expect(page.locator("#toolPicker input:enabled")).to_have_count(0)
    expect(page.locator("#toolSelectionActions")).to_be_hidden()
    model.select_option("api")
    assert boxes.evaluate_all("(xs) => xs.map(x => [x.checked, x.disabled])") == before
