"""Single native task, one real policy instance and one continuous reset stream."""
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sys

from local_platform.native.allocated_resources import configure_worker


def policy_observation(obs):
    inputs = {"rgb/" + name: camera["rgb"] for name, camera in obs["sensor_data"].items()}
    if not inputs:
        raise ValueError("Native sensors do not provide RGB")
    for key, tensor in obs["agent"].items():
        if key in {"qpos", "qvel", "base_pose"}:
            inputs["agent/" + key] = tensor
    for key, tensor in obs["extra"].items():
        if key in {"tcp_pose", "goal_pos", "is_grasped", "root_linear_velocity", "root_angular_velocity"}:
            inputs["extra/" + key] = tensor
    return inputs


class PolicyRandomStream:
    """Keep stochastic TorchScript draws independent of native scene initialization."""
    def __init__(self, torch, seed, device):
        self.torch, self.device = torch, device
        self.cpu = torch.Generator(device="cpu").manual_seed(seed).get_state()
        self.gpu = torch.Generator(device=device).manual_seed(seed).get_state()

    @contextmanager
    def activate(self):
        torch = self.torch
        with torch.random.fork_rng(devices=[self.device]):
            torch.set_rng_state(self.cpu)
            torch.cuda.set_rng_state(self.gpu, self.device)
            try:
                yield
            finally:
                self.cpu = torch.get_rng_state()
                self.gpu = torch.cuda.get_rng_state(self.device)


class PandaPositionMapping:
    """Translate normalized Cartesian deltas through the installed Panda kinematics."""
    def __init__(self, agent):
        from mani_skill.agents.controllers.utils.kinematics import Kinematics
        self.arm = agent.controller.controllers["arm"]
        self.config = agent._controller_configs["pd_ee_delta_pos"]["arm"]
        self.robot = agent.robot
        self.ik = Kinematics(self.config.urdf_path, self.config.ee_link, self.robot, self.arm.active_joint_indices)

    def __call__(self, action):
        import torch
        delta = torch.cat([action[:, :3] * self.config.pos_upper, torch.zeros_like(action[:, :3])], 1)
        target = self.ik.compute_ik(delta, self.robot.get_qpos(), is_delta_pose=True,
                                    current_pose=self.robot.root.pose.inv() * self.ik.end_link.pose,
                                    solver_config=self.config.delta_solver_config)
        joint_delta = (target - self.arm.qpos) / self.arm.config.upper
        return torch.cat([joint_delta.clamp(-1, 1), action[:, 3:]], 1)


class RemoteVisualPolicy:
    def __init__(self, peer):
        from local_platform.native.policy_rpc import Client
        from .paired_policy import SOCKET
        self.client = Client(SOCKET, peer["channel"], timeout_seconds=peer["wall_seconds"])

    def __call__(self, inputs, instruction):
        import torch
        pixels = {key: value.detach().cpu().numpy() for key, value in inputs.items()}
        action = self.client.call("forward", pixels, instruction)
        return torch.from_numpy(action).to(next(iter(inputs.values())).device)


def load_local_policy(torch, model):
    with Path(model["path"]).open("rb") as weights:
        checksum = hashlib.sha256()
        for block in iter(lambda: weights.read(1024 ** 2), b""):
            checksum.update(block)
        if checksum.hexdigest() != model["sha256"]:
            raise ValueError("Selected visual policy changed")
        weights.seek(0)
        return torch.jit.load(weights, map_location="cuda").eval()


