# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Exercise the geometry and heading conversion used in the fixed-seed study."""

from pathlib import Path

import numpy as np
import pytest

EXAMPLE = Path(__file__).resolve().parents[4] / "examples/univtac/fixed_seeds"


def synthetic(theta):
    yy, xx = np.mgrid[:130, :150]
    k = np.array([[300.0, 0, 75], [0, 300.0, 65], [0, 0, 1.0]])
    rays = np.stack((xx, yy, np.ones_like(xx)), axis=-1) @ np.linalg.inv(k).T
    axis = np.array([np.sin(np.radians(theta)), 0, np.cos(np.radians(theta))])
    origin = np.array([0, 0, 0.25])
    radius = 0.018
    flatten = np.eye(3) - np.outer(axis, axis)
    projected = rays @ flatten
    o = origin @ flatten
    a = (projected**2).sum(axis=-1)
    b = -2 * (projected @ o)
    c = o @ o - radius**2
    delta = b * b - 4 * a * c
    enter = ((rays * origin[2] - origin) @ flatten) ** 2
    mask = (enter.sum(axis=-1) < radius**2) & (delta >= 0)
    depth = np.full(xx.shape, origin[2])
    np.divide(
        -b + np.sqrt(np.maximum(0, delta)), 2 * a, out=depth, where=mask & (a > 1e-12)
    )
    return depth, k, axis


@pytest.mark.parametrize("tilt", [-39, -22, 18, 35])
def test_bore_axis_from_depth(tilt, monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLE))
    from bore_cached import estimate

    depth, intrinsics, expected = synthetic(tilt)
    measured, _ = estimate(depth, intrinsics, [20, 20, 34, 42], [35, 43, 97, 108])
    error = np.degrees(np.arccos(np.clip(measured @ expected, -1, 1)))
    assert error < 2
    with pytest.raises(ValueError):
        estimate(
            np.full_like(depth, 0.25), intrinsics, [20, 20, 34, 42], [35, 43, 97, 108]
        )


@pytest.mark.parametrize("yaw_deg", [-115, -47, 25])
def test_heading_example_preserves_positions_and_opening(yaw_deg, monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLE))
    from key_example import targets_for
    from scene_heading import REFERENCE, scene_targets, yaw
    from scipy.spatial.transform import Rotation

    q = Rotation.from_euler("z", yaw_deg, degrees=True).as_quat()
    state = {"eef_pose_wxyz": [0.5, 0.01, 0.33, q[3], *q[:3]], "gripper": 0.14}
    original = np.asarray(targets_for(state))
    goals = np.asarray(scene_targets(state, original))
    np.testing.assert_allclose(goals[:, [0, 1, 2, 7]], original[:, [0, 1, 2, 7]])
    assert len(goals) == 11
    assert np.degrees(yaw(goals[REFERENCE["target_index"]])) == pytest.approx(
        REFERENCE["world_yaw_deg"], abs=0.0001
    )
