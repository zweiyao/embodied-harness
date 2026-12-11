# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Height-aware variant of the visible-depth insertion tool."""

import numpy as np
from bore_cached import run as measure_depth
from bore_skill import BoreToolkit
from selection import axis
from track_mouth import rotation

from rpent.tools import ToolResult, tool


class HeightToolkit(BoreToolkit):
    @tool
    def insert_along_visible_bore(
        self, face_box_rc: list[int], mouth_box_rc: list[int], shaft_box_rc: list[int]
    ) -> ToolResult:
        """Physically align and insert the grasped shaft into the visible inclined bore. Supply wrist-image regions [top,left,bottom_exclusive,right_exclusive] for a flat patch of the top face, the whole mouth, and the visible held shaft. Uses current calibrated depth. If the hand is raised more than 5 mm above its opening height, this measures the visible mouth before lowering in 5 mm steps, then refits the shaft. If the geometries fit, this executes the entire rotation about the mouth, then advances in 2 mm increments, stopping on environment termination, rejection or after 35 increments. An uncertain initial mouth prevents descent; an uncertain shaft after descent prevents rotation. This skill moves the robot; call when ready to insert."""
        args = {
            "camera": "wrist",
            "face_box_rc": face_box_rc,
            "mouth_box_rc": mouth_box_rc,
            "shaft_box_rc": shaft_box_rc,
        }
        high = self._frame()
        opening_height = float(self.state.get(0).state["eef_pose_wxyz"][2])
        pose = np.asarray(high["state"]["eef_pose_wxyz"], dtype=float)
        rise = float(pose[2] - opening_height)
        preparation = 0
        if rise <= 0.005:
            measurement = self._generated(axis(), **args).data
        else:
            mouth = measure_depth(
                [high], {k: v for k, v in args.items() if k != "shaft_box_rc"}
            )
            if mouth.get("status") != "measured":
                return ToolResult(
                    data={
                        "status": "unknown",
                        "executed": 0,
                        "reason": mouth.get("reason"),
                    }
                )
            cal = high["cameras"]["wrist"]["calibration"]
            cached = {
                "world_center": (
                    np.asarray(cal["position_w"])
                    + rotation(cal) @ mouth["face_intersection_camera_m"]
                ).tolist(),
                "world_direction": mouth["direction_into_recess_world"],
                "radius_mm": mouth["radius_mm"],
            }
            self.journal.append(
                "skill_height_preparation",
                {
                    "rise_m": rise,
                    "start_z_m": opening_height,
                    "step": high["step"],
                    "boxes": args,
                    "cached": cached,
                },
            )
            count = int(np.ceil(rise / 0.005))
            for i in range(1, count + 1):
                target = [*pose.tolist(), float(high["state"]["gripper"])]
                target[2] = float(pose[2] - i * rise / count)
                response = self._skill_move([target])
                received = (response.data.get("control_result") or {}).get(
                    "commands"
                ) or []
                accepted = (
                    len(received) == 1 and received[0].get("exec_success") is True
                )
                preparation += int(accepted)
                if not accepted or response.is_error or self._environment_stopped:
                    return ToolResult(
                        data={
                            "phase": "descent stopped",
                            "executed": preparation,
                            "environment_ended": self._environment_stopped,
                        }
                    )
            measurement = measure_depth([self._frame()], args, cached=cached)
        return self._insert(args, measurement, preparation)
