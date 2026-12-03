# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Check the optional footprint comparison on measured optical depth."""

import numpy as np
import pytest

from robots.univtac.tactile_footprint import compare
from robots.univtac.toolkit import native_catalog, validate_selection


def frame(step, depth):
    return {"step": step, "tactile": {"left": {"depth": depth, "depth_units": "mm"}}}


def test_reports_area_migration_and_unknown_missing_finger():
    a = np.full((20, 20), 30.0)
    a[6:14, 6:14] = 24.0
    b = np.full_like(a, 30.0)
    b[8:12, :4] = 24.0
    result = compare(frame(0, a), frame(14, b))
    left = result["fingers"]["left"]
    assert result["reference_step"] == 0 and result["step"] == 14
    assert left["area_ratio_across_cutoffs"] == [0.25, 0.25]
    assert left["reference"]["edges"] == []
    assert left["current"]["edges"] == ["left"]
    assert left["current"]["center_xy"][0] < left["reference"]["center_xy"][0]
    assert result["fingers"]["right"]["status"] == "unknown"


def test_flat_current_and_uncomparable_reference_are_distinct():
    a = np.full((20, 20), 30.0)
    b = a.copy()
    b[3:9, 3:9] = 24.0
    assert compare(frame(0, b), frame(3, b))["fingers"]["left"]["area_ratio"] == 1.0
    vanished = compare(frame(0, b), frame(3, a))["fingers"]["left"]
    assert vanished["area_ratio"] == 0.0 and vanished["current"]["center_xy"] is None
    for old, new in ((a, b), (b, b + 3), (b, np.full_like(b, np.nan))):
        assert (
            compare(frame(0, old), frame(3, new))["fingers"]["left"]["status"]
            == "unknown"
        )
    with pytest.raises(ValueError, match="Reference step"):
        compare(frame(3, b), frame(1, b))


def test_tool_requires_explicit_selection():
    default = native_catalog()
    selected = native_catalog(include_footprint=True)
    assert {t["name"] for t in selected} - {t["name"] for t in default} == {
        "compare_tactile_footprint"
    }
    assert all(t in selected for t in default)
    validate_selection(default)
    validate_selection(selected)
