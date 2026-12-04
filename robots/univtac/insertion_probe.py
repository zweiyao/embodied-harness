# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""One bounded insertion diagnostic using public RGB-D, hand pose and optical touch."""

import numpy as np

from robots.univtac import contact_control, tactile_footprint, visible_alignment
from robots.univtac._panda.transforms import rotation_matrix

PROBE_M = 0.004


def _camera(cam):
    cal = cam["calibration"]
    depth = np.asarray(cam["depth"], dtype=float).squeeze()
    if (
        cal["camera_convention"] != "ros_optical"
        or cal["depth_units"] != "m"
        or depth.shape != (cal["height"], cal["width"])
    ):
        raise ValueError("incompatible optical depth")
    q = np.asarray(cal["quaternion_wxyz"])
    if q.shape != (4,) or not np.isclose(np.linalg.norm(q), 1, atol=1e-3):
        raise ValueError("invalid camera rotation")
    return (
        depth,
        np.linalg.inv(cal["intrinsics"]),
        rotation_matrix(q),
        np.asarray(cal["position_w"]),
    )


def prepare(reference, before, boxes):
    """Use the visible mouth plane, shaft fit and current touch before moving."""
    region = dict(
        zip(("face_box_rc", "aperture_box_rc", "shaft_box_rc"), boxes, strict=True)
    )
    fit = contact_control.tube_target(before, {"step": before["step"], **region})
    if fit["status"] != "measured":
        raise ValueError(fit["reason"])
    if (
        fit["axis_to_face_normal_deg"] > 6
        or np.linalg.norm(fit["lateral_vector_world_mm"]) > 3
    ):
        raise ValueError("visible shaft is not sufficiently centered and aligned")
    contact = contact_control.key_preflight(reference, before)
    if contact is not None:
        raise ValueError("bilateral optical support is unavailable or has decreased")
    d, inv, rot, pos = _camera(before["cameras"]["wrist"])
    face = visible_alignment._points(d, boxes[0], inv)[2]
    normal, _, _ = visible_alignment._plane(face)
    shaft = visible_alignment._points(d, boxes[2], inv)[2]
    mid, axis, _, span = visible_alignment._shaft(
        d, boxes[2], inv, min(1 / inv[0, 0], 1 / inv[1, 1])
    )
    radius = np.median(np.linalg.norm(np.cross(shaft - mid, axis), axis=-1))
    inward = -rot @ normal
    pose = np.array([*before["state"]["eef_pose_wxyz"], before["state"]["gripper"]])
    pose[:3] += PROBE_M * inward
    return pose.tolist(), (
        inward,
        rot @ mid + pos,
        rot @ axis,
        radius,
        span,
        rot @ np.median(face.reshape(-1, 3), axis=0) + pos,
    )


def _landmarks(cam, geometry):
    import cv2

    inward, mid, axis, radius, span, face = geometry
    d, inv, rot, pos = _camera(cam)
    rgb = np.asarray(cam["rgb"], dtype=np.uint8)[:, :, :3]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    v, u = np.indices(d.shape)
    d = np.where(np.isfinite(d) & (d > 0), d, np.nan)
    xyz = (np.stack((u, v, np.ones_like(v)), axis=-1) @ inv.T) * d[:, :, None]
    world = xyz @ rot.T + pos
    axial = (world - mid) @ axis
    radial = np.linalg.norm(np.cross(world - mid, axis), axis=-1)
    tube = (abs(radial - radius) < 0.002) & (abs(axial) < span / 2 + 0.020)
    fixture = (
        (abs((world - face) @ inward) < 0.002)
        & (np.linalg.norm(world - face, axis=-1) < 0.05)
        & ~tube
    )
    masks = [
        cv2.erode(m.astype(np.uint8), np.ones((3, 3), np.uint8))
        for m in (tube, fixture)
    ]
    return gray, world, masks


def _displacement(a, b, index):
    """Track interior features in both directions on the same measured surface."""
    import cv2

    im0, cloud0, m0 = a
    im1, cloud1, m1 = b
    pts = cv2.goodFeaturesToTrack(im0, 24, 0.03, 2, mask=m0[index])
    if pts is None or len(pts) < 3:
        raise ValueError("insufficient distinct surface landmarks")
    opts = {"winSize": (7, 7), "maxLevel": 1}
    nxt, ok, _ = cv2.calcOpticalFlowPyrLK(im0, im1, pts, None, **opts)
    back, ok2, _ = cv2.calcOpticalFlowPyrLK(im1, im0, nxt, None, **opts)
    valid = (
        (ok.ravel() > 0)
        & (ok2.ravel() > 0)
        & (np.linalg.norm((back - pts)[:, 0], axis=1) < 0.4)
    )
    shifts = []
    for old, new in zip(pts[valid, 0], nxt[valid, 0], strict=True):
        x, y = np.rint(old).astype(int)
        u, v = np.rint(new).astype(int)
        if 0 <= v < im1.shape[0] and 0 <= u < im1.shape[1] and m1[index][v, u]:
            shifts.append(cloud1[v, u] - cloud0[y, x])
    if len(shifts) < 3:
        raise ValueError("surface tracking inconsistent across views in time")
    delta = np.median(shifts, axis=0)
    scatter = np.median(np.linalg.norm(shifts - delta, axis=1))
    if scatter > 0.0015:
        raise ValueError("inconsistent landmark motion")
    return delta, scatter


def feedback(before, after, geometry):
    inward = geometry[0]
    hand = (
        np.asarray(after["state"]["eef_pose_wxyz"][:3])
        - before["state"]["eef_pose_wxyz"][:3]
    )
    touch = tactile_footprint.compare(before, after)["fingers"]
    result = {
        "status": "unknown",
        "hand_axial_mm": float(1000 * (hand @ inward)),
        "fingers": {
            k: {"status": v["status"], "area_ratio": v.get("area_ratio")}
            for k, v in touch.items()
        },
    }
    if all(
        v.get("status") == "measured" and v["area_ratio_across_cutoffs"][1] < 0.8
        for v in touch.values()
    ):
        result.update(
            status="stalled_or_slipping", reason="bilateral optical support decreased"
        )
        return result
    try:
        a, b = (_landmarks(f["cameras"]["head"], geometry) for f in (before, after))
        tube, st = _displacement(a, b, 0)
        fixture, sf = _displacement(a, b, 1)
        relative = tube - fixture
        axial = float(relative @ inward)
        result["tube_relative_axial_mm"] = 1000 * axial
        if any(v["status"] != "measured" for v in touch.values()):
            result["reason"] = "unmeasured bilateral touch"
        elif (
            all(v["area_ratio_across_cutoffs"][1] < 0.8 for v in touch.values())
            or np.linalg.norm(relative - axial * inward) > 0.002
        ):
            result["status"] = "stalled_or_slipping"
        elif axial > max(0.002, 3 * (st + sf)):
            result["status"] = "advanced"
        elif hand @ inward > 0.002 and abs(axial) < 0.001:
            result["status"] = "stalled_or_slipping"
        else:
            result["reason"] = "relative advance within measurement uncertainty"
    except (KeyError, ValueError, np.linalg.LinAlgError) as e:
        result["reason"] = str(e)
    return result
