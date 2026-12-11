# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Subdivide a public hand target while preserving position, orientation and opening."""

import math

import numpy as np
from scipy.spatial.transform import Rotation, Slerp


def waypoint_path(hand, goal):
    hand, goal = np.asarray(hand, dtype=float), np.asarray(goal, dtype=float)
    rotations = Rotation.from_quat(np.asarray([hand[3:7], goal[3:7]])[:, [1, 2, 3, 0]])
    distance = np.linalg.norm(goal[:3] - hand[:3])
    angle = (rotations[0].inv() * rotations[1]).magnitude()
    count = max(1, math.ceil(distance / 0.001), math.ceil(angle / math.radians(2)))
    times = np.arange(1, count + 1) / count
    quats = Slerp([0, 1], rotations)(times).as_quat()[:, [3, 0, 1, 2]]
    points = [
        np.r_[hand[:3] + t * (goal[:3] - hand[:3]), q, goal[7]].tolist()
        for t, q in zip(times, quats)
    ]
    points[-1] = goal.tolist()
    return points
