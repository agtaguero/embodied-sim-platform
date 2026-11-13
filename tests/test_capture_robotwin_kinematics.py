"""Shared native manual-capture IK checks, retained after custom augmentation retires."""
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.robotwin_augmentation_kinematics import Kinematics


@pytest.mark.parametrize("bad", ["none", "inactive", "error_vector", "nan"])
def test_ik_handles_cpp_error_vector_and_enforces_frozen_joints(bad):
    class Pose:
        p = np.zeros(3)
        def inv(self): return self
        def __mul__(self, other): return self
    kin = object.__new__(Kinematics)
    pose = Pose()
    kin.base = pose
    kin.arms = [{"side": "left", "link": 0, "tool": pose, "indices": [0, 1], "mask": np.array([1, 1, 0, 0])}]
    result = np.array([.01, .02, 0., 0.])
    error = np.zeros(6)
    if bad == "inactive": result[2] = .01
    elif bad == "error_vector": error[1] = .1
    elif bad == "nan": error[1] = np.nan
    kin.model = SimpleNamespace(compute_inverse_kinematics=lambda *args, **kwargs: (result, True, error))
    kin.forward = lambda result: [pose]
    if bad == "none":
        output, norm = kin.inverse(np.zeros(4), [pose], [1.])
        np.testing.assert_array_equal(output, result)
        assert norm == 0
    else:
        with pytest.raises(ValueError): kin.inverse(np.zeros(4), [pose], [1.])
