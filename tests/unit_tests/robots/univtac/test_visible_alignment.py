# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Exercise the optical-frame offset sign and abstention on ambiguous public depth."""

import json
from pathlib import Path

import numpy as np
import pytest

from examples.univtac.tools.visible_alignment import run
from rpent.tools.generated_library import validate_tools


def scene(offset_m):
    yy, xx = np.mgrid[:200, :240]
    rays = np.stack(((xx - 120) / 420, (yy - 100) / 420, np.ones_like(xx)), axis=-1)
    depth = np.full(xx.shape, 0.30)
    depth[np.linalg.norm((0.30 * rays)[:, :, :2], axis=2) < 0.019] = 0.36
    axis = np.array([0.0, np.sin(0.68), -np.cos(0.68)])
    point = np.array([offset_m, 0.0, 0.30])
    rays_perp = rays - (rays @ axis)[:, :, None] * axis
    point_perp = point - (point @ axis) * axis
    a = np.square(rays_perp).sum(axis=2)
    b = -2 * (rays_perp @ point_perp)
    c = point_perp @ point_perp - 0.012**2
    discriminant = b * b - 4 * a * c
    for sign in (-1, 1):
        z = (-b + sign * np.sqrt(np.maximum(discriminant, 0))) / (2 * a)
        along = (rays * z[:, :, None] - point) @ axis
        mask = (
            (discriminant >= 0)
            & (z > 0)
            & (z < depth)
            & (along >= -0.025)
            & (along <= 0.085)
        )
        depth[mask] = z[mask]
    calibration = {
        "camera_convention": "ros_optical",
        "depth_units": "m",
        "height": 200,
        "width": 240,
        "intrinsics": [[420, 0, 120], [0, 420, 100], [0, 0, 1]],
    }
    wrist = {"depth": depth, "calibration": calibration}
    mid = 120 + int(420 * offset_m / 0.28)
    params = {
        "step": 7,
        "face_box_rc": [65, 85, 76, 96],
        "aperture_box_rc": [58, 76, 145, 166],
        "shaft_box_rc": [120, mid - 6, 137, mid + 7],
    }
    return {"step": 7, "cameras": {"wrist": wrist}}, params


@pytest.mark.parametrize("offset_m", [-0.003, 0.0, 0.004])
def test_signed_offset_from_opening_to_shaft(offset_m):
    frame, params = scene(offset_m)
    result = run([frame], params)
    assert result["status"] == "measured"
    assert np.allclose(
        result["lateral_vector_camera_mm"], [1000 * offset_m, 0.0, 0.0], atol=0.7
    )
    assert abs(result["axis_to_face_normal_deg"] - np.degrees(0.68)) < 0.7
    assert result["frame"] == "wrist_ros_optical"
    assert len(json.dumps(result, allow_nan=False)) < 1000


def test_competing_openings_and_absent_frame():
    frame, params = scene(0.004)
    yy, xx = np.mgrid[:200, :240]
    frame["cameras"]["wrist"]["depth"][np.hypot(xx - 182, yy - 100) < 22] = 0.37
    assert (
        run([frame], {**params, "aperture_box_rc": [63, 77, 142, 216]})["status"]
        == "unknown"
    )
    assert run([frame], {**params, "step": 6})["status"] == "unknown"


def test_declaration_matches_generated_tool_contract():
    folder = Path(__file__).resolve().parents[4] / "examples/univtac/tools"
    declaration = json.loads((folder / "visible_alignment.json").read_text())
    validate_tools(
        [{**declaration, "source": (folder / "visible_alignment.py").read_text()}]
    )


def test_world_centering_target_preserves_hand_and_gripper():
    from robots.univtac.contact_control import tube_target

    frame, params = scene(0.004)
    frame["state"] = {
        "pose_frame": "world",
        "eef_frame": "panda_hand",
        "position_units": "m",
        "gripper_units": "normalized_0_1",
        "eef_pose_wxyz": [0.2, 0.1, 0.3, 1, 0, 0, 0],
        "gripper": 0.4,
    }
    assert tube_target(frame, params)["status"] == "unknown"
    frame["cameras"]["wrist"]["calibration"]["quaternion_wxyz"] = [
        2**-0.5,
        0,
        0,
        2**-0.5,
    ]
    result = tube_target(frame, params)
    assert result["poses"][0] == pytest.approx(
        [0.2, 0.096, 0.3, 1, 0, 0, 0, 0.4], abs=0.0007
    )
