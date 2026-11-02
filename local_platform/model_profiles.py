"""Route incompatible native checkpoint profiles before generic policy setup."""

NATIVE_EXECUTORS = {
    "robotwin-aloha-agilex-joint.v1": "RoboTwin 双臂模型必须通过独立的官方 v2 计划入口执行",
    "robocasa-pandaomron-pi05.v1": "RoboCasa 移动机械臂模型必须通过独立的官方 v2 计划入口执行",
}


def native_execution_requirement(model):
    profiles = (model.get("execution_profile"), model.get("io_profile_id"))
    return next((message for profile, message in NATIVE_EXECUTORS.items() if profile in profiles), None)
