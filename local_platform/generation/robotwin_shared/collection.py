"""Project RoboTwin's native collection samples into the platform transition format."""
import hashlib
import json
import time

import numpy as np

from ..native import CandidateStop
from local_platform.data_assets.dataset import ROBOTWIN_PLAN

CONTROL_MODE = "xpolicylab_next_frame"
TIMING = "robotwin_official_capture"
FIELDS = {
    "left_arm_joint_states": ("joint_action", "left_arm"),
    "left_ee_joint_states": ("joint_action", "left_gripper"),
    "right_arm_joint_states": ("joint_action", "right_arm"),
    "right_ee_joint_states": ("joint_action", "right_gripper"),
    "left_ee_poses": ("endpose", "left_endpose"),
    "right_ee_poses": ("endpose", "right_endpose"),
}


def sample(obs):
    from data.decode_image_bit import encode_image_bit, decode_image_bit
    from envs.utils.pkl2hdf5 import CAMERA_MAP, _to_4x4

    frame = {"obs__" + name: np.atleast_1d(np.asarray(obs[group][key], dtype=np.float32))
             for name, (group, key) in FIELDS.items()}
    for name, camera in CAMERA_MAP.items():
        view = obs["observation"].get(name, {})
        if "rgb" not in view:
            continue
        frame["obs__rgb_" + camera] = decode_image_bit(encode_image_bit(view["rgb"]))
        intrinsic = view.get("intrinsic_cv", view.get("intrinsic_matrix"))
        extrinsic = next((view[key] for key in ("cam2world_gl", "extrinsic_cv", "extrinsics_matrix")
                          if view.get(key) is not None), None)
        if intrinsic is not None:
            frame["obs__" + camera + "_intrinsic_matrix"] = np.asarray(intrinsic)
        if extrinsic is not None:
            frame["obs__" + camera + "_extrinsics_matrix"] = _to_4x4(extrinsic)
    return frame


def compare_reference(directory, arrays, instructions, seed, frequency):
    """Compare every training row with the independent upstream replay's HDF5."""
    import h5py
    from data.decode_image_bit import decode_image_bit

    sidecar = json.loads((directory / "instruction/episode_0000000.json").read_text())
    if sidecar != {"seed": seed, "seen": instructions["seen"], "unseen": instructions["unseen"]}:
        raise ValueError("Official reference replay instruction sidecar differs")
    path = directory / "data/episode_0000000.hdf5"
    steps = len(arrays["rewards"])
    with h5py.File(path) as reference:
        if int(reference["additional_info/frequency"][()]) != frequency:
            raise ValueError("Official nominal collection frequency differs")
        if json.loads(reference["instructions"][()]) != instructions["seen"]:
            raise ValueError("Official HDF5 training instructions differ")
        if set(reference["action"]) != set(FIELDS) or set(reference["state"]) != set(FIELDS):
            raise ValueError("Unexpected official state/action fields")
        for name in FIELDS:
            for group, values in (("state", arrays["obs__" + name][:-1]), ("action", arrays["command__" + name])):
                expected = reference[group][name][:]
                if expected.shape != values.shape or expected.dtype != values.dtype:
                    raise ValueError(f"Official {group}/{name} shape or dtype differs")
                different = np.flatnonzero(np.any(values != expected, axis=tuple(range(1, values.ndim))))
                if len(different):
                    raise ValueError(f"Official {group}/{name} differs at frame {different[0]}")
        cameras = sorted(reference["vision"])
        if set(cameras) != {name.removeprefix("obs__rgb_") for name in arrays if name.startswith("obs__rgb_")}:
            raise ValueError("Official camera set differs")
        for camera in cameras:
            view = reference["vision"][camera]
            frames = arrays["obs__rgb_" + camera]
            if len(view["colors"]) != steps or tuple(view["shape"][:]) != frames.shape[1:]:
                raise ValueError(f"Official camera {camera} dimensions differ")
            for index in range(steps):
                if not np.array_equal(frames[index], decode_image_bit(view["colors"][index])):
                    raise ValueError(f"Official {camera} RGB differs at frame {index}")
            for key in ("intrinsic_matrix", "extrinsics_matrix"):
                name = "obs__" + camera + "_" + key
                if (key in view) != (name in arrays):
                    raise ValueError(f"Official {camera} {key} presence differs")
                if key in view and (view[key].dtype != arrays[name].dtype or not np.array_equal(view[key][:], arrays[name][:-1])):
                    raise ValueError(f"Official {camera} {key} differs")
    return {"seed": seed, "frames": steps, "cameras": cameras, "action_fields": sorted(FIELDS),
            "seen": len(instructions["seen"]), "unseen": len(instructions["unseen"]), "exact": True}


