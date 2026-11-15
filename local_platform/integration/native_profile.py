"""Common raw native LIBERO IO, without model-specific preprocessing."""

IO_PROFILE = "libero-raw-two-camera-v1"
OBSERVATIONS = {
    "agentview_image": ("uint8", (256, 256, 3)),
    "robot0_eye_in_hand_image": ("uint8", (256, 256, 3)),
    "robot0_eef_pos": ("float32", (3,)),
    "robot0_eef_quat": ("float32", (4,)),
    "robot0_gripper_qpos": ("float32", (2,)),
}
ACTION_DIM = 7
ACTION_LIMIT = 1.0
WARMUP_STEPS = 10
WARMUP_ACTION = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0]


def protocol(task_id, init_state_index=0, episodes=1):
    from local_platform.benchmarks.libero_catalog import TASK_IDS, SOURCE_REVISION
    if task_id not in TASK_IDS or not 0 <= init_state_index < 50 or not 1 <= episodes <= 10:
        raise ValueError("Invalid registered LIBERO case selection")
    if init_state_index + episodes > 50:
        raise ValueError("Case selection exceeds 50 official reference states")
    return {"id": "libero10-local-comparison.v1", "benchmark_id": "libero", "task_id": task_id,
            "backend_id": "mujoco", "episodes": episodes, "max_steps": 520, "seed": 42,
            "init_state_index": init_state_index,
            "initial_state_indices": list(range(init_state_index, init_state_index + episodes)),
            "metric": "native_bddl_success", "success_definition": "Native LIBERO BDDL task success within 520 control steps",
            "kind": "NATIVE_PLATFORM_PROTOCOL", "io_profile_id": IO_PROFILE, "suite": "libero_10",
            "source_revision": SOURCE_REVISION, "warmup_steps": WARMUP_STEPS, "warmup_action": WARMUP_ACTION,
            "control_frequency_hz": 20, "image_convention": "raw_opengl",
            "note": "Shared platform case protocol; not a reproduction of each model's published full-suite score."}
