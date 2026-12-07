# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Retarget only the turn heading of the grasp-relative example."""

import json
import math
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation

REFERENCE = json.loads(
    Path(__file__).with_name("key-heading-reference.json").read_bytes()
)


def yaw(pose):
    w, x, y, z = pose[3:7]
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def scene_targets(state, poses):
    initial = yaw(state["eef_pose_wxyz"])
    headings = np.unwrap([initial] + [yaw(p) for p in poses])[1:]
    span = headings[REFERENCE["target_index"]] - initial
    if abs(span) < 1e-6:
        return poses
    desired = math.radians(REFERENCE["world_yaw_deg"]) - initial
    desired = math.atan2(math.sin(desired), math.cos(desired))
    adjusted = []
    for p, angle in zip(poses, headings):
        phase = np.clip((angle - initial) / span, 0, 1)
        change = Rotation.from_rotvec([0, 0, phase * (desired - span)])
        q = (change * Rotation.from_quat(np.asarray(p)[[4, 5, 6, 3]])).as_quat()
        adjusted.append([*p[:3], *np.round(q[[3, 0, 1, 2]], 7).tolist(), p[7]])
    return adjusted