def collect(native_class, args, directory, seed, request, deadline, budget, setup, semantic_factory=None):
    from scripts.collect_data import build_episode_instructions, run as official_run
    from local_platform.runners.robotwin import _CountingScene

    args = dict(args, eval_mode=False, task_name=args["task_name"], save_path=str(directory),
                collect_data=True, render_freq=0)
    env = native_class()
    try:
        setup(env, now_ep_num=0, seed=seed, **{**args, "need_plan": True, "save_data": False})
        if env.check_success():
            raise CandidateStop("initial_state_success")
        env.play_once()
        if not env.plan_success:
            raise CandidateStop("motion_plan_failed")
        if not env.check_success():
            raise CandidateStop("native_task_failure")
        legal, excess = env.planned_joints_legal()
        if not legal:
            raise CandidateStop("planned_joint_limit_violation")
        env.save_traj_data(0)
        (directory / "seed.txt").write_text(f"{seed}\n")
    finally:
        if hasattr(env, "scene"):
            env.close_env()
    frames, times = [], []
    used = 0
    env = native_class()
    try:
        setup(env, now_ep_num=0, seed=seed, **{**args, "need_plan": False, "save_data": True})
        paths = env.load_tran_data(0)
        env.set_path_lst({**args, **paths, "need_plan": False})
        env.scene = _CountingScene(env.scene)
        semantic = semantic_factory(env) if semantic_factory else None

        initial_endpoint = None

        def record():
            nonlocal used, initial_endpoint
            if time.monotonic() >= deadline:
                raise CandidateStop("wall_time_budget")
            if len(frames) > request["max_steps"]:
                raise CandidateStop("step_budget")
            frame = sample(env.get_obs())
            if semantic:
                semantic.verify()
                frame["state__physics_step"] = np.asarray(env.scene.steps, dtype=np.int64)
                frame["state__gripper_command_cache"] = semantic.cache()
                frame["state__actor_pose_wxyz"] = np.stack([
                    np.r_[actor.get_pose().p, actor.get_pose().q] for actor in semantic.actors]).astype(np.float32)
                if not frames:
                    initial_endpoint = semantic.endpoint(frame, 0, 0)
                    if initial_endpoint["native_success"]:
                        raise CandidateStop("initial_state_success")
            used += sum(value.nbytes for value in frame.values())
            if used > budget:
                raise CandidateStop("byte_budget")
            frames.append(frame)
            times.append(round(env.scene.steps * env.scene.get_timestep() * 1e9))
            env.FRAME_IDX += 1

        env._take_picture = record
        info = env.play_once()
        if not env.check_success():
            raise CandidateStop("native_task_failure")
        if len(frames) < 2:
            raise CandidateStop("empty_trajectory")
        consumed = {"left": env.left_cnt, "right": env.right_cnt}
        if any(consumed[side] != len(paths[side + "_joint_path"]) for side in consumed):
            raise ValueError("RoboTwin replay did not consume both saved paths completely")
        descriptions = build_episode_instructions(args, info, 0, seed)
        extra = {"semantic_roles": semantic.bindings, "semantic_objects": semantic.objects,
                 "actor_order": semantic.names, "initial_endpoint": initial_endpoint,
                 "final_endpoint": semantic.endpoint(frames[-1], len(frames) - 1, times[-1] - times[0])} if semantic else {}
    finally:
        if hasattr(env, "scene"):
            env.close_env(clear_cache=True)
    arrays = {key: np.stack([frame[key] for frame in frames]) for key in frames[0]}
    frames.clear()
    for name in FIELDS:
        arrays["command__" + name] = arrays["obs__" + name][1:]
    steps = len(times) - 1
    arrays.update(sim_time_ns=np.asarray(times, np.int64) - times[0], rewards=np.zeros(steps, np.float32),
                  terminated=np.zeros(steps, bool), truncated=np.zeros(steps, bool))
    arrays["terminated"][-1] = True
    saved_plan = (directory / "_traj_data/episode0.pkl").read_bytes()
    arrays[ROBOTWIN_PLAN] = np.frombuffer(saved_plan, dtype=np.uint8)
    if sum(value.nbytes for value in arrays.values()) > budget:
        raise CandidateStop("byte_budget")
    instructions = {key: descriptions[key] for key in ("seen", "unseen")}
    evidence = {"episode_instructions": instructions, "successful_seed": seed, "replayed_path_segments": consumed,
                "dual_arm_path_sha256": hashlib.sha256(saved_plan).hexdigest(),
                "planned_joint_max_excess": float(excess), **extra}
    if request.get("purpose") == "NATIVE_VALIDATION":
        # Use upstream's unmodified stage-two orchestrator, serializer and language writer.
        official_run(native_class(), {**args, "use_seed": True, "episode_num": 1})
        evidence["official_frame_comparison"] = compare_reference(directory, arrays, instructions, seed, int(args["save_freq"]))
    profile = dict(benchmark_id="robotwin", backend_id="sapien", robot_id=args["embodiment"][0],
                   control_mode=CONTROL_MODE, timing_mode=TIMING, nominal_frequency_hz=int(args["save_freq"]),
                   command_fields={name: {"mode": "absolute next captured value", "source": name,
                                          "units": ("metres xyz, quaternion wxyz" if name.endswith("_poses")
                                                    else "normalized [0,1]" if "_ee_" in name else "radians")}
                                   for name in FIELDS},
                   image_transform="official RGB JPEG encode/decode; native camera resolution",
                   reward_available=False, reward_definition="zero placeholder",
                   end_condition="successful path replay with official capture boundaries")
    if semantic:
        profile["semantic_schema"] = semantic.schema
    return arrays, profile, {"native_success": True, "initial_state_success": False, "complete_episode": True, "steps": steps,
                             "reward_available": False, "finite": True}, evidence
