"""Pinned ManiSkill 3 task catalog and native, single-environment execution.

The web process can import this module without importing torch or SAPIEN. Heavy
dependencies are loaded only inside the isolated simulator process.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import inspect
import json
import math
import os
from pathlib import Path
import re
import subprocess
from local_platform.native.environment import allowed_environment

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / "config/runtime-specs/maniskill/tasks.json"
ASSET_ROOT = ROOT / ".runtimes/assets/maniskill"
DOWNLOAD_ROOT = ROOT / ".cache/downloads/maniskill"
HF_CACHE_ROOT = ROOT / ".cache/huggingface/maniskill"
VERSION = "3.0.1"


def catalog():
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def task_metadata(task_id):
    for task in catalog()["tasks"]:
        if task["id"] == task_id:
            return task
    raise ValueError(f"Unregistered ManiSkill benchmark task: {task_id}")


def _asset_present(path):
    path = Path(path)
    if path.with_name(path.name + ".sim-platform-incomplete").exists():
        return False
    if path.is_dir() and (path / ".sim-platform-incomplete").exists():
        return False
    return path.is_file() or (path.is_dir() and any(item.is_file() for item in path.rglob("*")))


def missing_assets(task, asset_root=ASSET_ROOT, robot_id=None):
    required = list(task["task_assets"] if robot_id else task["required_assets"])
    if robot_id:
        required.extend(task.get("robot_assets", {}).get(robot_id, []))
    return sorted({item["id"] for item in required if not _asset_present(Path(asset_root) / item["path"])})


def task_availability(task, asset_root=ASSET_ROOT):
    """Filesystem-only default-robot asset check; CUDA/dependencies are separate."""
    if isinstance(task, str):
        task = task_metadata(task)
    missing = missing_assets(task, asset_root)
    if missing:
        return False, f"Missing ManiSkill assets: {', '.join(missing[:5])}" + (f" (+{len(missing)-5})" if len(missing) > 5 else "")
    return True, None


def runtime_status(python, source_path=None):
    """Probe the private runtime; no GPU scene creation or network access."""
    del source_path
    if not Path(python).is_file():
        return {"available": False, "reason": "ManiSkill runtime is not installed", "cuda_available": False}
    probe = """import importlib.metadata, importlib.util, json
import mani_skill.envs, torch, sapien
from mani_skill.utils.registration import REGISTERED_ENVS
try:
    sapien.Device('cuda')
    render_device_available = True
except RuntimeError:
    render_device_available = False
