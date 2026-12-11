# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Estimate a common tangent of visible recess walls from public optical-Z depth."""

import numpy as np


def estimate(
    depth, intrinsics, face_box, mouth_box, *, protruding=False, with_center=False
):
    depth = np.asarray(depth).squeeze()
    h, w = depth.shape
    inv = np.linalg.inv(intrinsics)

    def points(box):
        r, c, b, e = box
        if not (
            0 <= r < b <= h
            and 0 <= c < e <= w
            and min(b - r, e - c) >= 4
            and (b - r) * (e - c) <= 16384
        ):
            raise ValueError("invalid box")
        yy, xx = np.mgrid[r:b, c:e]
        rays = np.stack((xx, yy, np.ones_like(xx)), axis=-1) @ inv.T
        z = depth[r:b, c:e]
        return rays * z[..., None]

    face = points(face_box).reshape(-1, 3)
    valid = np.isfinite(face).all(axis=1) & (face[:, 2] > 0)
    if valid.mean() < 0.90:
        raise ValueError("missing face depth")
    face = face[valid]
    center = face.mean(axis=0)
    _, sig, basis = np.linalg.svd(face - center, full_matrices=False)
    if sig[1] < 1e-5 or sig[-1] > 0.05 * sig[1]:
        raise ValueError("reference patch is not planar")
    inward = basis[-1] if basis[-1] @ center > 0 else -basis[-1]
    xyz = points(mouth_box)
    distance = (xyz - center) @ inward
    footprint = float(center[2] / min(intrinsics[0, 0], intrinsics[1, 1]))
    gap = -distance if protruding else distance
    inside = np.isfinite(distance) & (gap > 2 * footprint) & (xyz[:, :, 2] > 0)
    # Adjacent differences must stay on the same smooth surface. We also
    # compare opposite triangle normals to exclude depth discontinuities.
    mid = xyz[1:-1, 1:-1]
    vectors = [
        xyz[1:-1, 2:] - mid,
        xyz[2:, 1:-1] - mid,
        xyz[1:-1, :-2] - mid,
        xyz[:-2, 1:-1] - mid,
    ]
    mask = (
        inside[1:-1, 1:-1]
        & inside[1:-1, 2:]
        & inside[2:, 1:-1]
        & inside[1:-1, :-2]
        & inside[:-2, 1:-1]
    )
    normals = []
    for i, v in enumerate(vectors):
        n = np.cross(v, vectors[(i + 1) % 4])
        norm = np.linalg.norm(n, axis=-1)
        mask &= (norm > 1e-12) & (np.linalg.norm(v, axis=-1) < 10 * footprint)
        normals.append(n / np.maximum(norm[..., None], 1e-12))
    mean = np.mean(normals, axis=0)
    mask &= np.linalg.norm(mean, axis=-1) > 0.993
    normals = mean[mask]
    if len(normals) < 24:
        raise ValueError("too few smooth recessed wall pixels")
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    # Different wall patches must constrain the same direction independently.
    axis = np.linalg.svd(normals, full_matrices=False)[2][-1]
    for _ in range(3):
        keep = np.abs(normals @ axis) < np.sin(np.radians(8))
        if keep.mean() < 0.75 or keep.sum() < 24:
            raise ValueError("no common wall tangent")
        _, sig, basis = np.linalg.svd(normals[keep], full_matrices=False)
        axis = basis[-1]
    if sig[1] / sig[0] < 0.18 or sig[2] / sig[1] > 0.18:
        raise ValueError("visible walls do not constrain a unique direction")
    if axis @ inward < 0:
        axis = -axis
    if axis @ inward < 0.25:
        raise ValueError("near grazing; cannot orient into recess")
    quality = {
        "wall_pixels": int(keep.sum()),
        "inlier_fraction": round(float(keep.mean()), 3),
        "p90_tangent_error_deg": round(
            float(
                np.degrees(
                    np.arcsin(
                        np.clip(np.quantile(abs(normals[keep] @ axis), 0.9), 0, 1)
                    )
                )
            ),
            2,
        ),
    }
    if with_center:
        # Project onto the plane perpendicular to the fitted axis, fit the wall
        # circle, then intersect its centerline with the visible reference face.
        pts = mid[mask][keep]
        origin = pts.mean(axis=0)
        uv = (pts - origin) @ basis[:2].T
        matrix = np.column_stack((2 * uv, np.ones(len(uv))))
        beta, _, rank, _ = np.linalg.lstsq(matrix, (uv**2).sum(axis=1), rcond=None)
        radii = np.linalg.norm(uv - beta[:2], axis=1)
        radius = np.mean(radii)
        _, sv, _ = np.linalg.svd(uv - uv.mean(axis=0), full_matrices=False)
        if (
            rank != 3
            or sv[1] < 0.08 * sv[0]
            or radius < 2 * footprint
            or np.quantile(abs(radii - radius), 0.95) > max(footprint, 0.1 * radius)
        ):
            raise ValueError("insufficient round wall support for centerline")
        line = origin + beta[:2] @ basis[:2]
        intersection = line + axis * ((center - line) @ inward / (axis @ inward))
        quality.update(
            face_intersection_camera_m=intersection.tolist(),
            radius_mm=round(float(radius * 1000), 2),
        )
    return axis, quality


