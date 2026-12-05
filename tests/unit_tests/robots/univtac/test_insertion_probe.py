# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Check that measured tube motion is relative to the fixture, independent of hand travel."""

import numpy as np
import pytest

from robots.univtac import insertion_probe


@pytest.mark.parametrize(
    "tube_mm,fixture_mm,expected", [(4, 0, "advanced"), (4, 4, "stalled_or_slipping")]
)
def test_relative_progress_from_tracked_surface_landmarks(
    monkeypatch, tube_mm, fixture_mm, expected
):
    pytest.importorskip("cv2")
    # Two textured planar patches move independently in the synthetic calibrated frame.
    rng = np.random.default_rng(42)
    before = np.zeros((64, 96), np.uint8)
    before[16:40, 10:32] = rng.integers(0, 255, (24, 22), dtype=np.uint8)
    before[16:40, 56:78] = rng.integers(0, 255, (24, 22), dtype=np.uint8)
    yy, xx = np.indices(before.shape)
    xyz = np.dstack((xx / 1000, yy / 1000, np.ones_like(xx)))

    def surfaces(tube, fixture):
        image = np.zeros_like(before)
        masks = []
        for left, delta in ((10, tube), (56, fixture)):
            image[16:40, left + delta : left + 22 + delta] = before[
                16:40, left : left + 22
            ]
            m = np.zeros_like(image)
            m[18:38, left + 2 + delta : left + 20 + delta] = 1
            masks.append(m)
        return image, xyz, masks

    def observation(step, cam):
        depth = np.ones((12, 12))
        depth[3:9, 3:9] = 0.5
        finger = {"depth": depth, "depth_units": "mm"}
        return {
            "step": step,
            "state": {"eef_pose_wxyz": [0.004 * step, 0, 0, 1, 0, 0, 0]},
            "tactile": {"left": finger, "right": finger},
            "cameras": {"head": cam},
        }

    monkeypatch.setattr(insertion_probe, "_landmarks", lambda cam, _: cam)
    result = insertion_probe.feedback(
        observation(0, surfaces(0, 0)),
        observation(1, surfaces(tube_mm, fixture_mm)),
        (np.array([1, 0, 0]),),
    )
    assert result["status"] == expected
    assert result["tube_relative_axial_mm"] == pytest.approx(
        tube_mm - fixture_mm, abs=0.6
    )
    assert result["hand_axial_mm"] == pytest.approx(4)
