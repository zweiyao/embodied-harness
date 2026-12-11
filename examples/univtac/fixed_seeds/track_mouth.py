# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Convert the public optical camera quaternion to a rotation matrix."""

import numpy as np


def rotation(cal):
    w, x, y, z = np.asarray(cal["quaternion_wxyz"], dtype=float)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )
