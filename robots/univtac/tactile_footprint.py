# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Compare visible optical-depth support in two public finger images."""

import numpy as np


def _region(mask, valid):
    rows, cols = np.nonzero(mask)
    height, width = mask.shape
    center = (
        [
            float(cols.mean() / max(width - 1, 1)),
            float(rows.mean() / max(height - 1, 1)),
        ]
        if len(rows)
        else None
    )
    return {
        "fraction": float(mask.sum() / valid.sum()),
        "center_xy": center,
        "edges": [
            edge
            for edge, touched in zip(
                ("top", "bottom", "left", "right"),
                (mask[0].any(), mask[-1].any(), mask[:, 0].any(), mask[:, -1].any()),
                strict=True,
            )
            if touched
        ],
    }


def _compare(reference, current):
    for sensor in (reference, current):
        if sensor.get("depth_units") != "mm" or "depth" not in sensor:
            return {"status": "unknown", "reason": "native optical depth unavailable"}
    a, b = (
        np.asarray(sensor["depth"], dtype=float).squeeze()
        for sensor in (reference, current)
    )
    if a.ndim != 2 or a.shape != b.shape or min(a.shape) < 2:
        return {"status": "unknown", "reason": "incompatible image grids"}
    valid = np.isfinite(a) & np.isfinite(b) & (a > 0) & (b > 0)
    if valid.mean() < 0.8:
        return {"status": "unknown", "reason": "insufficient common valid depth"}
    far = [float(np.quantile(z[valid], 0.99)) for z in (a, b)]
    contrast = far[0] - float(np.quantile(a[valid], 0.01))
    for z, background in zip((a, b), far, strict=True):
        tol = max(abs(background) * 1e-6, 1e-8)
        if (np.abs(z[valid] - background) <= tol).mean() < 0.05:
            return {"status": "unknown", "reason": "no stable far-depth background"}
    if contrast <= 1e-5 or abs(far[0] - far[1]) > 0.1 * contrast:
        return {
            "status": "unknown",
            "reason": "absent reference contrast or changed background",
        }
    ratios = []
    for fraction in (0.05, 0.1, 0.2):
        masks = [
            valid & (z < background - fraction * contrast)
            for z, background in zip((a, b), far, strict=True)
        ]
        if not masks[0].any():
            return {"status": "unknown", "reason": "insufficient reference footprint"}
        ratios.append(float(masks[1].sum() / masks[0].sum()))
        if fraction == 0.1:
            old, new = (_region(mask, valid) for mask in masks)
    return {
        "status": "measured",
        "reference": old,
        "current": new,
        "area_ratio": ratios[1],
        "area_ratio_across_cutoffs": [min(ratios), max(ratios)],
    }


def compare(reference, current):
    if reference["step"] > current["step"]:
        raise ValueError("Reference step must precede or equal current step")
    return {
        "reference_step": reference["step"],
        "step": current["step"],
        "coordinates": "normalized x right, y down in each finger image",
        "fingers": {
            side: _compare(
                reference.get("tactile", {}).get(side, {}),
                current.get("tactile", {}).get(side, {}),
            )
            for side in ("left", "right")
        },
    }