def run(frames, params, cached=None):
    if not frames:
        return {"status": "unknown", "reason": "no frame"}
    frame = frames[-1]
    try:
        sensor = frame["cameras"][params["camera"]]
        cal = sensor["calibration"]
        if (
            cal.get("camera_convention") != "ros_optical"
            or sensor.get("depth_units", cal.get("depth_units")) != "m"
        ):
            raise ValueError("requires calibrated optical-Z metres")
        depth = np.asarray(sensor["depth"]).squeeze()
        if depth.shape != (cal["height"], cal["width"]):
            raise ValueError("depth resolution mismatch")
        k = np.asarray(cal["intrinsics"], dtype=float)
        q = np.asarray(cal["quaternion_wxyz"], dtype=float)
        if (
            k.shape != (3, 3)
            or q.shape != (4,)
            or not np.isfinite(k).all()
            or abs(np.linalg.norm(q) - 1) > 1e-3
            or not np.isfinite(q).all()
        ):
            raise ValueError("invalid calibration")
        if cached is None:
            a, quality = estimate(
                depth,
                k,
                params["face_box_rc"],
                params["mouth_box_rc"],
                with_center=True,
            )
        else:
            from track_mouth import rotation

            rot = rotation(cal)
            local_center = rot.T @ (
                np.array(cached["world_center"]) - cal["position_w"]
            )
            a = rot.T @ np.array(cached["world_direction"])
            r, c, b, e = params["face_box_rc"]
            ys, xs = np.mgrid[r:b, c:e]
            z = depth[r:b, c:e]
            rays = np.stack((xs, ys, np.ones_like(xs)), axis=-1) @ np.linalg.inv(k).T
            points = (rays * z[..., None]).reshape(-1, 3)
            points = points[np.isfinite(points).all(axis=1) & (points[:, 2] > 0)]
            if len(points) < 16:
                raise ValueError("missing visible top face")
            center = points.mean(axis=0)
            _, sig, basis = np.linalg.svd(points - center, full_matrices=False)
            distance = abs((local_center - center) @ basis[-1])
            if sig[1] < 1e-5 or sig[2] > 0.05 * sig[1] or distance > 0.002:
                raise ValueError(
                    "previously measured center inconsistent with current face"
                )
            quality = {
                "face_intersection_camera_m": local_center.tolist(),
                "radius_mm": cached["radius_mm"],
                "source": "high-view visible bore; shaft from latest view",
                "face_residual_mm": round(float(1000 * distance), 3),
            }

        w = q[0]
        v = q[1:]

        def world_direction(d):
            return d + 2 * np.cross(v, np.cross(v, d) + w * d)

        world = world_direction(a)
        result = {
            "status": "measured",
            "step": frame["step"],
            "direction_into_recess_world": world.round(5).tolist(),
            **quality,
            "limitation": "Visible wall tangents only. Does not measure insertion, grip, or motion.",
        }
        if "shaft_box_rc" not in params:
            return result
        try:
            shaft, support = estimate(
                depth,
                k,
                params["face_box_rc"],
                params["shaft_box_rc"],
                protruding=True,
                with_center=True,
            )
            state = frame["state"]
            if (
                state.get("pose_frame", frame.get("pose_frame")) != "world"
                or state.get("eef_frame", frame.get("eef_frame")) != "panda_hand"
            ):
                raise ValueError("requires public world panda hand pose")
            current = np.asarray(state["eef_pose_wxyz"], dtype=float)
            origin = np.asarray(cal["position_w"], dtype=float)
            grip = float(state["gripper"])
            if (
                current.shape != (7,)
                or origin.shape != (3,)
                or not np.isfinite(current).all()
                or not np.isfinite(origin).all()
                or not 0 <= grip <= 1
            ):
                raise ValueError("invalid public hand or camera state")
            shaft_world = world_direction(shaft)
            hand_center = origin + world_direction(
                np.array(support["face_intersection_camera_m"])
            )
            target_center = origin + world_direction(
                np.array(quality["face_intersection_camera_m"])
            )
            angle = float(np.arccos(np.clip(shaft_world @ world, -1, 1)))
            unit = np.cross(shaft_world, world)
            unit /= max(np.linalg.norm(unit), 1e-12)
            offset = target_center - hand_center
            if (
                angle > np.radians(65)
                or np.linalg.norm(offset) > 0.03
                or abs(np.linalg.norm(current[3:]) - 1) > 1e-3
            ):
                raise ValueError("too uncertain for local pose proposal")
            # A bounded first arc pivots the visible shaft around the mouth;
            # no actor pose, target label, grasp transform or evaluator input.
            n = max(
                1,
                int(
                    np.ceil(max(angle / np.radians(2), np.linalg.norm(offset) / 0.001))
                ),
            )
            poses = []
            for kstep in range(1, n + 1):
                t = kstep / n
                cw = np.cos(t * angle / 2)
                cv = unit * np.sin(t * angle / 2)
                rel = current[:3] - hand_center
                pos = (
                    hand_center
                    + rel
                    + 2 * np.cross(cv, np.cross(cv, rel) + cw * rel)
                    + t * offset
                )
                qw, qv = current[3], current[4:]
                quat = np.r_[cw * qw - cv @ qv, cw * qv + qw * cv + np.cross(cv, qv)]
                poses.append(
                    np.r_[pos, quat / np.linalg.norm(quat), grip].round(7).tolist()
                )
            result.update(
                shaft_direction_world=shaft_world.round(5).tolist(),
                angle_deg=round(float(np.degrees(angle)), 2),
                face_center_offset_mm=(1000 * offset).round(2).tolist(),
                alignment_poses=poses[:5],
                full_arc_batches=[poses[i : i + 5] for i in range(0, len(poses), 5)],
            )
        except (KeyError, ValueError, IndexError, np.linalg.LinAlgError) as exc:
            result["pose_unavailable"] = str(exc)
        return result
    except (KeyError, ValueError, IndexError, np.linalg.LinAlgError) as exc:
        return {"status": "unknown", "step": frame.get("step"), "reason": str(exc)}
