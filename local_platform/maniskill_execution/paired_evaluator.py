"""Bind the frozen upstream evaluation loop to a separate deterministic actor."""
import hashlib
import json
import os
from pathlib import Path
import sys

import numpy as np

from local_platform.native.allocated_resources import configure_worker
from local_platform.native.policy_rpc import Client
from .paired_policy import SOCKET, catalog_binding


def evaluation_source(source, expected_sha):
    if hashlib.sha256(source).hexdigest() != expected_sha:
        raise ValueError("Paired evaluation requires the registered upstream PPO program")
    # Evaluation skips all training code. Keep the native resets, loop, recording and
    # metric reductions verbatim. Only remove the local actor/optimizer and delegate its step.
    program = source.decode()
    replacements = {
        "    agent = Agent(envs).to(device)\n": "",
        "    optimizer = optim.Adam(agent.parameters(), lr=args.learning_rate, eps=1e-5)\n": "",
        "    if args.checkpoint:\n        agent.load_state_dict(torch.load(args.checkpoint))": "    assert args.evaluate and args.checkpoint",
        "        agent.eval()\n": "",
        "eval_envs.step(agent.get_action(eval_obs, deterministic=True))": "paired_step(eval_envs, eval_obs)",
    }
    for original, replacement in replacements.items():
        if program.count(original) != 1:
            raise ValueError("Upstream ManiSkill evaluation call sites differ")
        program = program.replace(original, replacement)
    return program


def main():
    import torch

    configure_worker("sapien")
    root = Path(os.environ["SIM_PLATFORM_RUNTIME_ROOT"])
    binding, source = catalog_binding(root, sys.argv[1])
    client = Client(SOCKET, sys.argv[2], timeout_seconds=int(sys.argv[3]))
    original = root / source["path"]
    sys.argv = [str(original), *sys.argv[4:]]
    first = True

    def paired_step(env, observation):
        nonlocal first
        state = observation.detach().cpu().numpy()
        action = client.call("forward", state)
        if action.shape != (1, binding["action_dimension"]) or action.dtype != np.float32 or not np.isfinite(action).all():
            raise ValueError("ManiSkill policy returned an invalid native action")
        if first:
            agent = env.unwrapped.agent
            robots = [a.uid for a in agent.agents] if hasattr(agent, "agents") else [agent.uid]
            modes = agent.control_mode
            if (robots != binding["robot_ids"] or
                    any(mode != binding["control_mode"] for mode in (modes.values() if isinstance(modes, dict) else [modes]))):
                raise ValueError("Live ManiSkill robot or controller differs from the fixed checkpoint")
        result = env.step(torch.from_numpy(action).to(observation.device))
        if first:
            elapsed = int(env.unwrapped.elapsed_steps.item())
            if elapsed != 1:
                raise ValueError("Expected the first native step to advance the simulation")
            report = {"checkpoint_id": binding["id"], "checkpoint_sha256": binding["checkpoint"]["sha256"],
                      "robot_ids": robots, "control_mode": modes, "observation_shape": list(state.shape),
                      "applied_step": elapsed, "action": action[0].tolist(), "state_sha256": hashlib.sha256(state.tobytes()).hexdigest()}
            dest = Path.cwd() / "first-action.json"
            tmp = dest.with_suffix(".tmp")
            tmp.write_text(json.dumps(report, allow_nan=False))
            tmp.replace(dest)
            first = False
        return result

    try:
        program = evaluation_source(original.read_bytes(), source["sha256"])
        # The upstream dataclasses and tyro CLI resolve annotations against __main__.
        namespace = sys.modules["__main__"].__dict__
        namespace.update(__file__=str(original), paired_step=paired_step)
        exec(compile(program, str(original), "exec"), namespace)
    finally:
        client.close()


if __name__ == "__main__":
    main()