print(json.dumps({'version':importlib.metadata.version('mani-skill'), 'physx_version':sapien.physx.version(), 'cuda_available':torch.cuda.is_available(), 'render_device_available':render_device_available, 'tasks':sorted(REGISTERED_ENVS), 'svgpathtools':importlib.util.find_spec('svgpathtools') is not None}))
"""
    asset_root = Path(os.environ.get("MS_ASSET_DIR", str(ASSET_ROOT)))
    env = allowed_environment(MS_ASSET_DIR=str(asset_root), MPLCONFIGDIR=str(ROOT / ".cache/matplotlib"))
    try:
        result = subprocess.run([str(python), "-c", probe], env=env, text=True, capture_output=True, timeout=25, check=True)
        data = json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        return {"available": False, "reason": f"ManiSkill dependency probe failed: {exc}", "cuda_available": False}
    native_tasks = set(data.pop("tasks"))
    missing = sorted({t["native_id"] for t in catalog()["tasks"]} - native_tasks)
    available = data["version"] == VERSION and not missing
    data.update(available=available, reason="" if available else f"Requires ManiSkill {VERSION} with the complete pinned task registry", asset_root=str(asset_root))
    data["gpu_physics_available"] = data["cuda_available"] and (asset_root / "physx" / data["physx_version"] / "libPhysXGpu_64.so").is_file()
    data["tasks"] = {}
    for task in catalog()["tasks"]:
        ready, reason = task_availability(task, asset_root)
        if not available:
            ready, reason = False, data["reason"]
        elif task["requires_cuda_observations"] and not data["cuda_available"]:
            ready, reason = False, "Native digital-twin visual observations require CUDA-enabled PyTorch; run scripts/setup/setup_maniskill.sh --cuda"
        elif (task.get("requires_renderer") or task["requires_cuda_observations"]) and not data["render_device_available"]:
            ready, reason = False, "This task requires a SAPIEN GPU rendering device for its native observations or scene"
        elif "svgpathtools" in task["required_packages"] and not data["svgpathtools"]:
            ready, reason = False, "DrawSVG requires svgpathtools; run scripts/setup/setup_maniskill.sh"
        data["tasks"][task["id"]] = {"available": ready, "reason": reason or ""}
    return data


def _array(value):
    import numpy as np
    if hasattr(value, "detach"):
        value = value.detach().cpu().numpy()
    return np.asarray(value)


def _scalar(value):
    array = _array(value).reshape(-1)
    if array.size != 1:
        raise ValueError("ManiSkill runner requires exactly one environment")
    return array[0].item()


def _verify_native_task(task, native_spec):
    if native_spec.max_episode_steps != task["max_episode_steps"]:
        raise RuntimeError("ManiSkill native task horizon differs from the pinned catalog")
    source = Path(inspect.getfile(native_spec.cls))
    if hashlib.sha256(source.read_bytes()).hexdigest() != task["source_sha256"]:
        raise RuntimeError("ManiSkill native task source differs from the pinned catalog")


def _observation_values(observation):
    """Small numeric trace from state/proprioception, never pixels or metadata."""
    import numpy as np
    values = []

    def visit(value):
        if len(values) >= 8:
            return
        if isinstance(value, dict):
            for key in sorted(value, key=lambda key: (key not in ("agent", "extra"), key)):
                if key not in ("sensor_data", "sensor_param", "pointcloud"):
                    visit(value[key])
        elif isinstance(value, (tuple, list)):
            for child in value:
                visit(child)
        else:
            array = _array(value)
            if array.dtype.kind in "biuf" and array.ndim <= 2:
                values.extend(array.reshape(-1)[:8-len(values)].tolist())

    visit(observation)
    if not values or not np.isfinite(values).all():
        raise RuntimeError("ManiSkill observation has no finite state/proprioception trace")
    return np.asarray(values, dtype=float)


def _zero_action(space):
    import gymnasium as gym
    import numpy as np
    if isinstance(space, gym.spaces.Dict):
        return {name: _zero_action(child) for name, child in space.spaces.items()}
    if isinstance(space, gym.spaces.Tuple):
        return tuple(_zero_action(child) for child in space.spaces)
    if isinstance(space, gym.spaces.Box):
        return np.clip(np.zeros(space.shape, dtype=space.dtype), space.low, space.high).astype(space.dtype)
    if isinstance(space, gym.spaces.Discrete):
        return int(space.start)
    if isinstance(space, gym.spaces.MultiDiscrete):
        return np.asarray(space.start, dtype=space.dtype)
    if isinstance(space, gym.spaces.MultiBinary):
        return np.zeros(space.shape, dtype=space.dtype)
    raise ValueError(f"Unsupported ManiSkill action space: {type(space).__name__}")


def _make_kwargs(task, spec, rendering, cuda_available):
    """Explicit allowlist: no user supplied dict is forwarded to gym.make."""
    requested_obs = spec.get("observation_mode")
    obs = requested_obs or task["default_observation_mode"]
    modes = task["supported_observation_modes"]
    if obs not in modes and not ("any_textures" in modes and obs in {"rgb", "rgbd", "rgb+segmentation"}):
        raise ValueError(f"{task['id']} does not support observation mode {obs}; supported: {modes}")
    backend = spec.get("simulation_backend") or "physx_cuda"
    if backend not in {"physx_cpu", "physx_cuda"}:
        raise ValueError("ManiSkill simulation_backend must be physx_cpu or physx_cuda")
    visual = obs not in {"state", "state_dict", "none"}
    if (backend == "physx_cuda" or visual) and not cuda_available:
        raise RuntimeError("CUDA-enabled PyTorch and a supported GPU are required for ManiSkill GPU physics or visual observations; run scripts/setup/setup_maniskill.sh --cuda")
    # Drawing tasks instantiate RenderMaterial directly while building the ink.
    # SAPIEN 3.0.3 segfaults if its renderer is disabled, even for state-only runs.
    needs_renderer = rendering or visual or task.get("requires_renderer", task["suite"] == "drawing")
    kwargs = {"num_envs": 1, "obs_mode": obs, "reward_mode": task["default_reward_mode"],
              "sim_backend": backend, "render_backend": "gpu" if needs_renderer else "none",
              "render_mode": "rgb_array" if rendering else None}
    if rendering:
        kwargs["human_render_camera_configs"] = {"width": 640, "height": 480, "shader_pack": "minimal"}
    robot = spec.get("robot_id")
    if robot:
        if not isinstance(robot, str) or robot not in task["supported_robots"]:
            raise ValueError(f"Robot {robot!r} is not supported by {task['id']}")
        # Some tasks hard-code their robot in super().__init__, which must not
        # receive a duplicate robot_uids keyword.
        if not task["fixed_robot"]:
            kwargs["robot_uids"] = robot
    control = spec.get("control_mode")
    if control:
        if not isinstance(control, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,127}", control):
            raise ValueError("Invalid ManiSkill control mode")
        # Native BaseAgent validates membership in supported_control_modes.
        # For multi-robot tasks BaseEnv expects one control mode per robot.
        kwargs["control_mode"] = [control] * len(task["default_robot"]) if isinstance(task["default_robot"], list) else control
    return kwargs


def _render_frame(env, cuda_available):
    import numpy as np
    if cuda_available:
        frame = _array(env.render())
        return frame[0] if frame.ndim == 4 else frame
    # CPU torch cannot consume SAPIEN CUDA tensors; Vulkan supports CPU readback.
    scene = env.unwrapped.scene
    scene.update_render(update_sensors=False, update_human_render_cameras=True)
    cameras = list(scene.human_render_cameras.values())
    if not cameras:
        raise RuntimeError("ManiSkill task provides no native render camera")
    camera = cameras[0].camera._render_cameras[0]
    camera.take_picture()
    return np.asarray(camera.get_picture("Color"))[:, :, :3]


def _enable_gpu_physics(asset_root):
    """Load the explicitly installed native library; never auto-download in runs."""
    import ctypes
    import sapien.physx as physx
    if physx.is_gpu_enabled():
        return
    library = Path(asset_root) / "physx" / physx.version() / "libPhysXGpu_64.so"
    if not library.is_file():
        raise RuntimeError("Missing project-local PhysX GPU library; run scripts/setup/setup_maniskill.sh --cuda")
    ctypes.CDLL("libcuda.so", ctypes.RTLD_GLOBAL)
    ctypes.CDLL(str(library), ctypes.RTLD_LOCAL)
    # Same native entry point used by SAPIEN 3.0.3's public enable_gpu(). The
    # public wrapper otherwise downloads to ~/.sapien with no network timeout.
    physx._enable_gpu()


def run(spec, emit, record, *, media=None):
    """Run a registered task with its own robot, controller, rewards and horizon."""
    task = task_metadata(spec.get("task", spec.get("task_id")))
    policy = spec.get("policy", spec.get("policy_id", "random"))
    if policy not in {"random", "zero"}:
        raise ValueError("ManiSkill currently supports random/zero policies; model inference needs a compatible robot adapter")
    for key in ("episodes", "max_steps"):
        if isinstance(spec[key], bool) or not isinstance(spec[key], int) or spec[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('sapien')
    os.environ.setdefault("MS_ASSET_DIR", str(ASSET_ROOT))
    os.environ.setdefault("MPLCONFIGDIR", str(ROOT / ".cache/matplotlib"))
    asset_root = Path(os.environ["MS_ASSET_DIR"])
    missing = missing_assets(task, asset_root, spec.get("robot_id"))
    if missing:
        raise RuntimeError(f"Missing assets for {task['id']}: {', '.join(missing)}. Run scripts/setup/setup_maniskill.sh --assets {task['id']}")
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401  # register native tasks
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    if importlib.metadata.version("mani-skill") != VERSION:
        raise RuntimeError(f"ManiSkill {VERSION} is required by the pinned benchmark catalog")
    if task["native_id"] not in REGISTERED_ENVS:
        raise RuntimeError(f"Native task is absent from this ManiSkill installation: {task['native_id']}")
    _verify_native_task(task, REGISTERED_ENVS[task["native_id"]])
    for package in task.get("required_packages", []):
        if importlib.util.find_spec(package) is None:
            raise RuntimeError(f"Missing task dependency {package}; run scripts/setup/setup_maniskill.sh")
    from local_platform.native.allocated_resources import cpu_threads
    threads = cpu_threads()
    if threads is not None:
        torch.set_num_threads(threads)
    cuda_available = torch.cuda.is_available()
    rendering = bool(media is not None and media.enabled)
    kwargs = _make_kwargs(task, spec, rendering, cuda_available)
    if kwargs["sim_backend"] == "physx_cuda":
        _enable_gpu_physics(asset_root)
    # An evaluation worker must never silently download assets or block on stdin.
    # Asset installation is performed only by the explicit setup command.
    def reject_download(message):
        raise RuntimeError(f"Missing ManiSkill asset: {message}. Run scripts/setup/setup_maniskill.sh --assets {task['id']}")
    previous_prompt = download_asset.prompt_yes_no
    download_asset.prompt_yes_no = reject_download
    env = None
    episodes, trajectory = [], []
    horizon = min(spec["max_steps"], task["max_episode_steps"])
    try:
        env = gym.make(task["native_id"], **kwargs)
        native = env.unwrapped
        for episode in range(spec["episodes"]):
            seed = spec["seed"] + episode
            observation, info = env.reset(seed=seed)
            env.action_space.seed(seed)
            record(trajectory, episode, 0, _observation_values(observation))
            if rendering:
                media.start_episode(episode + 1)
                if media.should_capture(0):
                    media.capture(_render_frame(env, cuda_available), step=0, simulation_time=0)
            total, success_once, success_at_end = 0.0, None, None
            terminated = truncated = False
            for step in range(1, horizon + 1):
                action = env.action_space.sample() if policy == "random" else _zero_action(env.action_space)
                observation, reward, native_terminated, native_truncated, info = env.step(action)
                total += float(_scalar(reward))
                if not math.isfinite(total):
                    raise RuntimeError("Non-finite ManiSkill reward")
                terminated = bool(_scalar(native_terminated))
                truncated = bool(_scalar(native_truncated)) or step == horizon
                if "success" in info:
                    success_at_end = bool(_scalar(info["success"]))
                    success_once = bool(success_once) or success_at_end
                record(trajectory, episode, step, _observation_values(observation))
                sim_time = step / native.control_freq
                if rendering and media.should_capture(sim_time):
                    media.capture(_render_frame(env, cuda_available), step=step, simulation_time=sim_time)
                failed = bool(_scalar(info["fail"])) if "fail" in info else False
                terminal_without_success = terminated and "success" not in info
                if step % max(1, horizon // 20) == 0 or truncated or failed or terminal_without_success:
                    emit("progress", episode=episode+1, episodes=spec["episodes"], step=step, max_steps=horizon,
                         reward=total, progress=(episode + step/horizon)/spec["episodes"])
                # Evaluate over the task horizon so success_once and success_at_end
                # remain distinct (e.g. briefly stacking, then dropping the cube).
                if truncated or failed or terminal_without_success:
                    break
            item = {"episode": episode+1, "seed": seed, "reward": total, "steps": step,
                    "success": success_once, "success_once": success_once, "success_at_end": success_at_end,
                    "terminated": terminated, "truncated": truncated}
            episodes.append(item)
            emit("episode", **item)
            if rendering:
                media.end_episode()
        details = {"suite": task["suite"], "native_task_id": task["native_id"], "robot": task["default_robot"] if not spec.get("robot_id") else spec["robot_id"],
                   "controller": native.agent.control_mode, "sim_backend": kwargs["sim_backend"],
                   "render_backend": kwargs["render_backend"], "observation_mode": kwargs["obs_mode"], "reward_mode": kwargs["reward_mode"],
                   "native_max_episode_steps": task["max_episode_steps"], "effective_max_episode_steps": horizon,
                   "catalog_version": VERSION, "task_source_sha256": task["source_sha256"],
                   "render_readback": ("native" if cuda_available else "sapien_get_picture_cpu") if rendering else None,
                   "success_definition": "success_once: native info.success at any executed step; success_at_end: native info.success at the final executed step. Success alone does not end evaluation before its horizon.",
                   "evaluation_scope": "Native task execution with random/zero baseline; not a trained-model benchmark score."}
    finally:
        try:
            if env is not None:
                env.close()
        finally:
            download_asset.prompt_yes_no = previous_prompt
    versions = {name: importlib.metadata.version(name) for name in ("mani-skill", "sapien", "torch", "gymnasium")}
    return episodes, trajectory, versions, details


def _download_cached_archive(url, destination, checksum=None):
    """Resume official archives and verify SHA-256 where the source supplies it."""
    import shutil
    import urllib.request
    import zipfile
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if checksum is None and url.startswith("https://huggingface.co/datasets/"):
        from huggingface_hub import get_hf_file_metadata
        etag = get_hf_file_metadata(url, timeout=60).etag
        if etag and re.fullmatch(r"[0-9a-f]{64}", etag):
            checksum = etag
    if destination.is_file() and not destination.with_name(destination.name + ".aria2").exists():
        if checksum:
            with destination.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == checksum:
                    return destination
        elif zipfile.is_zipfile(destination):
            with zipfile.ZipFile(destination) as archive:
                if archive.testzip() is None:
                    return destination
    aria2 = shutil.which("aria2c")
    if aria2:
        command = [aria2, "--no-conf=true", "--no-netrc=true", "--continue=true", "-x16", "-s16",
                   "--min-split-size=4M", "--file-allocation=none", "--auto-file-renaming=false",
                   "--allow-overwrite=false", "--check-integrity=true", "--timeout=120",
                   "--connect-timeout=60", "--max-tries=5", "--retry-wait=5",
                   "--auto-save-interval=10", "--summary-interval=0", "--quiet=true",
                   "--dir", str(destination.parent), "--out", destination.name]
        if checksum:
            command.append(f"--checksum=sha-256={checksum}")
        result = subprocess.run([*command, url], timeout=3600, env=allowed_environment())
        if result.returncode == 13 and destination.exists():
            # GitHub codeload has no length/range support. A partial archive
            # from another transport must be restarted, not falsely resumed.
            command[command.index("--allow-overwrite=false")] = "--allow-overwrite=true"
            result = subprocess.run([*command, url], timeout=3600, env=allowed_environment())
        result.check_returncode()
    else:
        # The optional accelerator does not change the native asset source.
        with urllib.request.urlopen(url, timeout=60) as response, destination.open("wb") as output:
            shutil.copyfileobj(response, output)
    if checksum:
        with destination.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != checksum:
            raise RuntimeError(f"Official asset SHA-256 mismatch: {destination.name}")
    return destination


def install_assets(selection):
    """Explicit installation entry point used by scripts/setup/setup_maniskill.sh."""
    os.environ.setdefault("MS_ASSET_DIR", str(ASSET_ROOT))
    # HTTP supports resumable partial files. Xet can stall on networks where
    # its CAS endpoint is inaccessible; users may explicitly re-enable it.
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_XET_HIGH_PERFORMANCE", "1")
    os.environ.setdefault("HF_XET_CACHE", str(HF_CACHE_ROOT / "xet"))
    import mani_skill.envs  # noqa: F401
    from mani_skill.utils import assets, download_asset
    from collections import Counter
    from dataclasses import replace
    from threading import Lock
    from urllib.error import URLError
    from urllib.parse import urlparse
    import socket
    socket.setdefaulttimeout(60)
    selected = catalog()["tasks"] if selection == "all" else [task_metadata(selection)]
    required = {}
    for task in selected:
        for item in task["required_assets"]:
            required[item["id"]] = item
        # "all" installs supported alternative robots as well as task defaults.
        if selection == "all":
            for robot_assets in task["robot_assets"].values():
                for item in robot_assets:
                    required[item["id"]] = item
    host_failures, host_lock = Counter(), Lock()

    def install_one(asset_id, item):
        path = Path(os.environ["MS_ASSET_DIR"]) / item["path"]
        if _asset_present(path):
            print(f"Already available: {asset_id}", flush=True)
            return
        print(f"Downloading required asset: {asset_id}", flush=True)
        source = assets.DATA_SOURCES[asset_id]
        host = urlparse(source.url or "").hostname
        with host_lock:
            if host and host_failures[host] >= 3:
                raise RuntimeError(f"{asset_id}: download host {host} already failed for three independent assets; retry setup after it recovers")
        marker = path.with_name(path.name + ".sim-platform-incomplete")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("Asset installation is incomplete.\n")
        try:
            # Preserve native checksum/extraction while adding resumable ranges.
            # Leave the unavailable UCSD host on its bounded native retry path.
            if source.url and host in {"huggingface.co", "github.com"}:
                archive = DOWNLOAD_ROOT / (asset_id.replace("/", "_") + ".zip")
                _download_cached_archive(source.url, archive, source.checksum)
                source = replace(source, url=archive.absolute().as_uri())
            download_asset.download(source, verbose=False)
            marker.unlink(missing_ok=True)
            if not _asset_present(path):
                raise RuntimeError(f"Asset download did not create expected data: {path}")
        except Exception as exc:
            marker.write_text("Asset installation failed; rerun setup before evaluation.\n")
            if host and (isinstance(exc, (URLError, TimeoutError)) or type(exc).__name__ in {"ReadTimeout", "ConnectTimeout", "ConnectError", "RemoteProtocolError"}):
                with host_lock:
                    host_failures[host] += 1
            if path.is_dir():
                (path / ".sim-platform-incomplete").write_text("Asset installation failed; rerun setup before evaluation.\n")
            raise RuntimeError(f"{asset_id}: {type(exc).__name__}: {exc}") from exc
        print(f"Installed required asset: {asset_id}", flush=True)

    from concurrent.futures import ThreadPoolExecutor, as_completed
    failures = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(install_one, asset_id, item) for asset_id, item in sorted(required.items())]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                failures.append(str(exc))
                print(f"Asset failed (continuing independent downloads): {exc}", flush=True)
    if failures:
        raise RuntimeError("Some required assets could not be installed:\n" + "\n".join(failures))


def install_gpu_libraries():
    """Install SAPIEN's pinned PhysX library separately from its download cache."""
    import platform
    import zipfile
    import sapien.physx as physx
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "AMD64"}:
        raise RuntimeError("The project GPU installer supports Linux x86_64")
    directory = Path(os.environ.get("MS_ASSET_DIR", str(ASSET_ROOT))) / "physx" / physx.version()
    directory.mkdir(parents=True, exist_ok=True)
    library = directory / "libPhysXGpu_64.so"
    if library.is_file():
        return
    url = f"https://github.com/sapien-sim/physx-precompiled/releases/download/{physx.version()}/linux-so.zip"
    archive = DOWNLOAD_ROOT / "physx" / physx.version() / "linux-so.zip"
    print(f"Downloading native PhysX GPU library: {url}", flush=True)
    _download_cached_archive(url, archive)
    with zipfile.ZipFile(archive) as zipped:
        for member in zipped.infolist():
            if not (directory / member.filename).resolve().is_relative_to(directory.resolve()):
                raise RuntimeError("Unsafe path in PhysX archive")
        zipped.extractall(directory)
    if not library.is_file():
        raise RuntimeError("PhysX GPU archive did not contain the required native library")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", help="Native task ID or all; downloads assets, not demonstrations")
    parser.add_argument("--gpu-libraries", action="store_true")
    args = parser.parse_args()
    if args.gpu_libraries:
        install_gpu_libraries()
    if args.assets:
        install_assets(args.assets)
    if not args.assets and not args.gpu_libraries:
        parser.error("Specify --assets TASK_ID|all or --gpu-libraries")
