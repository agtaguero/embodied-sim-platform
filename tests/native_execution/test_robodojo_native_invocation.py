"""Command/workspace semantics only: no engine, model or quality claims."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

from local_platform.robodojo.contracts import ASSET_REVISION
from local_platform.robodojo.native import invocation, policy_invocation, prepare_workspace


@pytest.fixture
def project(tmp_path):
    source = tmp_path / '.runtimes/sources/robodojo-source'
    source.mkdir(parents=True)
    assets = tmp_path / '.runtimes/assets/robodojo' / ASSET_REVISION / 'Assets'
    assets.mkdir(parents=True)
    (source / 'Assets').symlink_to(assets, target_is_directory=True)
    for name in ('env_cfg', 'src', 'XPolicyLab', 'env', 'task', 'utils'):
        (source / name).mkdir()
        (source / name / 'marker').write_text('fixed source')
    shell = source / 'scripts/eval_policy.sh'
    shell.parent.mkdir()
    shell.write_text('export CUDA_VISIBLE_DEVICES="${device_id}"\npython -u src/eval_client/main.py --num_envs "$num_envs" "$@"\n')
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    subprocess.run(['git', '-C', str(source), 'add', 'scripts/eval_policy.sh'], check=True)
    subprocess.run(['git', '-C', str(source), '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                    'commit', '-qm', 'fixed shell'], check=True)
    return tmp_path


def spec(project, **fields):
    return invocation(project, project / '.local-data/test-run', task='stack_bowls', seed=0,
                      run_id='fixture-run', policy_port=6010, **fields)


def test_native_command_runs_upstream_shell_with_native_budget(project):
    command = spec(project)
    argv = command['argv']
    assert argv[9].endswith('/scripts/eval_policy.sh')
    assert argv[8] == 'native'
    assert '--max_steps' not in argv and '--warmup' not in argv
    assert command['requested_cases'] == command['native_cases'] == 25
    assert command['native_step_limit'] == 800 and not command['official_score_available']
    assert command['result_directory'].endswith('/stack_bowls/Pi_05/arx_x5/0_sim-platform/fixture-run')
    assert argv[argv.index('--device_id') + 1] == '0'


def test_custom_budget_is_explicit_without_changing_action_limit(project):
    command = spec(project, episodes=1)
    assert command['argv'][8] == '1' and command['budget_kind'] == 'custom'
    assert command['requested_cases'] == 1 and command['native_cases'] == 25
    assert command['native_step_limit'] == 800


@pytest.mark.parametrize('episodes', [0, 26, True, 1.5])
def test_invalid_budget_never_creates_workspace(project, episodes):
    with pytest.raises(ValueError):
        spec(project, episodes=episodes)
    assert not (project / '.local-data').exists()


def test_workspace_preserves_sources_and_cannot_reuse_old_output(project):
    command = spec(project)
    prepare_workspace(command)
    output = Path(command['cwd'])
    for name in ('env_cfg', 'src', 'XPolicyLab', 'env', 'task', 'utils'):
        assert (output / name).is_symlink()
        assert (output / name / 'marker').read_text() == 'fixed source'
    shell = (output / 'scripts/eval_policy.sh').read_text()
    assert '${SIM_PLATFORM_ASSIGNED_GPU:?GPU lease required}' in shell
    assert 'local_platform.native.allocated_entry --renderer kit' in shell
    assert 'export CUDA_VISIBLE_DEVICES="${device_id}"' in (Path(command['source']) / 'scripts/eval_policy.sh').read_text()
    # USD normalizes env/../Assets lexically before opening robot references.
    assert (output / 'Assets').resolve(strict=True) == (Path(command['source']) / 'Assets').resolve(strict=True)
    assert not (Path(command['source']) / 'eval_result').exists()
    with pytest.raises(FileExistsError):
        prepare_workspace(command)


def test_serial_protocol_overrides_only_the_private_launch_command(project):
    command = spec(project, serial=True)
    prepare_workspace(command)
    assert '--num_envs 1' in (Path(command['cwd']) / 'scripts/eval_policy.sh').read_text()
    assert '--num_envs "$num_envs"' in (Path(command['source']) / 'scripts/eval_policy.sh').read_text()


def test_paired_workspace_runs_the_action_observer_inside_the_device_boundary(project):
    from local_platform.robodojo import action_evidence

    command = spec(project, serial=True)
    prepare_workspace({**command, "paired": True})
    script = (Path(command["cwd"]) / "scripts/eval_policy.sh").read_text()
    argv = shlex.split(script.splitlines()[1])
    assert argv[:7] == ["python", "-u", "-m", "local_platform.native.allocated_entry",
                        "--renderer", "kit", action_evidence.__file__]
    assert argv[7:9] == ["--num_envs", "1"]


def test_wrong_asset_binding_is_rejected(project):
    link = project / '.runtimes/sources/robodojo-source/Assets'
    link.unlink()
    link.symlink_to(project, target_is_directory=True)
    with pytest.raises(ValueError, match='Assets binding'):
        spec(project)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_policy_bootstrap_selects_own_environment_and_removes_inherited_python(project, seed):
    root = Path(__file__).resolve().parents[2]
    helper = project / 'scripts/lib/runtime_paths.sh'
    helper.parent.mkdir(parents=True)
    shutil.copyfile(root / 'scripts/lib/runtime_paths.sh', helper)
    python = project / '.runtimes/envs/policy-robodojo-pi05/bin/python'
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    runtime = project / 'config/runtime-specs/policy-robodojo-pi05/runtime.py'
    runtime.parent.mkdir(parents=True)
    runtime.write_text("import json,os,sys; print(json.dumps({'args':sys.argv,'env':{key:os.getenv(key) for key in "
                       "('PATH','PYTHONPATH','PYTHONHOME','VIRTUAL_ENV','CONDA_PREFIX','PYTHONNOUSERSITE','CUDA_VISIBLE_DEVICES')}}))")
    command = policy_invocation(project, project / 'checkpoint', task='stack_bowls', policy_port=6010, seed=seed)
    env = {**os.environ, 'PYTHONHOME': '/foreign/python', 'PYTHONPATH': '/foreign/packages',
           'VIRTUAL_ENV': '/foreign/env', 'CONDA_PREFIX': '/foreign/conda',
           'SIM_PLATFORM_ASSIGNED_GPU': 'GPU-allocated', 'CUDA_VISIBLE_DEVICES': 'GPU-allocated'}
    result = json.loads(subprocess.check_output(command, env=env, text=True, timeout=10))
    assert result['env']['PATH'].split(':')[0] == str(python.parent)
    assert result['env']['PYTHONPATH'] == str(project)
    assert result['env']['PYTHONHOME'] is result['env']['VIRTUAL_ENV'] is result['env']['CONDA_PREFIX'] is None
    assert result['env']['PYTHONNOUSERSITE'] == '1'
    assert result['args'][1:] == ['serve', '--project-root', str(project), '--checkpoint', str(project / 'checkpoint'),
                                  '--task', 'stack_bowls', '--seed', str(seed), '--port', '6010']
    assert result['env']['CUDA_VISIBLE_DEVICES'] == 'GPU-allocated'


@pytest.mark.parametrize('seed', [0, 1, 2])
def test_official_server_receives_matched_training_configuration(tmp_path, monkeypatch, seed):
    import importlib.util
    from types import SimpleNamespace

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location('robodojo_policy_runtime',
        root / 'config/runtime-specs/policy-robodojo-pi05/runtime.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    source = tmp_path / 'source'
    deploy = source / 'XPolicyLab/policy/Pi_05/deploy.yml'
    deploy.parent.mkdir(parents=True)
    deploy.write_text(json.dumps({'train_config_name': 'obsolete-default'}))
    checkpoint = tmp_path / 'checkpoint'
    for name in ('params/_METADATA', 'params/manifest.ocdbt', 'assets/arx_x5_sim/norm_stats.json'):
        path = checkpoint / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('fixture')
    monkeypatch.setattr(runtime, 'setup_paths', lambda *_: None)
    monkeypatch.setattr(runtime, 'bind_local_inputs', lambda _: None)
    seen = []
    def policy_factory():
        return SimpleNamespace(_rng=0)
    policy_config = SimpleNamespace(create_trained_policy=policy_factory)
    monkeypatch.setitem(sys.modules, 'openpi.policies', SimpleNamespace(policy_config=policy_config))
    monkeypatch.setitem(sys.modules, 'jax', SimpleNamespace(random=SimpleNamespace(key=lambda value: ('key', value))))
    def serve(cfg):
        seen.append(cfg)
        policy = policy_config.create_trained_policy()
        assert policy._rng == ('key', (seed + 1) % 3)
    monkeypatch.setitem(sys.modules, 'setup_policy_server', SimpleNamespace(main=serve))
    monkeypatch.setitem(sys.modules, 'yaml', SimpleNamespace(safe_load=json.loads))
    for key in ('XLA_PYTHON_CLIENT_MEM_FRACTION', 'CUDA_VISIBLE_DEVICES', 'JAX_PLATFORMS'):
        monkeypatch.setenv(key, 'fixture')
    monkeypatch.setenv('SIM_PLATFORM_ASSIGNED_GPU', 'fixture')
    runtime.serve(SimpleNamespace(checkpoint=checkpoint, seed=seed, policy_seed=(seed + 1) % 3, task='stack_bowls', port=6010),
                  tmp_path, source)
    assert seen[0]['train_config_name'] == f'pi05_base_aloha_full_sim_arx-x5_seed_{seed}'
    assert policy_config.create_trained_policy is policy_factory
    assert seen[0]['seed'] == seed and seen[0]['model_path'] == str(checkpoint)
    assert seen[0]['action_dim'] == 14 and seen[0]['action_type'] == 'joint'


def test_native_output_uses_external_data_root_and_rejects_escape(project, tmp_path):
    data = tmp_path / 'mounted-data'
    data.mkdir()
    output = data / 'attempt'
    fields = dict(task='stack_bowls', seed=0, run_id='fixture', policy_port=6010, data_root=data)
    assert invocation(project, output, **fields)['cwd'] == str(output)
    (data / 'escape').symlink_to(tmp_path, target_is_directory=True)
    for invalid in (data, tmp_path / 'outside', data / 'escape' / 'attempt'):
        with pytest.raises(ValueError, match='private data root'):
            invocation(project, invalid, **fields)
