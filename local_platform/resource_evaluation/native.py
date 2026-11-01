"""Actual two-camera MuJoCo observation and six-axis Panda policy control."""
from __future__ import annotations

import math
import time

import numpy as np

from local_platform.composed_tasks.contract import validate_task
from local_platform.composed_tasks.runtime import NativePushRuntime, digest
from local_platform.generation.composed_panda_push import _composition, _directory
from local_platform.scene_composition import worker as composition_worker
from local_platform.vla.checkpoint_bridge import SOURCE_REFERENCE
from .contract import validate_contract


def _quat_multiply(a, b):
    """Hamilton product in MuJoCo wxyz order."""
    return np.r_[a[0]*b[0]-a[1:]@b[1:], a[0]*b[1:]+b[0]*a[1:]+np.cross(a[1:], b[1:])]


class PolicyRuntime(NativePushRuntime):
    def __init__(self, *args, contract, deadline, **kwargs):
        super().__init__(*args, **kwargs)
        self.contract = validate_contract(contract)
        self.deadline, self.renderer = deadline, None
        self.contact_steps = self.consecutive = 0
        if (self.p["tcp_body_name"] != "hand" or self.p["tcp_offset_m"] != [0., 0., .1034]
                or self.p["joint_names"] != [f"joint{i}" for i in range(1, 8)]
                or self.p["actuator_names"] != [f"actuator{i}" for i in range(1, 8)]
                or self.p["auxiliary_controls"] != {"actuator8": 0.}):
            raise ValueError("Policy transfer supports only the frozen Menagerie Panda hand, seven joints and closed gripper")
        if not math.isclose(self.dt, contract["timing"]["native_control_period_seconds"], abs_tol=1e-12, rel_tol=0):
            raise ValueError("Saved task control period differs from the frozen transfer contract")
        self.base_body = self._id(self.mj.mjtObj.mjOBJ_BODY, self.robot_node, "link0")
        self.fingers = [self._id(self.mj.mjtObj.mjOBJ_JOINT, self.robot_node, f"finger_joint{i}") for i in (1, 2)]
        for joint in self.fingers:
            if (self.model.jnt_type[joint] != self.mj.mjtJoint.mjJNT_SLIDE or not self.model.jnt_limited[joint]
                    or not np.allclose(self.model.jnt_range[joint], [0., .04], rtol=0, atol=1e-9)):
                raise ValueError("Policy observation requires measured Panda finger slides in [0,.04] metres")
        self.finger_qadr = [int(self.model.jnt_qposadr[j]) for j in self.fingers]

    def check_budget(self):
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Evaluation wall-time budget exhausted")

    def _step(self, count):
        self.check_budget()
        return super()._step(count)

    def integration_state(self):
        state = np.empty(self.state_count)
        self.mj.mj_getState(self.model, self.data, state, self.state_spec)
        return state

    def render_pair(self):
        self.check_budget()
        before = self.integration_state()
        camera_spec = self.contract["cameras"]
        width, height = camera_spec["resolution"]
        if self.renderer is None:
            self.renderer = self.mj.Renderer(self.model, height=height, width=width)
        if self.model.ncam:
            overview_camera = 0
        else:
            overview_camera = self.mj.MjvCamera()
            self.mj.mjv_defaultCamera(overview_camera)
            spec = camera_spec["overview"]
            overview_camera.lookat[:] = spec["lookat"]
            for name in ("distance", "azimuth", "elevation"):
                setattr(overview_camera, name, spec[name])
        self.renderer.update_scene(self.data, camera=overview_camera)
        overview = self.renderer.render().copy()
        wrist = camera_spec["wrist"]
        rotation = self.data.xmat[self.tcp_body].reshape(3, 3)
        position = self.data.xpos[self.tcp_body] + rotation @ np.asarray(wrist["position_m"])
        forward = np.asarray(wrist["forward"], dtype=float)
        forward = rotation @ (forward / np.linalg.norm(forward))
        up = rotation @ np.asarray(wrist["up"])
        half_height = wrist["near_m"] * math.tan(math.radians(wrist["vertical_fov_degrees"])/2)
        for camera in self.renderer.scene.camera:
            camera.pos[:], camera.forward[:], camera.up[:] = position, forward, up
            camera.orthographic = 0
            camera.frustum_near, camera.frustum_far = wrist["near_m"], wrist["far_m"]
            camera.frustum_bottom, camera.frustum_top = -half_height, half_height
            camera.frustum_center, camera.frustum_width = 0., 0.
        wrist_rgb = self.renderer.render().copy()
        if not np.array_equal(before, self.integration_state()):
            raise RuntimeError("Camera rendering changed the saved physical integration state")
        for rgb in (overview, wrist_rgb):
            if rgb.shape != (height, width, 3) or rgb.dtype != np.uint8:
                raise RuntimeError("Native camera did not produce uint8 HWC RGB")
        self.last_images = {"overview": overview, "wrist": wrist_rgb}
        self.last_wrist_pose = {"position_m": position.tolist(), "forward": forward.tolist(), "up": up.tolist()}
        return self.last_images

    def policy_observation(self):
        images = self.render_pair()
        base_rotation = self.data.xmat[self.base_body].reshape(3, 3)
        base_position = self.data.xpos[self.base_body]
        source = np.asarray(SOURCE_REFERENCE["world_from_robot_base"])
        source_from_world = source[:3, :3] @ base_rotation.T
        position = source_from_world @ (self.tcp()-base_position) + source[:3, 3]
        orientation = source_from_world @ self.data.xmat[self.tcp_body].reshape(3, 3)
        quaternion = np.empty(4)
        self.mj.mju_mat2Quat(quaternion, orientation.reshape(-1))
        xyzw = quaternion[[1, 2, 3, 0]]
        if xyzw @ np.asarray(SOURCE_REFERENCE["quaternion_reference_xyzw"]) < 0:
            xyzw *= -1
        fingers = self.data.qpos[self.finger_qadr]
        if not np.isfinite(fingers).all() or np.any(fingers < -.001) or np.any(fingers > .041):
            raise ValueError("Measured finger position is outside the tolerated physical slide range")
        opening_m = float(np.clip(fingers.mean(), 0., .04))
        return {"agentview_image": np.ascontiguousarray(images["overview"][::-1, ::-1]),
                "robot0_eye_in_hand_image": np.ascontiguousarray(images["wrist"][::-1, ::-1]),
                "robot0_eef_pos": position.astype("<f4"), "robot0_eef_quat": xyzw.astype("<f4"),
                "robot0_gripper_qpos": np.asarray([opening_m, -opening_m], dtype="<f4")}

    def ik_pose(self, target, quaternion, reference, *, iterations=35):
        mj, model, data = self.mj, self.model, self.scratch
        target, desired = np.asarray(target, dtype=float), np.asarray(quaternion, dtype=float)
        if (target.shape != (3,) or desired.shape != (4,) or not np.isfinite(target).all()
                or not np.isfinite(desired).all() or abs(np.linalg.norm(desired)-1.) > 1e-6):
            raise ValueError("IK requires a finite world pose and unit wxyz quaternion")
        data.qpos[:] = self.data.qpos
        q = np.asarray(reference, dtype=float).copy()
        jacp, jacr = np.zeros((3, model.nv)), np.zeros((3, model.nv))
        delta, error_rot = np.empty(4), np.empty(3)
        for _ in range(iterations):
            data.qpos[self.qadr] = q
            mj.mj_kinematics(model, data); mj.mj_comPos(model, data)
            point = self.tcp(data)
            inverse = data.xquat[self.tcp_body].copy(); inverse[1:] *= -1
            mj.mju_mulQuat(delta, desired, inverse)
            mj.mju_quat2Vel(error_rot, delta, 1.)
            error = np.r_[target-point, .4*error_rot]
            if np.linalg.norm(error) < 2e-5:
                break
            mj.mj_jac(model, data, jacp, jacr, point, self.tcp_body)
            jac = np.vstack((jacp[:, self.dadr], .4*jacr[:, self.dadr]))
            dq = jac.T @ np.linalg.solve(jac @ jac.T + np.eye(6)*.00004, error)
            q = np.clip(q+np.clip(dq, -.12, .12), self.limits[:, 0], self.limits[:, 1])
        if not np.isfinite(q).all():
            raise ValueError("Six-axis IK produced non-finite joint targets")
        return q

    def predicate(self, observation):
        initial = np.asarray(self.baseline["object_position_m"])
        goal = np.asarray(self.baseline["goal_position_m"])
        vector = goal[:2]-initial[:2]
        direction = np.r_[vector/np.linalg.norm(vector), 0.]
        position = np.asarray(observation["object_position_m"])
        distance = float(np.linalg.norm(position-goal))
        progress = float((position-initial) @ direction)
        height = abs(float(position[2]-initial[2]))
        speed = float(np.linalg.norm(observation["object_linear_velocity_m_s"]))
        checks = {"near_goal": distance <= self.s["tolerance_m"],
            "displaced_toward_goal": progress >= self.s["min_displacement_m"],
            "height_preserved": height <= self.s["height_tolerance_m"],
            "low_velocity": speed <= self.s["max_linear_speed_m_s"],
            "physically_supported": observation["contacts"]["object_supported"],
            "robot_contact_observed": self.contact_steps > 0}
        self.consecutive = self.consecutive+1 if all(checks.values()) else 0
        return {"checks": checks, "final_distance_m": distance, "displacement_toward_goal_m": progress,
            "height_error_m": height, "linear_speed_m_s": speed, "robot_contact_control_steps": self.contact_steps,
            "required_consecutive_success_steps": 5, "consecutive_success_steps": self.consecutive}

    def step_policy(self, action):
        self.check_budget()
        raw = np.asarray(action, dtype=float)
        if raw.shape != (7,) or not np.isfinite(raw).all() or np.any(np.abs(raw) > 1.):
            raise ValueError("Policy source action must be finite and bounded [-1,1]^7")
        base_rotation = self.data.xmat[self.base_body].reshape(3, 3)
        source_rotation = np.asarray(SOURCE_REFERENCE["world_from_robot_base"])[:3, :3]
        world_from_source = base_rotation @ source_rotation.T
        delta_position = world_from_source @ (raw[:3]*.05)
        delta_rotation = world_from_source @ (raw[3:6]*.5)
        angle = float(np.linalg.norm(delta_rotation))
        quaternion_delta = np.r_[math.cos(angle/2), delta_rotation*(.5 if angle < 1e-10 else math.sin(angle/2)/angle)]
        target = self.tcp()+delta_position
        desired = _quat_multiply(quaternion_delta, self.data.xquat[self.tcp_body])
        desired /= np.linalg.norm(desired)
        solved = self.ik_pose(target, desired, self.data.qpos[self.qadr], iterations=self.contract["action"]["ik_iterations"])
        self.scratch.qpos[self.qadr] = solved
        self.mj.mj_kinematics(self.model, self.scratch)
        inverse = self.scratch.xquat[self.tcp_body].copy(); inverse[1:] *= -1
        rotation_error, rotation_error_vector = np.empty(4), np.empty(3)
        self.mj.mju_mulQuat(rotation_error, desired, inverse)
        self.mj.mju_quat2Vel(rotation_error_vector, rotation_error, 1.)
        ik_residual = {"position_m": float(np.linalg.norm(target-self.tcp(self.scratch))),
                       "orientation_rad": float(np.linalg.norm(rotation_error_vector))}
        previous = self.data.ctrl[self.actuators].copy()
        command = np.clip(previous+np.clip(solved-previous, -.06, .06), self.limits[:, 0], self.limits[:, 1])
        self._command(command)
        contact = False
        for _ in range(self.p["control_substeps"]):
            self._step(1)
            contact |= self.contacts()["robot_object"]
        self.contact_steps += int(contact)
        observation = super().observation()
        predicate = self.predicate(observation)
        return {"raw_action": raw.tolist(), "applied": {"tcp_target_world_m": target.tolist(),
            "hand_target_world_quaternion_wxyz": desired.tolist(), "delta_translation_world_m": delta_position.tolist(),
            "delta_rotation_world_rad": delta_rotation.tolist(), "ik_joint_targets_rad": solved.tolist(),
            "joint_position_targets_rad": command.tolist(), "auxiliary_controls": dict(self.p["auxiliary_controls"]),
            "gripper_masked_source_value": float(raw[6]), "actuator_controls": self.data.ctrl.tolist(),
            "ik_target_residual": ik_residual, "joint_target_rate_limited": bool(np.any(np.abs(solved-previous) > .06))},
            "observation": observation, "measured_hand_quaternion_wxyz": self.data.xquat[self.tcp_body].tolist(),
            "predicate": predicate, "success": self.consecutive >= 5}

    def close(self):
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None


def restore_runtime(entry, package, source_identity, *, contract, deadline):
    """Reconstruct exact saved model and restore its full state once, without initialization."""
    import mujoco as mj
    composition = _composition(entry, package)
    task = entry["task"]
    data = validate_task(task["data"], composition["scene"])
    if contract["max_steps"] > data["max_steps"]:
        raise ValueError("Evaluation budget exceeds the saved task limit")
    with _directory(package.parent):
        model, summary = composition_worker._compose(composition, mj, np)
    summary["source_composed_model_identity_sha256"] = summary["model_identity_sha256"]
    summary["task_native_option_overrides"] = {"integrator": {"composition": int(model.opt.integrator), "task": "implicitfast"}}
    model.opt.integrator = mj.mjtIntegrator.mjINT_IMPLICITFAST
    summary["model_identity_sha256"] = digest({"composition": summary["source_composed_model_identity_sha256"],
        "task_native_option_overrides": summary["task_native_option_overrides"]})
    runtime = PolicyRuntime(mj, np, model, summary, {**task, "data": data}, source_identity,
                            contract=contract, deadline=deadline)
    runtime.task_identity = digest(task)
    runtime.restore(entry["snapshot"])
    return runtime
