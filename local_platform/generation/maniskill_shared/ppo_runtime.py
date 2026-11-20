"""Fixed GPU runtime setup and deterministic official PPO rollout loop."""

from local_platform.native.cpu_resources import assigned_cpu_threads
import importlib.metadata
import os
from contextlib import contextmanager
from pathlib import Path

from ..native import CandidateStop
from .common import ManiSkillTrajectory


def verify_initialization_modules(assets, label):
    import transforms3d
    from transforms3d import euler, quaternions
    root = Path(assets['initialization_dependencies']['transforms3d']['module_root'])
    for module, filename in [(transforms3d, '__init__.py'), (euler, 'euler.py'), (quaternions, 'quaternions.py')]:
        if Path(module.__file__).resolve() != root / filename:
            raise ValueError(f'{label} PPO imported initialization dependency from a different source')


def verify_ik_modules(assets, label):
    import pytorch_kinematics as pk
    from lxml import etree
    dependencies = assets['ik_dependencies']
    if (Path(pk.__file__).resolve() != Path(dependencies['pytorch-kinematics']['module_root']) / '__init__.py'
            or Path(etree.__file__).resolve().parent != Path(dependencies['lxml']['module_root'])):
        raise ValueError(f'{label} PPO imported IK dependencies from a different installed source')


def prepare_runtime(execution, assets, *, task_id, label, runtime_paths,
                    initialization=False, ik=False, action_wrapper=False, sapien_loaders=False):
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError(f'{label} PPO runtime paths differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS

    from local_platform.runners.maniskill import _enable_gpu_physics, _verify_native_task, task_metadata
    if action_wrapper:
        from mani_skill.utils.wrappers import flatten
        if Path(flatten.__file__).resolve() != installed / 'utils/wrappers/flatten.py':
            raise ValueError(f'{label} PPO imported action wrapper from a different source')
    if sapien_loaders:
        from sapien.wrapper import actor_builder, urdf_loader
        for module, filename in [(actor_builder, 'wrapper/actor_builder.py'), (urdf_loader, 'wrapper/urdf_loader.py')]:
            if Path(module.__file__).resolve() != Path(assets['sapien_package_root']) / filename:
                raise ValueError(f'{label} PPO imported SAPIEN asset loader from a different source')
    if initialization:
        verify_initialization_modules(assets, label)
    if ik:
        verify_ik_modules(assets, label)
    _verify_native_task(task_metadata(task_id), REGISTERED_ENVS[task_id])
    if not torch.cuda.is_available():
        raise ValueError(f'{label} PPO requires GPU policy and simulation')
    torch.set_num_threads(assigned_cpu_threads())
    _enable_gpu_physics(asset_root)
    return gym, torch, download_asset


@contextmanager
def installed_assets_only(download_asset, label):
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError(f'Missing installed {label} PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download
    try:
        yield
    finally:
        download_asset.prompt_yes_no = previous_prompt


def make_environment(gym, *, task_id, robot_id, mode, horizon):
    return gym.make(task_id, robot_uids=robot_id, num_envs=1, obs_mode='state',
        control_mode=mode, reward_mode='normalized_dense', reconfiguration_freq=1,
        sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
        sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=horizon)


class PpoTrajectory(ManiSkillTrajectory):
    def retain_through_last_success(self):
        """Apply v3.0.1 process_rl_trajectories after the complete evaluation rollout."""
        self.rollout_steps = self.steps
        self.success_at_horizon = self.success_at_end
        if self.first_success_step is None:
            raise CandidateStop('native_horizon')
        last = next(i for i in range(self.steps, 0, -1) if self.frames[i]['state__native_success'])
        del self.frames[last + 1:]
        del self.times[last + 1:]
        for transitions in (self.commands, self.rewards, self.terminated, self.truncated):
            del transitions[last:]
        self.success_at_end = True

    def outcome(self):
        return {**super().outcome(), 'rollout_steps': self.rollout_steps,
                'success_at_horizon': self.success_at_horizon, 'last_success_step': self.steps}


def policy_rollout(recording, obs, policy, torch, buffer, *, policy_state, command):
    while True:
        buffer.check()
        policy_state(obs)
        with torch.no_grad():
            action = policy.actor_mean(obs)
        obs, _, _, truncated, _ = recording.step(command(action))
        if bool(truncated):
            break
    buffer.retain_through_last_success()
