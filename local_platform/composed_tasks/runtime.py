"""Native model bindings, exact integration snapshots and contact-based control."""
from __future__ import annotations

import hashlib
import math

from local_platform.asset_inspection import worker as inspection

MAX_STATE_VALUES = 4096


def digest(value):
    return hashlib.sha256(inspection._encode(value)).hexdigest()


class NativePushRuntime:
    def __init__(self, mj, np, model, composition, task, runtime_identity):
        self.mj, self.np, self.model = mj, np, model
        self.composition, self.task = composition, task
        self.runtime_identity = runtime_identity
        self.p = task["data"]["initialization"]["parameters"]
        self.s = task["data"]["success"]["parameters"]
        self.robot_node = task["data"]["robot_node_id"]
        self.object_node, self.goal_node = self.s["object_node_id"], self.s["goal_node_id"]
        inspection._check_model_bounds(model)
        if not .001 <= float(model.opt.timestep) <= .004:
            raise ValueError("Native push timestep must be within [0.001, 0.004] seconds")
        if not np.allclose(model.opt.gravity[:2], 0, atol=1e-12) or not -15 <= model.opt.gravity[2] <= -5:
            raise ValueError("Native push requires vertical downward gravity within [5, 15] m/s2")
        if model.neq > 16 or model.nflex or model.nplugin or model.na:
            raise ValueError("Unsupported equality count, flexible/plugin bodies or actuator activation dynamics")
        self.data, self.scratch = mj.MjData(model), mj.MjData(model)
        self.joints = [self._id(mj.mjtObj.mjOBJ_JOINT, self.robot_node, name) for name in self.p["joint_names"]]
        self.actuators = [self._id(mj.mjtObj.mjOBJ_ACTUATOR, self.robot_node, name) for name in self.p["actuator_names"]]
        self.tcp_body = self._id(mj.mjtObj.mjOBJ_BODY, self.robot_node, self.p["tcp_body_name"])
        self.object_body = self._id(mj.mjtObj.mjOBJ_BODY, self.object_node, self.p["object_body_name"])
        self.goal_body = self._id(mj.mjtObj.mjOBJ_BODY, self.goal_node, self.p["goal_body_name"])
        ancestors, body = set(), self.tcp_body
        while body:
            ancestors.add(body)
            body = int(model.body_parentid[body])
        self.qadr, self.dadr, limits = [], [], []
        for joint, actuator, initial in zip(self.joints, self.actuators, self.p["initial_joint_positions"]):
            if (model.jnt_type[joint] != mj.mjtJoint.mjJNT_HINGE or model.jnt_bodyid[joint] not in ancestors
                    or not model.jnt_limited[joint]):
                raise ValueError("Arm bindings require seven limited hinge joints in the TCP ancestor chain")
            if (model.actuator_trntype[actuator] != mj.mjtTrn.mjTRN_JOINT
                    or model.actuator_trnid[actuator, 0] != joint
                    or not np.array_equal(model.actuator_gear[actuator], [1, 0, 0, 0, 0, 0])
                    or model.actuator_dyntype[actuator] != mj.mjtDyn.mjDYN_NONE
                    or model.actuator_gaintype[actuator] != mj.mjtGain.mjGAIN_FIXED
                    or model.actuator_biastype[actuator] != mj.mjtBias.mjBIAS_AFFINE
                    or model.actuator_gainprm[actuator, 0] <= 0
                    or not math.isclose(model.actuator_biasprm[actuator, 1], -model.actuator_gainprm[actuator, 0])
                    or model.actuator_biasprm[actuator, 0] != 0 or model.actuator_biasprm[actuator, 2] >= 0
                    or not model.actuator_ctrllimited[actuator]):
                raise ValueError("Arm actuator mapping is not a compatible joint position servo")
            low = max(model.jnt_range[joint, 0], model.actuator_ctrlrange[actuator, 0])
            high = min(model.jnt_range[joint, 1], model.actuator_ctrlrange[actuator, 1])
            if not low < initial < high:
                raise ValueError("Initial arm joint position is outside joint/actuator limits")
            limits.append([low + .001, high - .001])
            self.qadr.append(int(model.jnt_qposadr[joint]))
            self.dadr.append(int(model.jnt_dofadr[joint]))
        if {j for j in range(model.njnt) if model.jnt_bodyid[j] in ancestors} != set(self.joints):
            raise ValueError("Every joint in the TCP ancestor chain must be explicitly controlled")
        self.limits = np.asarray(limits)
        self.auxiliary = {self._id(mj.mjtObj.mjOBJ_ACTUATOR, self.robot_node, name): value
                          for name, value in self.p["auxiliary_controls"].items()}
        if set(self.actuators) | set(self.auxiliary) != set(range(model.nu)):
            raise ValueError("Every composed actuator must have an explicit arm or auxiliary binding")
        for actuator, value in self.auxiliary.items():
            if (not model.actuator_ctrllimited[actuator]
                    or not model.actuator_ctrlrange[actuator, 0] <= value <= model.actuator_ctrlrange[actuator, 1]
                    or model.actuator_dyntype[actuator] != mj.mjtDyn.mjDYN_NONE):
                raise ValueError("Auxiliary actuator control is incompatible or outside ctrlrange")
            transmission = model.actuator_trntype[actuator]
            target = int(model.actuator_trnid[actuator, 0])
            if transmission == mj.mjtTrn.mjTRN_JOINT:
                targets = {target}
            elif transmission == mj.mjtTrn.mjTRN_TENDON:
                start, count = int(model.tendon_adr[target]), int(model.tendon_num[target])
                if any(model.wrap_type[i] != mj.mjtWrap.mjWRAP_JOINT for i in range(start, start+count)):
                    raise ValueError("Auxiliary tendon must use explicit joint transmissions")
                targets = {int(model.wrap_objid[i]) for i in range(start, start+count)}
            else:
                raise ValueError("Auxiliary gripper requires a joint or fixed tendon transmission")
            if targets & set(self.joints):
                raise ValueError("Auxiliary controls may not drive controlled arm joints")
        object_joints = [j for j in range(model.njnt) if model.jnt_bodyid[j] == self.object_body]
        if (len(object_joints) != 1 or model.jnt_type[object_joints[0]] != mj.mjtJoint.mjJNT_FREE
                or model.body_parentid[self.object_body] != 0):
            raise ValueError("Target object body must be a single free-joint world root")
        self.object_joint = object_joints[0]
        self.object_qadr = int(model.jnt_qposadr[self.object_joint])
        self.object_dadr = int(model.jnt_dofadr[self.object_joint])
        self.robot_bodies = {i for i in range(1, model.nbody)
            if (mj.mj_id2name(model, mj.mjtObj.mjOBJ_BODY, i) or "").startswith(self.robot_node + "/")}
        for j in range(model.njnt):
            if model.jnt_type[j] == mj.mjtJoint.mjJNT_FREE and j != self.object_joint:
                raise ValueError("Only the target object may have a free root; robot must be fixed-base")
            if model.jnt_bodyid[j] not in self.robot_bodies and j != self.object_joint:
                raise ValueError("Additional dynamic scene bodies are unsupported by native push")
        self.object_geoms = {i for i in range(model.ngeom) if model.geom_bodyid[i] == self.object_body}
        if not self.object_geoms or not any(model.geom_contype[g] or model.geom_conaffinity[g] for g in self.object_geoms):
            raise ValueError("Target object requires physical collision geometry")
        for body in range(1, model.nbody):
            name = mj.mj_id2name(model, mj.mjtObj.mjOBJ_BODY, body) or ""
            if name.startswith(self.object_node + "/") and body != self.object_body:
                raise ValueError("Target object must contain exactly one rigid body")
        self.static_bodies = set()
        for b in range(model.nbody):
            ancestor, dynamic = b, False
            while ancestor:
                dynamic |= bool(model.body_jntnum[ancestor])
                ancestor = int(model.body_parentid[ancestor])
            if not dynamic:
                self.static_bodies.add(b)
        if self.goal_body not in self.static_bodies:
            raise ValueError("Goal body must be static")
        if any(model.geom_bodyid[g] == self.goal_body and (model.geom_contype[g] or model.geom_conaffinity[g])
               for g in range(model.ngeom)):
            raise ValueError("Goal marker must be non-colliding")
        self.dt = float(model.opt.timestep) * self.p["control_substeps"]
        self.state_spec = mj.mjtState.mjSTATE_INTEGRATION
        self.state_count = mj.mj_stateSize(model, self.state_spec)
        if self.state_count > MAX_STATE_VALUES:
            raise ValueError("Integration snapshot exceeds 4096 values")
        self.task_identity = digest(task)
        self.bindings = {"arm": [{"joint_name": self.p["joint_names"][i], "joint_id": j,
            "qpos_address": self.qadr[i], "dof_address": self.dadr[i],
            "actuator_name": self.p["actuator_names"][i], "actuator_id": self.actuators[i]}
            for i, j in enumerate(self.joints)], "tcp_body_id": self.tcp_body,
            "object_body_id": self.object_body, "object_free_joint_id": self.object_joint,
            "goal_body_id": self.goal_body, "auxiliary_actuator_ids": list(self.auxiliary)}

    def _id(self, kind, node, name):
        index = self.mj.mj_name2id(self.model, kind, node + "/" + name)
        if index < 0:
            raise ValueError(f"Native binding not found: {node}/{name}")
        return index

    def tcp(self, data=None):
        data = self.data if data is None else data
        return data.xpos[self.tcp_body] + data.xmat[self.tcp_body].reshape(3, 3) @ self.np.asarray(self.p["tcp_offset_m"])

    def _check(self):
        if not inspection._finite(self.np, self.data) or inspection._warnings(self.mj, self.data):
            raise ValueError("Native task generated a non-finite state or MuJoCo warning")

    def _forward(self):
        self.mj.mj_forward(self.model, self.data)
        self._check()

    def _step(self, count):
        before = float(self.data.time)
        for _ in range(count):
            self.mj.mj_step(self.model, self.data)
            self._check()
        if not math.isclose(float(self.data.time), before + count*self.model.opt.timestep, abs_tol=1e-10):
            raise ValueError("MuJoCo time discontinuity, including possible automatic reset")
        self._forward()

    def _command(self, joints):
        self.data.ctrl[self.actuators] = joints
        for index, value in self.auxiliary.items():
            self.data.ctrl[index] = value

    def ik(self, target, reference, *, iterations=35):
        np, mj, model, data = self.np, self.mj, self.model, self.scratch
        data.qpos[:] = self.data.qpos
        q = np.array(reference, dtype=float)
        jacp, jacr = np.zeros((3, model.nv)), np.zeros((3, model.nv))
        desired, current, delta, error_rot = np.asarray(self.p["tcp_quaternion"]), np.empty(4), np.empty(4), np.empty(3)
        for _ in range(iterations):
            data.qpos[self.qadr] = q
            mj.mj_kinematics(model, data); mj.mj_comPos(model, data)
            point = self.tcp(data)
            current[:] = data.xquat[self.tcp_body]
            current[1:] *= -1
            mj.mju_mulQuat(delta, desired, current)
            mj.mju_quat2Vel(error_rot, delta, 1.)
            error = np.concatenate((np.asarray(target)-point, .4*error_rot))
            if np.linalg.norm(error) < 2e-5:
                break
            mj.mj_jac(model, data, jacp, jacr, point, self.tcp_body)
            jac = np.vstack((jacp[:, self.dadr], .4*jacr[:, self.dadr]))
            dq = jac.T @ np.linalg.solve(jac @ jac.T + np.eye(6)*.00004, error)
            q = np.clip(q + np.clip(dq, -.12, .12), self.limits[:, 0], self.limits[:, 1])
        if not np.isfinite(q).all():
            raise ValueError("Native Jacobian controller produced non-finite positions")
        return q

    def contacts(self):
        robot, support = False, False
        for i in range(self.data.ncon):
            contact = self.data.contact[i]
            a, b = int(contact.geom1), int(contact.geom2)
            if a not in self.object_geoms and b not in self.object_geoms:
                continue
            other = b if a in self.object_geoms else a
            force = self.np.zeros(6)
            self.mj.mj_contactForce(self.model, self.data, i, force)
            if force[0] <= .001:
                continue
            body = int(self.model.geom_bodyid[other])
            robot |= body in self.robot_bodies
            support |= body in self.static_bodies
        return {"robot_object": bool(robot), "object_supported": bool(support)}

    def observation(self):
        d = self.object_dadr
        return {"simulation_seconds": float(self.data.time),
            "joint_positions": self.data.qpos[self.qadr].tolist(),
            "joint_velocities": self.data.qvel[self.dadr].tolist(),
            "tcp_position_m": self.tcp().tolist(),
            "object_position_m": self.data.xpos[self.object_body].tolist(),
            "object_quaternion": self.data.xquat[self.object_body].tolist(),
            "object_linear_velocity_m_s": self.data.qvel[d:d+3].tolist(),
            "object_angular_velocity_rad_s": self.data.qvel[d+3:d+6].tolist(),
            "goal_position_m": self.data.xpos[self.goal_body].tolist(),
            "contacts": self.contacts()}

    def initialize(self):
        np = self.np
        self.data.qpos[self.qadr] = self.p["initial_joint_positions"]
        for address, value in self.composition["initial_joint_qpos"].items():
            self.data.qpos[int(address)] = value
        seed = self.data.qpos[self.qadr].copy()
        self._command(seed)
        self._forward()
        object_pos, goal = self.data.xpos[self.object_body].copy(), self.data.xpos[self.goal_body].copy()
        vector = goal[:2] - object_pos[:2]
        distance = float(np.linalg.norm(vector))
        if not max(.08, self.s["min_displacement_m"] + self.s["tolerance_m"]) <= distance <= .28:
            raise ValueError("Initial object-goal distance must permit a meaningful push within [0.08, 0.28] m")
        direction = np.r_[vector / distance, 0.]
        target = object_pos - direction * (self.p["push_contact_offset_m"] + .015)
        target[2] += self.p["approach_height_m"]
        q = self.ik(target, seed, iterations=180)
        self.data.qpos[self.qadr] = q
        self._command(q)
        self._forward()
        if np.linalg.norm(self.tcp()-target) > .005:
            raise ValueError("Initial TCP pose is unreachable for the bound native arm")
        self._step(self.p["settle_steps"])
        obs = self.observation()
        if abs(obs["object_position_m"][2]-obs["goal_position_m"][2]) > self.s["tolerance_m"]:
            raise ValueError("Goal height is incompatible with the supported object center height")
        if not obs["contacts"]["object_supported"] or np.linalg.norm(obs["object_linear_velocity_m_s"]) > .03:
            raise ValueError("Object did not settle on a physical support")
        if obs["contacts"]["robot_object"] or np.linalg.norm(self.data.qvel[self.dadr]) > .2:
            raise ValueError("Initial arm did not settle clear of the target object")
        # Source/node translation must not be silently ignored by a free root.
        original = self.composition["nodes"][self.object_node]["sampled_pose"]["position"]
        if np.linalg.norm(np.asarray(obs["object_position_m"])[:2]-np.asarray(original)[:2]) > .01:
            raise ValueError("Object source body offset or initialization drift exceeds 1 cm")
        self.baseline = obs
        snapshot = self.snapshot()
        self.restore(snapshot)
        return snapshot

    def snapshot(self):
        values = self.np.empty(self.state_count)
        self.mj.mj_getState(self.model, self.data, values, self.state_spec)
        if not self.np.isfinite(values).all():
            raise ValueError("Integration snapshot contains non-finite values")
        result = {"schema_version": "composed-task-state.v1", "spec": "mjSTATE_INTEGRATION",
            "state_count": self.state_count, "values": values.tolist(), "seed": self.composition["seed"],
            "model_identity_sha256": self.composition["model_identity_sha256"],
            "runtime_identity_sha256": self.runtime_identity["sha256"],
            "task_identity_sha256": self.task_identity, "baseline_observation": self.baseline}
        return {**result, "sha256": digest(result)}

    def restore(self, snapshot):
        expected = {"schema_version", "spec", "state_count", "values", "model_identity_sha256",
                    "runtime_identity_sha256", "task_identity_sha256", "baseline_observation", "sha256", "seed"}
        if not isinstance(snapshot, dict) or set(snapshot) != expected:
            raise ValueError("Snapshot fields do not match the full integration contract")
        for key, value in {"schema_version": "composed-task-state.v1", "spec": "mjSTATE_INTEGRATION",
                "state_count": self.state_count, "seed": self.composition["seed"], "model_identity_sha256": self.composition["model_identity_sha256"],
                "runtime_identity_sha256": self.runtime_identity["sha256"], "task_identity_sha256": self.task_identity}.items():
            if snapshot[key] != value:
                raise ValueError("Snapshot identity or state count mismatch: " + key)
        if not isinstance(snapshot["values"], list) or len(snapshot["values"]) != self.state_count:
            raise ValueError("Snapshot requires the complete integration state")
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in snapshot["values"]):
            raise ValueError("Snapshot values must be finite numbers")
        if digest({k: v for k, v in snapshot.items() if k != "sha256"}) != snapshot["sha256"]:
            raise ValueError("Snapshot hash mismatch")
        values = self.np.asarray(snapshot["values"], dtype=float)
        self.mj.mj_setState(self.model, self.data, values, self.state_spec)
        self._forward()
        # Forward computes derived observations; reapply all integration inputs,
        # including solver warm starts, after it so the next step is exact.
        self.mj.mj_setState(self.model, self.data, values, self.state_spec)
        self.baseline = snapshot["baseline_observation"]
        if self.observation() != self.baseline:
            raise ValueError("Snapshot baseline does not match its integration state")
        check = self.np.empty(self.state_count)
        self.mj.mj_getState(self.model, self.data, check, self.state_spec)
        if not self.np.array_equal(check, values):
            raise ValueError("Integration state did not restore exactly")

    def initial_state(self):
        poses = {node: {"position": value["sampled_pose"]["position"],
                        "quaternion": value["sampled_pose"]["quaternion"]}
                 for node, value in self.composition["nodes"].items()}
        poses[self.object_node] = {"position": self.baseline["object_position_m"],
                                   "quaternion": self.baseline["object_quaternion"]}
        return {"object_poses": poses, "joint_positions": {self.robot_node: self.baseline["joint_positions"]}}

    def trial(self, max_steps):
        np = self.np
        initial = np.asarray(self.baseline["object_position_m"])
        goal = np.asarray(self.baseline["goal_position_m"])
        vector, distance = goal[:2]-initial[:2], float(np.linalg.norm(goal[:2]-initial[:2]))
        direction = np.r_[vector/distance, 0.]
        low = initial - direction*(self.p["push_contact_offset_m"] + .015)
        high = low.copy(); high[2] += self.p["approach_height_m"]
        endpoint = goal.copy() - direction*self.p["push_contact_offset_m"]
        endpoint[2] = initial[2]
        push_seconds = float(np.linalg.norm(endpoint-low))/self.p["push_speed_m_s"]
        q = self.data.ctrl[self.actuators].copy()
        trajectory, contact_steps, consecutive, success = [], 0, 0, False
        for step in range(1, max_steps+1):
            t = step*self.dt
            if t <= 1.:
                target, phase = high + (low-high)*t, "approach"
            elif t <= 1.+push_seconds:
                target, phase = low + (endpoint-low)*((t-1.)/push_seconds), "push"
            elif t <= 1.5+push_seconds:
                target, phase = endpoint - direction*.045*((t-1.-push_seconds)/.5), "withdraw"
            elif t <= 2.3+push_seconds:
                target, phase = endpoint - direction*.045, "lift"
                target = target.copy(); target[2] += self.p["approach_height_m"]*((t-1.5-push_seconds)/.8)
            else:
                target, phase = endpoint - direction*.045, "settle"
                target = target.copy(); target[2] += self.p["approach_height_m"]
            reference = self.ik(target, q)
            q += np.clip(reference-q, -.06, .06)
            self._command(q)
            observed_contact = False
            for _ in range(self.p["control_substeps"]):
                self._step(1)
                observed_contact |= self.contacts()["robot_object"]
            contact_steps += int(observed_contact)
            obs = self.observation()
            position = np.asarray(obs["object_position_m"])
            final_distance = float(np.linalg.norm(position-goal))
            progress = float((position-initial) @ direction)
            height_error = abs(float(position[2]-initial[2]))
            speed = float(np.linalg.norm(obs["object_linear_velocity_m_s"]))
            checks = {"near_goal": final_distance <= self.s["tolerance_m"],
                "displaced_toward_goal": progress >= self.s["min_displacement_m"],
                "height_preserved": height_error <= self.s["height_tolerance_m"],
                "low_velocity": speed <= self.s["max_linear_speed_m_s"],
                "physically_supported": obs["contacts"]["object_supported"],
                "robot_contact_observed": contact_steps > 0}
            consecutive = consecutive+1 if all(checks.values()) and phase == "settle" else 0
            trajectory.append({"step": step, "observation": obs,
                "command": {"joint_position_targets": q.tolist(), "auxiliary_controls": self.p["auxiliary_controls"],
                    "tcp_target_m": target.tolist(), "phase": phase}})
            if consecutive >= 5:
                success = True
                break
        return {"execution_status": "completed", "success": success,
            "termination": "success" if success else "time_limit", "control_steps": len(trajectory),
            "trajectory": trajectory, "final_observation": obs,
            "predicate": {"checks": checks, "final_distance_m": final_distance,
                "displacement_toward_goal_m": progress, "height_error_m": height_error,
                "linear_speed_m_s": speed, "robot_contact_control_steps": contact_steps,
                "required_consecutive_success_steps": 5, "consecutive_success_steps": consecutive}}
