"""Command/workspace semantics only: no engine, model or quality claims."""
from pathlib import Path

import pytest

from local_platform.robodojo.contracts import ASSET_REVISION
from local_platform.robodojo.native import invocation, prepare_workspace


@pytest.fixture
def project(tmp_path):
    source = tmp_path / '.runtimes/sources/robodojo-source'
    source.mkdir(parents=True)
    assets = tmp_path / '.runtimes/assets/robodojo' / ASSET_REVISION / 'Assets'
    assets.mkdir(parents=True)
    (source / 'Assets').symlink_to(assets, target_is_directory=True)
    for name in ('env_cfg', 'src', 'XPolicyLab'):
        (source / name).mkdir()
        (source / name / 'marker').write_text('fixed source')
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
    for name in ('env_cfg', 'src', 'XPolicyLab'):
        assert (output / name).is_symlink()
        assert (output / name / 'marker').read_text() == 'fixed source'
    assert not (Path(command['source']) / 'eval_result').exists()
    with pytest.raises(FileExistsError):
        prepare_workspace(command)


def test_wrong_asset_binding_is_rejected(project):
    link = project / '.runtimes/sources/robodojo-source/Assets'
    link.unlink()
    link.symlink_to(project, target_is_directory=True)
    with pytest.raises(ValueError, match='Assets binding'):
        spec(project)
