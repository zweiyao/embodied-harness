# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Manual workbench selection, persistence and credential boundaries."""

import json
import os
import subprocess

import pytest
from fastapi.testclient import TestClient

from rpent.dashboard.server import DashboardServer
from rpent.dashboard.state import DashboardState
from rpent.dashboard.workbench import (
    RunJournal,
    Workbench,
    publish,
    source_snapshot,
    termination_reason,
)
from tests.unit_tests.rpent.dashboard.test_server_contracts import DASHBOARD_SPEC


def test_source_snapshot_skips_appledouble_metadata(tmp_path):
    root = tmp_path / "repo"
    source = root / "rpent" / "dashboard"
    source.mkdir(parents=True)
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    (source / "example.py").write_text("answer = 42\n")
    (source / "._example.py").write_bytes(b"\x00\x05\x16\x07\xa3")
    output = tmp_path / "snapshot"
    output.mkdir()

    snapshot = source_snapshot(root, output)

    assert set(snapshot["files"]) == {"rpent/dashboard/example.py"}
    assert (output / "code/rpent/dashboard/example.py").read_text() == "answer = 42\n"
    assert not (output / "code/rpent/dashboard/._example.py").exists()


@pytest.fixture
def bench(tmp_path):
    return Workbench(
        {
            "runs_root": str(tmp_path),
            "library_root": str(tmp_path / "library"),
            "setup": {},
            "models": [
                {"id": "api", "planner": "api", "model": "openai-chat:test"},
                {"id": "sdk", "planner": "codex", "model": "test"},
            ],
        }
    )


def candidate():
    return {
        "name": "sensor_test",
        "description": "fixture",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "source": 'def run(frames, params): return {"count": len(frames)}\n',
    }


@pytest.fixture
def finalized_record(bench):
    root = bench.root / "session/tasks/delete-me"
    root.mkdir(parents=True)
    (root / "dashboard_config.json").write_text("{}")
    (root / "outcome.json").write_text('{"status":"completed"}')
    (root / "events.jsonl").write_text('{"kind":"run_end"}\n')
    return root, bench.runs()[0]["id"]


def test_delete_record_removes_only_selected_directory(bench, finalized_record):
    root, run_id = finalized_record
    shared = bench.root / "shared"
    shared.mkdir()
    (shared / "keep").write_bytes(b"shared resource")
    (root / "external-link").symlink_to(shared, target_is_directory=True)
    (root / "episode.mp4").write_bytes(b"recording fixture")
    (root / "observations").mkdir()
    (root / "observations/0.png").write_bytes(b"image fixture")
    sibling = root.parent / "keep"
    sibling.mkdir()
    (sibling / "dashboard_config.json").write_text("{}")

    bench.delete_run(run_id)

    assert not root.exists()
    assert (shared / "keep").read_bytes() == b"shared resource"
    assert sibling.exists() and root.parent.exists()
    assert all(run["id"] != run_id for run in bench.runs())


@pytest.mark.parametrize("unfinished", ["missing_outcome", "open_journal"])
def test_delete_rejects_unfinalized_record(bench, finalized_record, unfinished):
    root, run_id = finalized_record
    if unfinished == "missing_outcome":
        (root / "outcome.json").unlink()
    else:
        (root / "events.jsonl").write_text('{"kind":"tool_request"}\n')
    with pytest.raises(RuntimeError, match="尚未结束归档"):
        bench.delete_run(run_id)
    assert root.exists()


def test_delete_configured_history_without_deleting_primary(bench, finalized_record):
    primary, _ = finalized_record
    history = bench.root / "archive"
    root = history / "session/tasks/delete-me"
    root.mkdir(parents=True)
    (root / "dashboard_config.json").write_text("{}")
    (root / "outcome.json").write_text('{"status":"completed"}')
    configured = Workbench({**bench.config, "history_roots": [str(history)]})
    run_id = next(run["id"] for run in configured.runs() if run["path"] == str(root))
    configured.delete_run(run_id)
    assert not root.exists()
    assert primary.exists() and history.exists()


def test_delete_api_requires_matching_confirmation(bench, finalized_record):
    root, run_id = finalized_record
    state = DashboardState(output_dir=bench.root / "ui", dashboard_spec=DASHBOARD_SPEC)
    state.workbench = bench
    client = TestClient(DashboardServer(state=state, robot_name="libero")._app)
    url = f"/api/runs/{run_id}"
    assert client.request("DELETE", url).status_code == 400
    assert (
        client.request("DELETE", url, json={"confirm_run_id": "wrong"}).status_code
        == 400
    )
    assert root.exists()
    response = client.request("DELETE", url, json={"confirm_run_id": run_id})
    assert response.status_code == 200 and response.json() == {"deleted": run_id}
    assert not root.exists()
    assert client.get(url).status_code == 404
    assert client.get(url + "/artifact/outcome.json").status_code == 404
    assert (
        client.request("DELETE", url, json={"confirm_run_id": run_id}).status_code
        == 404
    )


