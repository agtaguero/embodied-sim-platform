"""Task-specific semantic guards around the unchanged RoboTwin recorder."""
from __future__ import annotations

from .robotwin_adjust_assets import verify_assets

PROVIDER = "robotwin_adjust_bottle_expert"


def generate(spec, output_dir, emit):
    recipe, execution = spec["recipe"], spec["execution"]
    variant = recipe.get("sampling_preset")
    expected = {"id": f"robotwin.adjust_bottle.{variant}.script.v1", "task_id": "adjust_bottle",
                "benchmark_id": "robotwin", "provider": PROVIDER, "release": "1.1.0",
                "backend_id": "sapien", "robot_id": "aloha-agilex", "method": "SCRIPT_PLANNER",
                "control_mode": "native_dense_joint_position_velocity", "robotwin_task_config": variant}
    if variant not in ("clean", "randomized") or any(recipe.get(k) != v for k, v in expected.items()):
        raise ValueError("Unregistered adjust_bottle recipe/robot/controller binding")

    failure = None
    checks = {"before_delegate": 0, "before_candidate": 0, "after_candidate": 0, "after_delegate": 0}

    def check(stage):
        nonlocal failure
        if failure is not None:
            raise failure
        try:
            binding = verify_assets(execution)
        except Exception as exc:
            # A delegate cannot swallow a boundary failure and later return a
            # successful result, even if the changed asset is restored.
            failure = exc
            raise
        checks[stage] += 1
        return binding

    binding = check("before_delegate")
    from . import native_robotwin

    def guarded_emit(event, **payload):
        if event == "progress":
            check("before_candidate")
        elif event == "candidate":
            check("after_candidate")
        return emit(event, **payload)

    result = native_robotwin.generate(spec, output_dir, guarded_emit)
    check("after_delegate")
    if (not isinstance(result, dict) or not isinstance(result.get("candidates"), list)
            or checks["before_candidate"] != len(result["candidates"])
            or checks["after_candidate"] != len(result["candidates"])):
        raise ValueError("RoboTwin delegate did not complete the guarded candidate boundaries")
    # Do not rewrite immutable episode arrays/metadata. Their generation-spec
    # hash already binds this wrapper and the three complete asset digests.
    return {**result, "execution_provider": PROVIDER,
            "semantic_asset_verification": {"binding": binding, "checks": checks}}
