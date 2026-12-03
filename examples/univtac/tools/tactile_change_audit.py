# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
import numpy as np


def run(frames, params):
    # Contract: chronological observations from ONE episode. No action records.
    # Array packets may be native arrays or serializer dictionaries with values.
    def obj(x):
        return x if isinstance(x, dict) else {}

    def arr(x):
        if isinstance(x, dict):
            x = x.get("values")
        try:
            return np.asarray(x, dtype=float)
        except (TypeError, ValueError):
            return np.asarray([], dtype=float)

    def number(x):
        try:
            v = float(x)
            return v if np.isfinite(v) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def clean(x):
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [clean(v) for v in x]
        if isinstance(x, (float, np.floating)):
            return float(x) if np.isfinite(x) else None
        if isinstance(x, np.integer):
            return int(x)
        return x

    if not isinstance(params, dict):
        return {"status": "invalid_parameters"}
    w = params.get("window")
    minimum = params.get("min_unique_markers")
    eps = number(params.get("trend_epsilon"))
    if (
        type(w) is not int
        or not 1 <= w <= 4
        or type(minimum) is not int
        or not 3 <= minimum <= 128
        or eps is None
        or not 0 <= eps <= 1
    ):
        return {"status": "invalid_parameters"}
    if not isinstance(frames, (list, tuple)) or not frames:
        return {"status": "missing_frames", "frames": [], "comparisons": []}
    fs = [obj(f) for f in frames[-w:]]

    def tactile(f, side):
        t = obj(obj(f.get("tactile")).get(side))
        flags = []
        out = {
            "status": "unavailable",
            "unique_markers": 0,
            "duplicate_rows": 0,
            "median_diagonal_fraction": None,
            "p95_diagonal_fraction": None,
            "flags": flags,
        }
        if t.get("tracking_quality") is None:
            flags.append("tracking_quality_unknown")
        else:
            flags.append("tracking_quality_not_calibrated_by_this_program")
        if t.get("reference_kind") == "episode_initial_contact":
            flags.append("reference_is_not_an_unloaded_baseline")
        if (
            t.get("marker_units") != "pixels"
            or t.get("marker_coordinate_order") != "x,y"
        ):
            flags.append("missing_or_unsupported_marker_metadata")
            return out, None
        size = arr(t.get("image_size"))
        if size.shape != (2,) or not np.all(np.isfinite(size)) or np.any(size <= 1):
            flags.append("invalid_image_size")
            return out, None
        rp = t.get("marker_reference")
        dp = t.get("marker_displacement")
        r, d = arr(rp), arr(dp)
        if r.ndim != 2 or r.shape[1:] != (2,) or d.shape != r.shape or len(r) == 0:
            flags.append("missing_or_incompatible_marker_arrays")
            return out, None
        # Within-frame native displacement/reference association only.
        # Never subtract corresponding rows from different frames.
        ri = obj(rp).get("sample_indices")
        di = obj(dp).get("sample_indices")
        if (ri is not None or di is not None) and ri != di:
            flags.append("within_frame_sample_support_mismatch")
            return out, None
        original = obj(dp).get("original_shape")
        if isinstance(original, (list, tuple)) and original:
            n_original = number(original[0])
            if n_original is not None and n_original > len(d):
                flags.append("sampled_markers_only")
        valid = np.all(np.isfinite(r), axis=1) & np.all(np.isfinite(d), axis=1)
        if not np.all(valid):
            flags.append("nonfinite_rows_removed")
        r, d = r[valid], d[valid]
        if not len(r):
            flags.append("no_finite_markers")
            return out, None
        refs, first, inverse, counts = np.unique(
            r, axis=0, return_index=True, return_inverse=True, return_counts=True
        )
        out["unique_markers"] = int(len(refs))
        out["duplicate_rows"] = int(len(r) - len(refs))
        if np.any(counts > 1):
            flags.append("duplicate_reference_rows")
            for k in np.flatnonzero(counts > 1):
                group = d[inverse == k]
                if not np.all(group == group[0]):
                    flags.append("conflicting_displacements_for_one_reference")
                    return out, None
        if len(refs) < minimum:
            flags.append("insufficient_unique_markers")
            return out, None
        diagonal = np.hypot(size[0], size[1])
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            v = d[first] / diagonal
            magnitudes = np.hypot(v[:, 0], v[:, 1])
        if not np.all(np.isfinite(magnitudes)):
            flags.append("numeric_range_invalid")
            return out, None
        med, p95 = np.quantile(magnitudes, [0.5, 0.95])
        out.update(
            status="descriptive_only",
            median_diagonal_fraction=float(med),
            p95_diagonal_fraction=float(p95),
        )
        signature = (
            refs,
            size,
            t.get("reference_kind"),
            t.get("marker_origin"),
            t.get("marker_axes"),
        )
        return out, signature

    def wrist_scale(f):
        camera = obj(obj(f.get("cameras")).get("wrist"))
        if obj(camera.get("calibration")).get("depth_units") != "m":
            return None, "missing_depth_units"
        packet = camera.get("depth")
        source = "native_array"
        if isinstance(packet, dict):
            if "values" in packet:
                a = arr(packet["values"])
            elif "sample_values" in packet:
                a = arr(packet["sample_values"])
                source = "sampled_depth"
            else:
                return None, "depth_values_missing"
        else:
            a = arr(packet)
        good = a[np.isfinite(a) & (a > 0)]
        return (
            (float(np.median(good)), source)
            if good.size
            else (None, "depth_values_missing")
        )

    def hand_context(a, b):
        sa, sb = obj(a.get("state")), obj(b.get("state"))
        pa, pb = arr(sa.get("eef_pose_wxyz")), arr(sb.get("eef_pose_wxyz"))
        out = {
            "translation_over_wrist_depth": None,
            "quaternion_chord": None,
            "gripper_change_magnitude": None,
            "flags": [],
        }
        compatible = all(
            sa.get(k) is not None and sa.get(k) == sb.get(k)
            for k in ("pose_frame", "eef_frame", "position_units")
        )
        if (
            compatible
            and pa.shape == (7,)
            and pb.shape == (7,)
            and np.all(np.isfinite(pa))
            and np.all(np.isfinite(pb))
        ):
            if sa.get("position_units") == "m":
                scale, source = wrist_scale(b)
                if scale is not None:
                    with np.errstate(over="ignore", invalid="ignore"):
                        out["translation_over_wrist_depth"] = float(
                            np.linalg.norm((pb[:3] - pa[:3]) / scale)
                        )
                    out["flags"].append("translation_scale_" + source)
                else:
                    out["flags"].append(source)
            qa, qb = pa[3:], pb[3:]
            na, nb = np.linalg.norm(qa), np.linalg.norm(qb)
            if np.isfinite(na) and np.isfinite(nb) and na > 0 and nb > 0:
                qa, qb = qa / na, qb / nb
                out["quaternion_chord"] = float(
                    min(np.linalg.norm(qa - qb), np.linalg.norm(qa + qb))
                )
            else:
                out["flags"].append("invalid_quaternion")
        else:
            out["flags"].append("hand_pose_missing_or_incompatible")
        ga, gb = number(sa.get("gripper")), number(sb.get("gripper"))
        if (
            ga is not None
            and gb is not None
            and sa.get("gripper_units") == sb.get("gripper_units") == "normalized_0_1"
        ):
            out["gripper_change_magnitude"] = abs(gb - ga)
        else:
            out["flags"].append("gripper_evidence_missing_or_incompatible")
        return out

    summaries, signatures = [], []
    for f in fs:
        row = {"step": number(f.get("step"))}
        sig = {}
        for side in ("left", "right"):
            row[side], sig[side] = tactile(f, side)
        summaries.append(row)
        signatures.append(sig)
    comparisons = []
    for i in range(1, len(fs)):
        a, b = summaries[i - 1], summaries[i]
        ordered = (
            a["step"] is not None and b["step"] is not None and b["step"] > a["step"]
        )
        row = {
            "from_step": a["step"],
            "to_step": b["step"],
            "hand": hand_context(fs[i - 1], fs[i]),
        }
        for side in ("left", "right"):
            x, y = signatures[i - 1][side], signatures[i][side]
            result = {"trend": "unknown", "median_change": None, "reason": None}
            if not ordered:
                result["reason"] = "missing_or_nonincreasing_steps"
            elif x is None or y is None:
                result["reason"] = "marker_evidence_unavailable"
            elif (
                not np.array_equal(x[0], y[0])
                or not np.array_equal(x[1], y[1])
                or x[2:] != y[2:]
                or any(v is None for v in x[2:])
            ):
                result["reason"] = "reference_support_or_metadata_changed"
            else:
                delta = (
                    b[side]["median_diagonal_fraction"]
                    - a[side]["median_diagonal_fraction"]
                )
                result["median_change"] = delta
                result["trend"] = (
                    "increasing"
                    if delta > eps
                    else "decreasing"
                    if delta < -eps
                    else "within_deadband"
                )
                result["reason"] = "distribution_comparison_not_marker_tracking"
            row[side] = result
        comparisons.append(row)
    return clean(
        {
            "status": "descriptive_only",
            "frames": summaries,
            "comparisons": comparisons,
            "limitations": [
                "same_episode_input_required",
                "deadband_unvalidated",
                "no_physical_cause_or_task_outcome_inference",
            ],
        }
    )