def run(request, output):
    configure_worker("sapien")
    import gymnasium as gym
    import imageio.v2 as imageio
    import mani_skill.envs  # noqa: F401
    from mani_skill.vector.wrappers.gymnasium import ManiSkillVectorEnv
    import numpy as np
    import torch

    stream, model = request["stream"], request["model"]
    seed = stream["eval_seed"]
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    policy_rng = PolicyRandomStream(torch, seed, torch.device("cuda", torch.cuda.current_device()))
    os.environ["IMAGEIO_FFMPEG_EXE"] = request["ffmpeg"]
    peer = request.get("paired_policy")
    policy = RemoteVisualPolicy(peer) if peer else load_local_policy(torch, model)
    base = gym.make(stream["task_id"], num_envs=1, obs_mode="rgb", sim_backend="physx_cuda", reconfiguration_freq=1)
    env = ManiSkillVectorEnv(base, ignore_terminations=True, auto_reset=False, record_metrics=True)
    try:
        print("Evaluating", flush=True)
        for index in range(stream["requested_cases"]):
            obs, _ = env.reset(seed=stream["environment_seed"] if index == 0 else None)
            agent = env.base_env.agent
            actual = (agent.uid, agent.control_mode, env.base_env.control_freq,
                      base.get_wrapper_attr("_max_episode_steps"), env.single_action_space.shape)
            expected = (stream["robot_id"], stream["controller"], stream["control_frequency_hz"],
                        stream["max_steps"], (stream["action_dimension"],))
            if actual != expected:
                raise ValueError(f"Native task configuration {actual} differs from {expected}")
            mapper = PandaPositionMapping(agent) if model.get("action_adapter") == "panda_ee_delta_pos" else None
            actions = iter(())
            if hasattr(policy, "reset_episode"):
                with policy_rng.activate():
                    policy.reset_episode()
            with imageio.get_writer(output / f"{index}.mp4", fps=env.base_env.control_freq) as video, torch.no_grad():
                for step in range(stream["max_steps"]):
                    inputs = policy_observation(obs)
                    frame = next(value for key, value in inputs.items() if key.startswith("rgb/"))
                    video.append_data(frame[0].cpu().numpy())
                    action = next(actions, None)
                    if action is None:
                        with policy_rng.activate():
                            chunk = policy(inputs, stream["instruction"])
                        width = 4 if mapper else stream["action_dimension"]
                        if (chunk.ndim != 2 or chunk.shape[1] != width or chunk.shape[0] < 1
                                or not torch.isfinite(chunk).all()):
                            raise ValueError("Policy returned an invalid action chunk")
                        actions = iter(chunk[:stream["max_steps"] - step])
                        action = next(actions)
                    action = action.reshape(1, -1)
                    policy_action = action
                    if mapper:
                        action = mapper(action)
                    if not env.single_action_space.contains(action[0].cpu().numpy()):
                        raise ValueError("Action outside the native robot space")
                    first = None
                    if peer and index == 0 and step == 0:
                        first = {name: value.cpu().numpy().copy() for name, value in inputs.items()}
                        first.update(policy_action=policy_action.cpu().numpy().copy(), robot_action=action.cpu().numpy().copy())
                    obs, _, terminated, truncated, info = env.step(action)
                    if first is not None:
                        np.savez_compressed(output / "paired-visual-first-step.npz", **first)
                    if terminated.item() or bool(truncated.item()) != (step + 1 == stream["max_steps"]):
                        raise ValueError("Native truncation differs from the task horizon")
                episode = info["episode"]
            result = {"episode_index": index, "native_episode_seed": int(env.base_env._episode_seed[0]),
                      "steps": int(episode["episode_len"].item()), "return": float(episode["return"].item()),
                      "success_once": bool(episode["success_once"].item()),
                      "success_at_end": bool(episode["success_at_end"].item())}
            if result["steps"] != stream["max_steps"] or not math.isfinite(result["return"]):
                raise ValueError("Incomplete native episode")
            tmp = output / "episode.tmp"
            tmp.write_text(json.dumps(result, allow_nan=False))
            tmp.replace(output / f"episode-{index}.json")
            print(json.dumps(result), flush=True)
    finally:
        base.close()


if __name__ == "__main__":
    path = Path(sys.argv[1])
    run(json.loads(path.read_text()), path.parent)
