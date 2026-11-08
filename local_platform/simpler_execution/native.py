"""The exact Octo Bridge shell recipe, with explicit custom episode budgets."""
from pathlib import Path

SOURCE_REVISION = "eddb5690749a1e34267807c0f7b5eede323918d7"
SCRIPT_SHA256 = "50534c010fbb5534b3d97e2dba4c8f9c68147981620325f6e0f0ced12c649d5c"
POLICY_SEEDS = (0, 2, 4)
CHECKPOINTS = ("octo-small", "octo-base")
TABLE_TASKS = ("StackGreenCubeOnYellowCubeBakedTexInScene-v0", "PutCarrotOnPlateInScene-v0",
               "PutSpoonOnTableClothInScene-v0")
SINK_TASK = "PutEggplantInBasketScene-v0"


def invocation(task, checkpoint, policy_seed, *, episodes=24, logging_dir=None):
    if task not in (*TABLE_TASKS, SINK_TASK) or checkpoint not in CHECKPOINTS:
        raise ValueError("Unregistered Octo Bridge task/checkpoint")
    if type(policy_seed) is not int or not 0 <= policy_seed < 2**32:
        raise ValueError("Octo policy RNG must be a uint32 seed")
    if type(episodes) is not int or not 1 <= episodes <= 24:
        raise ValueError("Bridge episode count must be 1..24, starting from native episode zero")
    sink = task == SINK_TASK
    x, y = ("0.127", "0.06") if sink else ("0.147", "0.028")
    args = ["simpler_env/main_inference.py", "--policy-model", checkpoint, "--ckpt-path", "None",
        "--robot", "widowx_sink_camera_setup" if sink else "widowx", "--policy-setup", "widowx_bridge",
        "--octo-init-rng", str(policy_seed), "--control-freq", "5", "--sim-freq", "500",
        "--max-episode-steps", "120" if sink else "60", "--env-name", task,
        "--scene-name", "bridge_table_1_v2" if sink else "bridge_table_1_v1", "--rgb-overlay-path",
        "ManiSkill2_real2sim/data/real_inpainting/" + ("bridge_sink.png" if sink else "bridge_real_eval_1.png"),
        "--robot-init-x", x, x, "1", "--robot-init-y", y, y, "1",
        "--obj-variation-mode", "episode", "--obj-episode-range", "0", str(episodes),
        "--robot-init-rot-quat-center", "0", "0", "0", "1",
        "--robot-init-rot-rpy-range", "0", "0", "1", "0", "0", "1", "0", "0", "1",
        "--additional-env-save-tags", f"octo_init_rng_{policy_seed}"]
    if logging_dir is not None:
        args += ["--logging-dir", str(Path(logging_dir).resolve())]
    return args


def official_invocations():
    # The upstream script completes all table tasks before the separate sink loop.
    return [invocation(task, checkpoint, seed) for tasks in (TABLE_TASKS, (SINK_TASK,))
            for seed in POLICY_SEEDS for checkpoint in CHECKPOINTS for task in tasks]
