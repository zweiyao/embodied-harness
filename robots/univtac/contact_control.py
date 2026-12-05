# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Public-sensor preflight for the UniVTAC contact-control experiment."""

import numpy as np

from robots.univtac import tactile_footprint, visible_alignment
from robots.univtac._panda.transforms import rotation_matrix
from robots.univtac.control import validate_command


def tube_target(frame, regions):
    measurement = visible_alignment.run([frame], regions)
    if measurement["status"] != "measured":
        return measurement
    cal = frame["cameras"]["wrist"]["calibration"]
    q = np.asarray(cal.get("quaternion_wxyz"), dtype=float)
    state = frame.get("state", {})
    if (
        q.shape != (4,)
        or not np.isclose(np.linalg.norm(q), 1, atol=1e-3)
        or state.get("pose_frame") != "world"
        or state.get("eef_frame") != "panda_hand"
        or state.get("position_units") != "m"
        or state.get("gripper_units") != "normalized_0_1"
    ):
        return {
            "status": "unknown",
            "step": frame["step"],
            "reason": "missing or invalid frame contract",
        }
    target = validate_command([*state["eef_pose_wxyz"], state["gripper"]])
    vector = rotation_matrix(q) @ measurement["lateral_vector_camera_mm"]
    target[:3] -= vector / 1000
    return {
        **measurement,
        "lateral_vector_world_mm": vector.tolist(),
        "poses": [target.tolist()],
    }


def outward_pull(hand_pose, target):
    local = rotation_matrix(hand_pose[3:7]).T @ (target[:3] - hand_pose[:3])
    return -local[2] > max(1e-4, np.linalg.norm(local[:2]))


def key_preflight(reference, current):
    measured = tactile_footprint.compare(reference, current)["fingers"]
    if any(f["status"] != "measured" for f in measured.values()):
        return {
            "error": "Outward pull withheld: bilateral optical support is unknown.",
            "fingers": measured,
        }
    if all(f["area_ratio_across_cutoffs"][1] < 0.8 for f in measured.values()):
        return {
            "error": "Outward pull withheld: both optical footprints shrank across all cutoffs. Reassess contact before extraction.",
            "fingers": measured,
        }
    return None


def check_selection(selected, task):
    required = {
        "insert_tube": "plan_tube_centering",
        "pull_out_key": "compare_tactile_footprint",
    }
    if task not in required:
        raise ValueError("Contact control supports insert_tube and pull_out_key only")
    native = {tool["name"] for tool in selected if tool["origin"] == "native"}
    if not {"move_eef", required[task]} <= native:
        raise ValueError(
            f"Contact control requires native move_eef and {required[task]}"
        )