def test_delete_api_rejects_active_record_even_with_final_files(bench):
    state = DashboardState(output_dir=bench.root / "ui", dashboard_spec=DASHBOARD_SPEC)
    state.workbench = bench
    state.shared_services_ready()
    bench.checks = {profile: {"ok": True} for profile in bench.profiles}
    state.request_task({"seed": 1})
    claimed = state.wait_for_task(0)
    root = claimed.output_dir
    (root / "dashboard_config.json").write_text("{}")
    (root / "outcome.json").write_text('{"status":"completed"}')
    (root / "events.jsonl").write_text('{"kind":"run_end"}\n')
    client = TestClient(DashboardServer(state=state, robot_name="libero")._app)
    url = f"/api/runs/{state.run_id}"
    payload = {"confirm_run_id": state.run_id}
    assert client.request("DELETE", url, json=payload).status_code == 409
    assert root.exists()
    state.complete_task(state="succeeded")
    assert client.request("DELETE", url, json=payload).status_code == 200
    assert not root.exists()


def test_delete_does_not_follow_run_directory_outside_root(bench, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "dashboard_config.json").write_text("{}")
    alias = bench.root / "session/tasks/alias"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(outside, target_is_directory=True)
    # Even a guessed ID cannot turn the alias into a path-based deletion API.
    import hashlib

    run_id = hashlib.sha256(b"session/tasks/alias").hexdigest()[:20]
    with pytest.raises((ValueError, PermissionError)):
        bench.delete_run(run_id)
    assert (outside / "dashboard_config.json").exists()


def test_selection_is_explicit_and_versions_frozen(bench):
    version = publish(bench.library, candidate(), {"dependencies": ["back_project"]})
    assert all(t["origin"] == "native" for t in bench.selection())
    finish = ["native:finish"]
    for invalid in (
        [],
        finish * 2,
        finish + ["generated:missing"],
        finish + ["generated:" + version],
    ):
        with pytest.raises(ValueError):
            bench.selection(invalid)
    ids = finish + ["native:back_project", "generated:" + version]
    with pytest.raises(ValueError):
        bench.prepare({"tools": ids})
    bench.checks = {p: {"ok": True} for p in bench.profiles}
    frozen = bench.prepare({"tools": ids})
    new = candidate()
    new["source"] = 'def run(frames, params): return {"changed": True}\n'
    v2 = publish(bench.library, new, {"previous_version": version})
    assert frozen["frozen_tools"][-1]["source"] == candidate()["source"]
    with pytest.raises(ValueError):
        bench.selection(ids + ["generated:" + v2])
    assert [t["version"] for t in bench.catalog() if t["origin"] == "generated"] == [v2]
    assert not (bench.library / f"{version}.json").exists()
    assert not (bench.library / f"{version}.meta.json").exists()
    # Retrying a publication must not require the removed predecessor.
    assert publish(bench.library, new, {"previous_version": version}) == v2
    other = {**candidate(), "name": "sensor_other"}
    other_version = publish(bench.library, other, {})
    assert {t["version"] for t in bench.catalog() if t["origin"] == "generated"} == {
        v2,
        other_version,
    }


def test_first_profile_displays_its_fixed_tools(bench, tmp_path):
    fixed = ["native:move_to", "native:move_eef", "native:finish"]
    next(iter(bench.profiles.values()))["fixed_tools"] = fixed
    state = DashboardState(output_dir=tmp_path, dashboard_spec=DASHBOARD_SPEC)
    state.workbench = bench
    client = TestClient(DashboardServer(state=state, robot_name="libero")._app)
    assert client.get("/api/session/config").json()["tools"] == fixed


def test_server_rejects_unknown_and_arbitrary_model(bench, tmp_path):
    state = DashboardState(
        output_dir=tmp_path / "session", dashboard_spec=DASHBOARD_SPEC
    )
    state.workbench = bench
    state.shared_services_ready()
    client = TestClient(
        DashboardServer(state=state, robot_name="libero", planner="api")._app
    )
    assert (
        client.post("/api/session/config", json={"model": "bypass"}).status_code == 422
    )
    assert (
        client.post(
            "/api/session/config", json={"tools": ["native:finish"]}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/session/config", json={"tools": ["native:missing"]}
        ).status_code
        == 422
    )
    bench.checks = {p: {"ok": True} for p in bench.profiles}
    state.request_task({"seed": 1})
    state.set_next_config({"tools": ["native:finish", "native:segment"]})
    first = state.wait_for_task(0)
    assert first.request["tools"] == ["native:finish"]
    state.complete_task(state="succeeded")
    second_state = DashboardState(
        output_dir=tmp_path / "session", dashboard_spec=DASHBOARD_SPEC
    )
    second_state.workbench = bench
    second_state.shared_services_ready()
    second_state.request_task({"seed": 1})
    assert second_state.wait_for_task(0).output_dir != first.output_dir


