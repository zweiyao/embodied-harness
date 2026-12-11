# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Optional task-specific action; every low-level command uses the original RPent tools."""

import time
import uuid

from selection import axis

from robots.univtac import toolkit
from rpent.tools import ToolResult, tool


class BoreToolkit(toolkit.UniVTACToolkit):
    def get_env_state(self, *, command, result, elapsed_s):
        if command.get("action") == "insert_along_visible_bore":
            return ToolResult(data=result)
        return super().get_env_state(
            command=command, result=result, elapsed_s=elapsed_s
        )

    def _skill_move(self, poses):
        self.raise_if_cancelled()
        call_id = uuid.uuid4().hex
        tag = {
            "call_id": call_id,
            "name": "move_eef",
            "parent_tool": "insert_along_visible_bore",
        }
        self.journal.append("tool_request", {**tag, "arguments": {"poses": poses}})
        start = time.monotonic()
        # Same primitive used inside the upstream probe_insertion. The outer
        # action already holds the toolkit's exclusive scheduler operation.
        native = self.move_eef(poses=poses)
        if native.is_error and not self._pending:
            observed = native
        else:
            observed = self.get_env_state(
                command={"action": "move_eef", "poses": poses},
                result=native.to_dict(),
                elapsed_s=time.monotonic() - start,
            )
            if native.is_error:
                observed.data["error"] = native.data.get(
                    "error", "native motion failed"
                )
            self._publish_step(self.state.latest_record())
        self.journal.append(
            "tool_response",
            {
                **tag,
                "result": observed.data,
                "images": [],
                "elapsed_s": time.monotonic() - start,
            },
        )
        return observed

    @tool
    def insert_along_visible_bore(
        self, face_box_rc: list[int], mouth_box_rc: list[int], shaft_box_rc: list[int]
    ) -> ToolResult:
        """Physically align and insert the grasped shaft into the visible inclined bore. Supply wrist-image regions [top,left,bottom_exclusive,right_exclusive] for a flat patch of the top face, the whole mouth, and the visible held shaft. Uses current calibrated depth. If both geometries fit, this executes the entire rotation about the mouth, then advances in 2 mm increments, stopping on environment termination, rejection or after 35 increments. Unknown geometry executes nothing. This skill moves the robot; call when ready to insert."""
        args = {
            "camera": "wrist",
            "face_box_rc": face_box_rc,
            "mouth_box_rc": mouth_box_rc,
            "shaft_box_rc": shaft_box_rc,
        }
        measurement = self._generated(axis(), **args).data
        return self._insert(args, measurement, 0)

    def _insert(self, args, measurement, preparation):
        self.journal.append(
            "skill_sensor_measurement",
            {
                "parent_tool": "insert_along_visible_bore",
                "name": "sensor_visible_bore_alignment",
                "arguments": args,
                "result": measurement,
            },
        )
        if not measurement.get("full_arc_batches"):
            return ToolResult(
                data={
                    "status": "unknown",
                    "executed": preparation,
                    "reason": measurement.get(
                        "pose_unavailable",
                        measurement.get(
                            "reason", measurement.get("error", "no alignment path")
                        ),
                    ),
                }
            )
        accepted = preparation
        hand = None

        def move(poses):
            nonlocal accepted, hand
            result = self._skill_move(poses)
            receipt = result.data.get("control_result") or {}
            commands = receipt.get("commands") or []
            accepted += sum(c.get("exec_success") is True for c in commands)
            hand = (result.data.get("state") or {}).get("eef_pose_wxyz")
            return (
                not result.is_error
                and not self._environment_stopped
                and hand is not None
                and len(commands) == len(poses)
                and all(c.get("exec_success") is True for c in commands)
            )

        def report(phase):
            return ToolResult(
                data={
                    "phase": phase,
                    "executed": accepted,
                    "environment_ended": self._environment_stopped,
                    "initial_angle_deg": measurement["angle_deg"],
                    "hand": hand,
                }
            )

        for poses in measurement["full_arc_batches"]:
            if not move(poses):
                return report("alignment stopped")
        direction = measurement["direction_into_recess_world"]
        for _ in range(35):
            frame = self._frame()
            grip = float(frame["state"]["gripper"])
            pose = (
                [hand[i] + 0.002 * direction[i] for i in range(3)]
                + list(hand[3:])
                + [grip]
            )
            if not move([pose]):
                return report("advance stopped")
        return report("advance limit reached")


def install(toolkit_class=BoreToolkit):
    toolkit.UniVTACToolkit = toolkit_class
    parent = toolkit.native_catalog

    def catalog(**kwargs):
        rows = parent(**kwargs)
        for item in rows:
            if item["name"] == "insert_along_visible_bore":
                item.update(
                    category="control",
                    contract="Optional visible-depth alignment and guarded native EEF sequence.",
                )
        return rows

    toolkit.native_catalog = catalog
