"""Registered semantic tasks and recipe bindings."""
from __future__ import annotations

PROVIDER = "robotwin_semantic_roles_expert"

SCHEMA = "robotwin-semantic-roles.v1"

TASK_ROLES = {"move_playingcard_away": ("playingcards",),
              "place_container_plate": ("container", "plate")}

def validate_recipe(recipe):
    task = recipe.get("task_id")
    expected = {"id": f"robotwin.{task}.randomized.script.v1", "task_id": task,
                "benchmark_id": "robotwin", "provider": PROVIDER, "release": "1.1.0",
                "backend_id": "sapien", "robot_id": "aloha-agilex", "method": "SCRIPT_PLANNER",
                "control_mode": "native_dense_joint_position_velocity",
                "robotwin_task_config": "randomized", "sampling_preset": "randomized"}
    if task not in TASK_ROLES or any(recipe.get(k) != v for k, v in expected.items()):
        raise ValueError("Unregistered semantic-role recipe/robot/controller binding")
    return task
