# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Offer an observed-grasp-relative motion example at the first observation."""

import json
from pathlib import Path

import numpy as np
from key_smooth import install
from scene_heading import scene_targets
from scipy.spatial.transform import Rotation

HERE = Path(__file__).resolve().parent
RELATIVE = json.loads((HERE / "key-relative-example.json").read_bytes())[
    "relative_targets"
]


def targets_for(state):
    hand = np.asarray(state["eef_pose_wxyz"])
    anchor = Rotation.from_quat(hand[[4, 5, 6, 3]])
    targets = []
    for relative in RELATIVE:
        xyz = hand[:3] + anchor.apply(relative["local_xyz"])
        q = np.asarray(relative["local_quat_wxyz"])
        orientation = (anchor * Rotation.from_quat(q[[1, 2, 3, 0]])).as_quat()
        grip = np.clip(state["gripper"] + relative["opening_delta"], 0.0, 1.0)
        targets.append(
            np.round(np.r_[xyz, orientation[[3, 0, 1, 2]], grip], 7).tolist()
        )
    return targets


def install_example(use_table_heading):
    from robots.univtac import toolkit

    init = toolkit.UniVTACToolkit.__init__
    observation = toolkit.UniVTACToolkit._observation_result

    def initialize(self, **kwargs):
        init(self, **kwargs)
        install(self)

    def with_example(self, step):
        result = observation(self, step)
        if step == 0:
            poses = targets_for(result.data["state"])
            if use_table_heading:
                poses = scene_targets(result.data["state"], poses)
            example = {
                "description": (
                    "A prior grasp used this turn-then-pull motion. These move_eef targets are already "
                    + (
                        "anchored at the measured grasp; the suggested final turn heading is in the demonstration table frame. You may try the chunks "
                        if use_table_heading
                        else "transformed to the current initial hand pose and opening. You may try the chunks "
                    )
                    + "in order, inspecting feedback between them, or adapt them if contact changes. "
                    "Different locks and starting orientations may require a different turn."
                ),
                "turn_chunks": [poses[:5], poses[5:9]],
                "outward_chunks": [[p] for p in poses[9:]],
            }
            result.data = {"key_motion_example": example, **result.data}
        return result

    toolkit.UniVTACToolkit.__init__ = initialize
    toolkit.UniVTACToolkit._observation_result = with_example
