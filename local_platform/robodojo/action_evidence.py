"""Record one real policy response and the first command consumed by Isaac Sim."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import runpy
import sys
import sysconfig

FIELDS = (("left_arm_joint_state", 6), ("left_ee_joint_state", 1),
          ("right_arm_joint_state", 6), ("right_ee_joint_state", 1))
CAMERAS = ("cam_head", "cam_left_wrist", "cam_right_wrist")


def vector(action):
    import numpy as np
    groups = []
    for name, count in FIELDS:
        a = np.asarray(action[name])
        if a.shape != (count,) or not np.isfinite(a).all():
            raise ValueError("Invalid ARX-X5 joint or gripper group: " + name)
        groups.append(a)
    return np.concatenate(groups)


def observed_episode(evaluate, environment, client, destination):
    import numpy as np
    if destination.exists():
        return evaluate(TASK_ENV=environment, model_client=client)
    call, advance = client.call, environment.take_action_batch
    proof = {}
    first = None

    def observed_call(func_name, **kwargs):
        nonlocal first
        if func_name == "update_obs_batch" and "cameras" not in proof:
            observation = kwargs["obs"][0]
            state = vector(observation["state"])
            proof["state"] = state.tolist()
            proof["cameras"] = {}
            for name in CAMERAS:
                image = np.asarray(observation["vision"][name]["color"])
                if image.ndim != 3 or image.shape[-1] != 3 or image.dtype != np.uint8:
                    raise ValueError("Unexpected RoboDojo native RGB camera: " + name)
                proof["cameras"][name] = {"shape": list(image.shape), "sha256": hashlib.sha256(image.tobytes()).hexdigest()}
        reply = call(func_name=func_name, **kwargs)
        if func_name == "get_action_batch" and first is None:
            actions = np.stack([vector(action) for action in reply[0]])
            if actions.shape != (50, 14):
                raise ValueError("RoboDojo policy returned a different action horizon or dimension")
            first = actions[0].copy()
            proof.update(chunk_shape=list(actions.shape), dtype=str(actions.dtype),
                         chunk_sha256=hashlib.sha256(actions.tobytes()).hexdigest(),
                         predicted_first=first.tolist())
        return reply

    def observed_advance(actions, indices):
        row = vector(actions[0]).copy()
        before = int(environment.take_action_cnt[indices[0]])
        result = advance(actions, indices)
        after = int(environment.take_action_cnt[indices[0]])
        if after == before:
            return result
        if after != before + 1 or first is None or not np.array_equal(first, row):
            raise ValueError("Applied ARX-X5 command differs from the first policy response")
        proof.update(applied_step=after, fields=dict(FIELDS), applied=row.tolist())
        pending = destination.with_suffix(".pending")
        pending.write_text(json.dumps(proof, allow_nan=False) + "\n")
        pending.replace(destination)
        client.call, environment.take_action_batch = call, advance
        return result

    client.call, environment.take_action_batch = observed_call, observed_advance
    try:
        return evaluate(TASK_ENV=environment, model_client=client)
    finally:
        client.call, environment.take_action_batch = call, advance


def installed_extensions(arguments, folder):
    """Preserve upstream Kit flags across an upstream os.execv self-restart."""
    arg = arguments.index("--kit_args") + 1
    path = str(folder.resolve(strict=True))
    words = arguments[arg].split()
    if ("--ext-folder", path) not in zip(words, words[1:]):
        arguments[arg] += " --ext-folder " + path


def bind_camera_materials():
    from local_platform.robodojo import camera_materials as materials
    from local_platform.robodojo.contracts import ROOT

    # OmniClient persists aliases in its user profile. Only the paired child
    # runs under this disposable HOME. Never set aliases for the local user.
    if Path.home() != Path("/tmp/robodojo-home") or os.environ.get("SIM_PLATFORM_RUNTIME_HOME") != str(Path.home()):
        raise ValueError("A private RoboDojo Kit home is required")
    lock, digest = materials.load(ROOT)
    folder = Path(sys.prefix) / materials.SHARE
    if not os.statvfs(folder).f_flag & os.ST_RDONLY:
        raise ValueError("Camera materials must be mounted read-only")
    import omni.client
    for name in lock["files"]:
        omni.client.set_alias(materials.BASE + name, (folder / name).as_uri())
    print("RoboDojo camera material aliases ready:", digest, flush=True)


def run_with_camera_materials(launcher):
    """Install exact URL redirects after Kit starts, before the upstream scene is created."""
    initialize = launcher.__init__

    def initialized(app, *args, **kwargs):
        initialize(app, *args, **kwargs)
        bind_camera_materials()

    launcher.__init__ = initialized
    try:
        # Keep argv[0] pointing to this supervised entry on upstream self-restarts.
        runpy.run_module("src.eval_client.main", run_name="__main__", alter_sys=False)
    finally:
        launcher.__init__ = initialize


def main():
    sys.path.insert(0, str(Path.cwd()))
    # The published runtime tree is read-only. OmniHub writes beside the
    # simulator's other per-attempt caches, before Kit starts its subprocess.
    hub_cache = Path(os.environ["XDG_CACHE_HOME"]) / "ov/hub"
    hub_logs = Path(os.environ["SIM_PLATFORM_RUNTIME_HOME"]) / "logs/ov/hub"
    for directory in (hub_cache, hub_logs):
        directory.mkdir(parents=True, exist_ok=True)
    os.environ.update(OMNICLIENT_HUB_CACHE_DIR=str(hub_cache), HUB__CACHE__PATH=str(hub_cache),
                      HUB__LOGGING__PATH=str(hub_logs))
    from isaacsim import SimulationApp

    # Kit 5.1 opens its datastore before it applies individual cache tokens.
    # Keep it off the read-only installation and out of published results.
    # The crash reporter attempts to open the data root before it is bound.
    private = Path(os.environ["XDG_CACHE_HOME"]) / "ov/kit"
    for name in ("cache", "data", "documents", "logs"):
        (private / name).mkdir(parents=True, exist_ok=True)
    defaults = SimulationApp.DEFAULT_LAUNCHER_CONFIG
    SimulationApp.DEFAULT_LAUNCHER_CONFIG = {
        **defaults, "enable_crashreporter": False,
        "extra_args": [*defaults["extra_args"], "--portable-root", str(private),
                       "--/app/extensions/registryEnabled=false"],
    }
    deploy = importlib.import_module("XPolicyLab.policy.Pi_05.deploy")
    evaluate = deploy.eval_one_episode_batch
    destination = Path(os.environ["SIM_PLATFORM_ROBODOJO_ACTION_EVIDENCE"])

    def evaluate_batch(TASK_ENV, model_client):
        return observed_episode(evaluate, TASK_ENV, model_client, destination)

    deploy.eval_one_episode_batch = evaluate_batch
    # Kit's per-attempt data root starts empty. The two pinned extensions
    # materialized by setup belong to the installed simulator environment.
    extensions = Path(sysconfig.get_path("purelib")) / "isaacsim/kit/data/Kit/Isaac-Sim/5.1/exts/3"
    installed_extensions(sys.argv, extensions)
    from isaaclab.app import AppLauncher
    run_with_camera_materials(AppLauncher)


if __name__ == "__main__":
    main()
