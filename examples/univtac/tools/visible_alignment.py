# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Measure the visible relationship between a round shaft and an aperture in optical coordinates."""

import numpy as np


def _points(depth, box, inv):
    top, left, bottom, right = box
    yy, xx = np.mgrid[top:bottom, left:right]
    rays = np.stack((xx, yy, np.ones_like(xx)), axis=-1) @ inv.T
    z = depth[top:bottom, left:right]
    return rays, z, rays * z[:, :, None]


def _plane(points):
    valid = np.isfinite(points).all(axis=-1) & (points[:, :, 2] > 0)
    if valid.mean() < 0.8:
        raise ValueError("insufficient face depth")
    samples = points[valid]
    center = samples.mean(axis=0)
    _, values, basis = np.linalg.svd(samples - center, full_matrices=False)
    normal = basis[-1]
    rms = float(np.sqrt(np.mean(((samples - center) @ normal) ** 2)))
    if values[1] < 1e-5 or values[2] > 0.1 * values[1] or rms > 0.002:
        raise ValueError("face patch does not support a plane")
    h, w = valid.shape
    angles = []
    for ii in (slice(None, h // 2), slice(h // 2, None)):
        for jj in (slice(None, w // 2), slice(w // 2, None)):
            p = points[ii, jj][valid[ii, jj]]
            if len(p) >= 4:
                _, sv, axes = np.linalg.svd(p - p.mean(axis=0), full_matrices=False)
                if sv[1] > 1e-5:
                    angles.append(
                        np.degrees(np.arccos(np.clip(abs(axes[-1] @ normal), 0, 1)))
                    )
    if len(angles) < 3 or max(angles) > 10:
        raise ValueError("inconsistent local face normals")
    if normal @ center > 0:
        normal = -normal
    return normal, float(center @ normal), rms


def _circle(points):
    mean = points.mean(axis=0)
    points = points - mean
    design = np.c_[2 * points, np.ones(len(points))]
    x, _, rank, _ = np.linalg.lstsq(design, (points**2).sum(axis=1), rcond=None)
    if rank < 3:
        raise ValueError("degenerate circle support")
    radii = np.linalg.norm(points - x[:2], axis=1)
    return mean + x[:2], float(radii.mean()), radii - radii.mean()


def _rim(depth, box, inv, focal, plane):
    normal, distance, rms_face = plane
    rays, z, points = _points(depth, box, inv)
    incidence = rays @ normal
    if np.any(np.abs(incidence) < 1e-6):
        raise ValueError("grazing plane intersection")
    plane_z = distance / incidence
    footprint = float(np.median(plane_z) / focal)
    if footprint <= 0:
        raise ValueError("face behind camera")
    tolerance = max(footprint, 3 * rms_face)
    gap = (z - plane_z) * np.abs(incidence)
    finite = np.isfinite(z) & (z > 0)
    face = finite & (abs(gap) <= tolerance)
    recess = finite & (gap > 2 * tolerance)
    tangent = np.cross(
        points[:-1, 1:] - points[:-1, :-1], points[1:, :-1] - points[:-1, :-1]
    )
    quads = face[:-1, :-1] & face[1:, :-1] & face[:-1, 1:] & face[1:, 1:]
    quads &= abs(tangent @ normal) > np.cos(np.radians(12)) * np.linalg.norm(
        tangent, axis=2
    )
    supported = np.zeros_like(face)
    for i in (0, 1):
        for j in (0, 1):
            supported[i : i + quads.shape[0], j : j + quads.shape[1]] |= quads
    face &= supported
    edges = []
    for axis in (0, 1):
        a, b = (
            ((slice(None, -1), slice(None)), (slice(1, None), slice(None)))
            if axis == 0
            else ((slice(None), slice(None, -1)), (slice(None), slice(1, None)))
        )
        y, x = np.where((face[a] & recess[b]) | (recess[a] & face[b]))
        edges.extend(
            zip(x + box[1] + 0.5 * (axis == 1), y + box[0] + 0.5 * (axis == 0))
        )
    if len(edges) < 9:
        raise ValueError("insufficient visible face-to-recess edge")
    ray = np.c_[np.asarray(edges), np.ones(len(edges))] @ inv.T
    pts = ray * (distance / (ray @ normal))[:, None]
    anchor = pts.mean(axis=0)
    _, _, basis = np.linalg.svd(pts - anchor, full_matrices=False)
    flat = (pts - anchor) @ basis[:2].T
    center, _, residual = _circle(flat)
    angles = np.mod(np.arctan2(*(flat - center).T[::-1]), 2 * np.pi)
    ordered = np.sort(angles)
    arc = float(
        360 - np.degrees(np.max(np.diff(np.r_[ordered, ordered[0] + 2 * np.pi])))
    )
    sectors = (angles * (8 / (2 * np.pi))).astype(int)
    shifts = []
    for s in np.unique(sectors):
        kept = flat[sectors != s]
        if len(kept) >= 5:
            shifts.append(np.linalg.norm(_circle(kept)[0] - center))
    rmse = float(np.sqrt(np.mean(residual * residual)))
    if (
        arc < 90
        or len(shifts) < 3
        or rmse > 1.5 * footprint
        or max(shifts) > 3 * footprint
    ):
        raise ValueError("incomplete or competing aperture edges")
    return anchor + center @ basis[:2], footprint, len(edges), rmse, arc


def _shaft(depth, box, inv, focal):
    _, z, p = _points(depth, box, inv)
    if not np.isfinite(z).all() or z.min() <= 0:
        raise ValueError("missing shaft depth")
    normals = np.cross(p[1:-1, 2:] - p[1:-1, :-2], p[2:, 1:-1] - p[:-2, 1:-1]).reshape(
        -1, 3
    )
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-15)
    _, s, axes = np.linalg.svd(normals, full_matrices=False)
    if s[1] < 0.07 * s[0] or s[1] < 1e-9 or s[2] > 0.15 * s[1]:
        raise ValueError("patch normals do not support a cylinder axis")
    pts = p[1:-1, 1:-1].reshape(-1, 3)
    anchor = pts.mean(axis=0)
    center, radius, residual = _circle((pts - anchor) @ axes[:2].T)
    pixel = np.median(z) / focal
    rmse = float(np.sqrt(np.mean(residual * residual)))
    span = float(np.ptp((pts - anchor) @ axes[-1]))
    if rmse > pixel or radius <= 2 * pixel or span < 5 * pixel:
        raise ValueError("insufficient cylindrical support")
    return anchor + center @ axes[:2], axes[-1], rmse, span


def _measure(depth, boxes, inv, focal):
    plane = _plane(_points(depth, boxes[0], inv)[2])
    normal, distance, face_error = plane
    center, pixel, count, rim_error, arc = _rim(depth, boxes[1], inv, focal, plane)
    point, axis, shaft_error, span = _shaft(depth, boxes[2], inv, focal)
    cosine = axis @ normal
    if abs(cosine) < 0.3:
        raise ValueError("shaft nearly parallel to face")
    intersection = point + axis * ((distance - point @ normal) / cosine)
    quality = {
        "shaft_span_mm": 1000 * span,
        "edge_points": count,
        "visible_arc_deg": round(arc, 2),
        "face_rms_mm": 1000 * face_error,
        "edge_rms_mm": 1000 * rim_error,
        "shaft_rms_mm": 1000 * shaft_error,
    }
    return (
        (intersection - center) * 1000,
        float(np.degrees(np.arccos(np.clip(abs(cosine), 0, 1)))),
        pixel * 1000,
        quality,
    )


def run(frames, params):
    step = params.get("step")
    frame = next((f for f in frames if f["step"] == step), None)
    result = {"status": "unknown", "step": step, "frame": "wrist_ros_optical"}
    if frame is None:
        return {**result, "reason": "step outside supplied sensor frames"}
    cam = frame.get("cameras", {}).get("wrist", {})
    cal = cam.get("calibration", {})
    if (
        cal.get("camera_convention") != "ros_optical"
        or cam.get("depth_units", cal.get("depth_units")) != "m"
    ):
        return {**result, "reason": "requires native optical-Z depth in metres"}
    try:
        depth = np.asarray(cam["depth"], dtype=float).squeeze()
        h, w = depth.shape
        k = np.asarray(cal["intrinsics"], dtype=float)
        if (
            (h, w) != (cal.get("height"), cal.get("width"))
            or k.shape != (3, 3)
            or not np.isfinite(k).all()
            or min(k[0, 0], k[1, 1]) <= 0
            or not np.allclose(k[2], [0, 0, 1])
        ):
            raise ValueError("invalid depth calibration")
        inv = np.linalg.inv(k)
        boxes = [
            params[key] for key in ("face_box_rc", "aperture_box_rc", "shaft_box_rc")
        ]
        shifted = []
        for i, box in enumerate(boxes):
            if len(box) != 4 or any(type(v) is not int for v in box):
                raise ValueError("requires four integer native pixel bounds")
            top, left, bottom, right = box
            if not (
                0 <= top < bottom <= h
                and 0 <= left < right <= w
                and min(bottom - top, right - left) >= 6
            ):
                raise ValueError("invalid or undersized pixel region")
            if i == 0 and (bottom - top) * (right - left) > 4096:
                raise ValueError("face patch exceeds 4096 pixels")
            dy = 2 if bottom + 2 <= h else -2
            dx = 2 if right + 2 <= w else -2
            if top + dy < 0 or left + dx < 0:
                raise ValueError("insufficient border for crop check")
            shifted.append([top + dy, left + dx, bottom + dy, right + dx])
        focal = min(k[0, 0], k[1, 1])
        v, angle, pixel, quality = _measure(depth, boxes, inv, focal)
        v2, angle2, pixel2, quality2 = _measure(depth, shifted, inv, focal)
        delta = float(np.linalg.norm(v - v2))
        angular_runout = min(
            quality["shaft_span_mm"], quality2["shaft_span_mm"]
        ) * np.sin(np.radians(abs(angle - angle2)))
        if max(delta, angular_runout) > 2 * max(pixel, pixel2):
            raise ValueError("estimate sensitive to crop displacement")
        return {
            **result,
            "status": "measured",
            "lateral_vector_camera_mm": v.tolist(),
            "axis_to_face_normal_deg": angle,
            "crop_delta_mm": delta,
            "crop_angle_delta_deg": abs(angle - angle2),
            "fit": quality,
        }
    except (TypeError, KeyError, ValueError, np.linalg.LinAlgError) as error:
        return {**result, "reason": str(error)}
