"""Native articulation FK/IK with explicit end-link to RoboTwin TCP mapping."""
from __future__ import annotations

import numpy as np


def pose_vector(pose):
    return np.r_[pose.p, pose.q].astype(np.float32)


class Kinematics:
    def __init__(self, robot, sapien):
        self.robot, self.sapien = robot, sapien
        if robot.left_entity is not robot.right_entity:
            raise ValueError("The registered Aloha adapter requires one shared articulation")
        self.entity = robot.left_entity
        self.model = self.entity.create_pinocchio_model()
        self.joints = list(self.entity.get_active_joints())
        self.links = list(self.entity.get_links())
        self.base = self.entity.get_root_pose()
        self.arms = []
        for side in ("left", "right"):
            arm_joints = getattr(robot, side + "_arm_joints")
            indices = [self.joints.index(joint) for joint in arm_joints]
            ee = getattr(robot, side + "_ee")
            link = ee.get_child_link()
            rotation = getattr(robot, side + "_global_trans_matrix") @ getattr(robot, side + "_delta_matrix")
            transform = np.eye(4)
            transform[:3, :3] = rotation
            transform[:3, 3] = rotation @ np.array([getattr(robot, side + "_gripper_bias"), 0, 0])
            # Native global_pose is the child-side joint frame. Verify this
            # identity at nonzero measured poses before accepting any source.
            tool = ee.get_pose_in_child() * sapien.Pose(transform)
            self.arms.append({"side": side, "indices": indices, "link": self.links.index(link),
                              "tool": tool, "joint": ee,
                              "mask": np.isin(np.arange(len(self.joints)), indices).astype(np.int32)})

    def forward(self, qpos):
        self.model.compute_forward_kinematics(qpos)
        return [self.base * self.model.get_link_pose(arm["link"]) * arm["tool"] for arm in self.arms]

    def verify_native_tcp(self, measured_qpos):
        maximum = 0.
        for index in sorted({0, len(measured_qpos) // 3, 2 * len(measured_qpos) // 3}):
            self.entity.set_qpos(measured_qpos[index])
            derived = self.forward(measured_qpos[index])
            for arm, pose in zip(self.arms, derived):
                actual = np.asarray(getattr(self.robot, "get_" + arm["side"] + "_tcp_pose")())
                error = max(float(np.max(np.abs(pose.p - actual[:3]))),
                            1. - abs(float(np.dot(pose.q, actual[3:]))))
                maximum = max(maximum, error)
                if error > 2e-5:
                    raise ValueError("Native TCP / FK frame conversion failed: " + arm["side"])
        return maximum

    def inverse(self, source_qpos, targets, weights):
        result = source_qpos.copy()
        max_error = 0.
        for arm, target, weight in zip(self.arms, targets, weights):
            if weight < 1e-8:
                continue
            local_link = self.base.inv() * target * arm["tool"].inv()
            solution, success, error = self.model.compute_inverse_kinematics(
                arm["link"], local_link, initial_qpos=result,
                active_qmask=arm["mask"], eps=2e-5, max_iterations=100, dt=.8)
            # The bundled C++ implementation returns a six-vector; the Python
            # implementation returns a norm. Accept neither without finiteness.
            error = float(np.linalg.norm(error))
            if not success or not np.isfinite(solution).all() or not np.isfinite(error) or error > 2e-5:
                raise ValueError("Native source-target IK failed: " + arm["side"])
            # IK masks must not mutate the other arm, gripper or mobile base.
            if np.max(np.abs(solution[arm["mask"] == 0] - result[arm["mask"] == 0])) > 1e-6:
                raise ValueError("Native IK changed joints outside its registered arm")
            result[arm["indices"]] = solution[arm["indices"]]
            max_error = max(max_error, float(error))
        for actual, target in zip(self.forward(result), targets):
            error = float(np.linalg.norm(actual.p - target.p))
            max_error = max(max_error, error)
            if error > 3e-5:
                raise ValueError("Native inverse/forward target verification failed")
        return result, max_error

    def profile(self):
        return {arm["side"]: {"joint_indices": arm["indices"], "link_index": arm["link"],
                              "link_name": self.links[arm["link"]].get_name(),
                              "link_to_tcp_matrix": arm["tool"].to_transformation_matrix().tolist(),
                              "base_pose_world_wxyz": pose_vector(self.base).tolist()}
                for arm in self.arms}
