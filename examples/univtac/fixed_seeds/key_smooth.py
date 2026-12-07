# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Execute model-selected world-frame hand goals through the native UniVTAC controller."""

import numpy as np
from contact_path import waypoint_path

from robots.univtac.control import CHUNK_LIMIT, COMMAND_LIMIT, validate_command


def install(kit):
    original = kit.env.chunk_step

    def chunk(actions, *, return_all_frames=False):
        if (
            not isinstance(actions, (tuple, list))
            or not 1 <= len(actions) <= CHUNK_LIMIT
        ):
            return original(actions, return_all_frames=return_all_frames)
        goals = [validate_command(a) for a in actions]
        hand = np.asarray(kit.state.get(-1).state["eef_pose_wxyz"])
        frames, receipts = [], []
        for goal in goals:
            if np.linalg.norm(goal[:3] - hand[:3]) > COMMAND_LIMIT * 0.001:
                # Keep the original controller's response to out-of-range targets.
                path = [goal.tolist()]
            else:
                path = waypoint_path(hand, goal)
            native = []
            for i in range(0, len(path), CHUNK_LIMIT):
                obs, reward, done, truncated, info = original(
                    path[i : i + CHUNK_LIMIT], return_all_frames=False
                )
                native.extend(info["commands"])
                if done or truncated or not native[-1]["exec_success"]:
                    break
            hand = np.asarray(obs["state"]["eef_pose_wxyz"])
            complete = len(native) == len(path) and all(
                c["exec_success"] for c in native
            )
            receipt = dict(
                native[-1],
                exec_success=complete,
                planned_substeps=len(path),
                native_action_delta=sum(c["native_action_delta"] for c in native),
                physics_step_delta=sum(c["physics_step_delta"] for c in native),
            )
            kit.journal.append(
                "contact_path_target",
                {
                    "goal": goal.tolist(),
                    "actual_hand": hand.tolist(),
                    "planned_count": len(path),
                    "native_receipts": native,
                },
            )
            frames.append(obs)
            receipts.append(receipt)
            if not complete or done or truncated:
                break
        return (
            frames if return_all_frames else frames[-1],
            reward,
            done,
            truncated,
            {
                "commands": receipts,
                "executed_commands": sum(r["native_action_delta"] for r in receipts),
            },
        )

    kit.env.chunk_step = chunk