def test_journal_persists_errors_and_redacts_secrets(bench, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret-value-12345")
    root = tmp_path / "session/tasks/0001_s1"
    root.mkdir(parents=True)
    (root / "dashboard_config.json").write_text("{}")
    log = RunJournal(root)
    log.append(
        "model_request",
        {"authorization": "x", "nested": "secret-value-12345", "image": b"abc"},
    )
    log.append("tool_error", {"error": "connection failed"})
    lines = [json.loads(l) for l in (root / "events.jsonl").read_text().splitlines()]
    assert lines[0]["payload"]["authorization"] == "[redacted]"
    assert lines[0]["payload"]["nested"] == "[redacted]"
    assert (root / lines[0]["payload"]["image"]["artifact"]).read_bytes() == b"abc"
    run = bench.runs()[0]
    assert bench.run(run["id"])["files"]
    with pytest.raises(ValueError):
        bench.artifact(run["id"], "../../../../outside")
    assert (
        termination_reason("ConnectionError", False, None, False) == "network_failure"
    )
    assert termination_reason(None, True, None, False) == "aborted"
    assert termination_reason("timed out", False, None, False) == "timeout"


def test_profile_credentials_are_restored(bench, tmp_path, monkeypatch):
    secret = tmp_path / "key"
    secret.write_text("test-secret")
    bench.profiles["api"]["key_file"] = str(secret)
    monkeypatch.setenv("CODEX_HOME", "before")
    with bench.environment("api"):
        import os

        assert os.environ["OPENAI_API_KEY"] == "test-secret"
        assert "CODEX_HOME" not in os.environ
    assert os.environ["CODEX_HOME"] == "before"


def test_only_selected_model_must_pass_connection_check(bench):
    bench.checks = {"api": {"ok": True}, "sdk": {"ok": False}}
    assert bench.prepare({"model_profile": "api"})["model_profile"] == "api"
    with pytest.raises(ValueError, match="所选模型"):
        bench.prepare({"model_profile": "sdk"})


@pytest.mark.parametrize("profile_id", ["api", "sdk"])
def test_model_profiles_preserve_server_network_environment(
    bench, monkeypatch, profile_id
):
    network = {
        "HTTP_PROXY": "http://remote-proxy.invalid:8080",
        "HTTPS_PROXY": "http://remote-proxy.invalid:8080",
        "ALL_PROXY": "socks5://remote-proxy.invalid:1080",
        "http_proxy": "http://remote-proxy.invalid:8080",
        "https_proxy": "http://remote-proxy.invalid:8080",
        "all_proxy": "socks5://remote-proxy.invalid:1080",
        "NO_PROXY": "localhost,127.0.0.1,::1",
        "no_proxy": "localhost,127.0.0.1,::1",
    }
    for key, value in network.items():
        monkeypatch.setenv(key, value)
    with bench.environment(profile_id):
        assert {key: os.environ.get(key) for key in network} == network
    with pytest.raises(RuntimeError, match="probe failed"):
        with bench.environment(profile_id):
            assert {key: os.environ.get(key) for key in network} == network
            raise RuntimeError("probe failed")
    assert {key: os.environ.get(key) for key in network} == network


def test_network_startup_failure_is_durable_and_not_task_failure(
    bench, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from rpent.cli import dashboard

    root = tmp_path / "session/tasks/0001_s1"
    root.mkdir(parents=True)
    state = SimpleNamespace(
        workbench=bench,
        workbench_aborted=False,
        run_id="fixture",
        journal=RunJournal(root),
    )
    claimed = SimpleNamespace(
        output_dir=root,
        request={
            "model_profile": "api",
            "frozen_tools": bench.selection(["native:finish"]),
        },
    )
    monkeypatch.setattr("rpent.utils.config.get_repo_root", lambda: tmp_path)
    monkeypatch.setattr("rpent.dashboard.workbench.source_snapshot", lambda *args: {})

    def fail(**kwargs):
        state.journal.append("model_request", {"prompt": "fixture"})
        raise ConnectionError("simulated disconnect")

    monkeypatch.setattr(dashboard, "_run_dashboard_task_inner", fail)
    with pytest.raises(ConnectionError):
        dashboard._run_dashboard_task(
            args=SimpleNamespace(),
            robot_spec=SimpleNamespace(name="libero"),
            state=state,
            claimed=claimed,
        )
    outcome = json.loads((root / "outcome.json").read_text())
    assert outcome["status"] == "network_failure"
    assert outcome["environment_success"] is None
    assert bench.runs()[0]["outcome"] == outcome
    assert len((root / "events.jsonl").read_text().splitlines()) == 2


def test_restart_recovers_only_unfinished_runs(bench, tmp_path):
    root = tmp_path / "session/tasks/0001_s1"
    root.mkdir(parents=True)
    (root / "manifest.json").write_text("{}")
    (root / "events.jsonl").write_text('{"kind":"tool_request"}\n')
    bench.recover_interrupted()
    assert json.loads((root / "outcome.json").read_text())["status"] == "abnormal_exit"
    assert (root / "events.jsonl").read_text() == '{"kind":"tool_request"}\n'
    (root / "outcome.json").write_text(
        '{"status":"completed","environment_success":true}'
    )
    bench.recover_interrupted()
    assert (
        json.loads((root / "outcome.json").read_text())["environment_success"] is True
    )


def test_abort_uses_native_drain_without_scheduling_another_task(bench, tmp_path):
    state = DashboardState(
        output_dir=tmp_path / "session", dashboard_spec=DASHBOARD_SPEC
    )
    state.workbench = bench
    state.shared_services_ready()
    bench.checks = {p: {"ok": True} for p in bench.profiles}
    state.request_task({"seed": 1})
    first = state.wait_for_task(0)
    client = TestClient(
        DashboardServer(state=state, robot_name="libero", planner="api")._app
    )
    assert client.post("/api/session/abort").status_code == 200
    assert state.workbench_aborted and state.task_replacement_requested
    state.complete_task_replacement()
    state.complete_task(state="cancelled")
    assert state.session_state == "ready"
    assert state.wait_for_task(0) is None
    assert "operator_abort" in (first.output_dir / "events.jsonl").read_text()


def test_manual_experiments_preserve_scene_config_without_pilot_cells(bench, tmp_path):
    bench.checks = {"api": {"ok": True}}
    state = DashboardState(
        output_dir=tmp_path / "session", dashboard_spec=DASHBOARD_SPEC
    )
    state.workbench = bench
    state.shared_services_ready()
    state.set_next_config({"model_profile": "api", "tools": ["native:finish"]})
    request = {"suite": "univtac", "task": 0, "seed": 2}
    assert bench.pilot_setup() is None
    state.request_task(request)
    first = state.wait_for_task(0)
    state.complete_task(state="succeeded")
    state.request_task(request)
    second = state.wait_for_task(0)
    assert first.output_dir != second.output_dir
    for run in (first, second):
        assert all(run.request[key] == value for key, value in request.items())
        assert run.request["model_profile"] == "api"
        assert run.request["tools"] == ["native:finish"]
        assert "pilot_cell" not in run.request


def test_history_roots_preserve_links_and_read_recorded_instruction(bench, tmp_path):
    import hashlib

    primary = tmp_path / "session/tasks/0001"
    external = tmp_path.parent / f"{tmp_path.name}-history"
    archived = external / "session/tasks/0001"
    other_robot = external / "session/tasks/0002"
    for root in (primary, archived, other_robot):
        root.mkdir(parents=True)
        (root / "dashboard_config.json").write_text(
            json.dumps({"robot": "flexiv" if root == other_robot else "libero"})
        )
    (archived / "states.json").write_text(
        json.dumps(
            {
                "steps": [
                    {"extras": {}},
                    {"extras": {"task_language": "use right plate"}},
                ]
            }
        )
    )
    (archived / "episode.mp4").write_bytes(b"video fixture")
    original_id = hashlib.sha256(b"session/tasks/0001").hexdigest()[:20]
    configured = Workbench(
        {**bench.config, "history_roots": [str(external), str(external), str(tmp_path)]}
    )
    runs = configured.runs()
    assert len(runs) == 2
    old = next(r for r in runs if r["id"] == original_id)
    assert old["instruction"] is None
    new = next(r for r in runs if r["id"] != original_id)
    assert new["instruction"] == "use right plate"
    assert configured.run(new["id"])["instruction"] == "use right plate"
    assert (
        configured.artifact(new["id"], "episode.mp4").read_bytes() == b"video fixture"
    )
    with pytest.raises(ValueError, match="Unknown artifact"):
        configured.artifact(new["id"], "../../outside")
    (archived / "escape.txt").symlink_to(primary / "dashboard_config.json")
    with pytest.raises(ValueError, match="Unknown artifact"):
        configured.artifact(new["id"], "escape.txt")
    (archived / "states.json").write_text("{")
    assert configured.run(new["id"])["instruction"] is None
    assert len(bench.runs()) == 1
    assert configured.root == bench.root


@pytest.mark.parametrize("value", ["/tmp/runs", None, [1], [""]])
def test_history_roots_reject_invalid_paths(bench, value):
    with pytest.raises(ValueError, match="history_roots"):
        Workbench({**bench.config, "history_roots": value})
