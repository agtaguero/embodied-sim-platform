"""Shared trajectory profile for manual Panda capture; no synthesis provider."""
from .task import CONTROL_DT, ROBOT_ID


def profile():
    return {"id": "portable-panda-push.v1", "robot_id": ROBOT_ID,
            "control_hz": 1 / CONTROL_DT, "world_frame": "right-handed Z-up, base origin, metres",
            "quaternion_order": "wxyz", "joint_order": [f"joint{i}" for i in range(1, 8)],
            "observation": {"obs__joint_position_rad": "measured arm joint angles (rad)",
                            "obs__joint_velocity_rad_s": "measured arm joint velocities (rad/s)",
                            "obs__rgb_overview": "native camera RGB uint8 [H,W,3], post-step measured state"},
            "privileged_state": {"state__tcp_position_m": "FK of measured joints, world (m)",
                                 "state__cube_position_m": "engine measured cube centre, world (m)",
                                 "state__cube_quaternion_wxyz": "engine measured cube world orientation",
                                 "state__cube_velocity_m_s": "engine measured cube linear velocity, world (m/s)"},
            "commands": {"command__joint_position_target_rad": "submitted joint drive target (rad), not measured state",
                         "command__ee_target_world_m": "Cartesian planner target, world (m), not measured state"},
            "reward": "negative measured cube XY distance to goal (m)",
            "timing": "obs/state t precedes command t; resulting state t+1 follows 12 physics steps at 240 Hz",
            "camera": {"resolution": [160, 120], "view": "overview", "native_renderer": True},
            "limitations": "Panda kinematic chain with explicit primitive link geometry/inertias and rigid pusher; not official Panda asset or official benchmark"}
