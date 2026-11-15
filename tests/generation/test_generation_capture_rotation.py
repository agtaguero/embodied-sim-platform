"""CPU rigid-rotation invariants with SAPIEN's non-normalizing float32 storage."""
from types import SimpleNamespace

import numpy as np

from local_platform.generation.capture_robotwin import increment_pose


class Float32Pose:
    def __init__(self, p=(0, 0, 0), q=(1, 0, 0, 0)):
        self.p = np.asarray(p, np.float32)
        self.q = np.asarray(q, np.float32)

    def __mul__(self, other):
        a, b = self.q, other.q
        return Float32Pose(q=np.r_[a[0] * b[0] - np.dot(a[1:], b[1:]),
                                  a[0] * b[1:] + b[0] * a[1:] + np.cross(a[1:], b[1:])])


SAPIEN = SimpleNamespace(Pose=Float32Pose)


def rotation(q):
    # Use raw quaternion components: silently normalizing here would conceal
    # precisely the non-rigid transform regression this check must detect.
    w, x, y, z = np.asarray(q, float)
    return np.array([[1 - 2 * (y*y + z*z), 2 * (x*y - w*z), 2 * (x*z + w*y)],
                     [2 * (x*y + w*z), 1 - 2 * (x*x + z*z), 2 * (y*z - w*x)],
                     [2 * (x*z - w*y), 2 * (y*z + w*x), 1 - 2 * (x*x + y*y)]])


def test_long_angular_input_remains_unit_and_rigid():
    pose = Float32Pose(q=[.5, -.5, .5, .5])
    for index in range(10_000):
        pose = increment_pose(pose, [0, 0, 0], [.13, -.31, .29], .004, SAPIEN)
        assert abs(np.linalg.norm(pose.q.astype(float)) - 1) < 6e-8
        if index % 100 == 0:
            matrix = rotation(pose.q)
            np.testing.assert_allclose(matrix.T @ matrix, np.eye(3), atol=4e-7, rtol=0)
            np.testing.assert_allclose(np.linalg.det(matrix), 1, atol=4e-7, rtol=0)


def test_world_rotation_and_translation_round_trip_after_long_input():
    initial = Float32Pose(p=[.2, -.3, .8], q=[.5, -.5, .5, .5])
    pose = initial
    packets = [([.01, -.02, .03], [.13, -.31, .29]),
               ([-.03, .01, .02], [-.2, .15, .1])]
    for velocity, angular in packets:
        for _ in range(1_000):
            pose = increment_pose(pose, velocity, angular, .004, SAPIEN)
    for velocity, angular in reversed(packets):
        for _ in range(1_000):
            pose = increment_pose(pose, -np.array(velocity), -np.array(angular), .004, SAPIEN)
    np.testing.assert_allclose(pose.p, initial.p, atol=2e-6, rtol=0)
    # Four thousand float32 compositions accumulate angular rounding even when
    # each rotation is rigid; this is not the per-solve native IK/FK threshold.
    np.testing.assert_allclose(rotation(pose.q), rotation(initial.q), atol=1e-4, rtol=0)
    assert abs(np.linalg.norm(pose.q.astype(float)) - 1) < 6e-8


def test_world_increment_left_multiplies_and_repairs_existing_norm_drift():
    half = np.sqrt(.5)
    pose = Float32Pose(q=np.array([half, half, 0, 0]) * 1.00005)
    result = increment_pose(pose, [.1, -.05, 0], [0, 0, .5], .004, SAPIEN)
    theta = .002
    z = np.array([[np.cos(theta), -np.sin(theta), 0],
                  [np.sin(theta), np.cos(theta), 0], [0, 0, 1]])
    x = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]])
    np.testing.assert_allclose(rotation(result.q), z @ x, atol=2e-7, rtol=0)
    np.testing.assert_allclose(result.p, [.0004, -.0002, 0], atol=1e-10, rtol=0)
    assert abs(np.linalg.norm(result.q.astype(float)) - 1) < 6e-8
