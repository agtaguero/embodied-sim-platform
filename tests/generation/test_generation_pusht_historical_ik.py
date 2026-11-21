"""Controller binding tests; fixtures are never native acceptance evidence."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation.maniskill_shared import pusht_position_ik as ik
from local_platform.generation.native_ppo_pusht import assets
from scripts.setup import prepare_pusht_position_controller as installer


@pytest.fixture
def sources(tmp_path, monkeypatch):
    bodies = {
        'pd_ee_pose.py': b'# Controller source fixture, not official code.\n',
        'kinematics.py': b'''raise AssertionError("module-level code must not run")
class Kinematics:
    def compute_ik(self, target_pose: Pose, q0: torch.Tensor,
                   pos_only=False, action=None, use_delta_ik_solver=False):
        self.calls.append((target_pose, pos_only, action.copy(), use_delta_ik_solver))
        return q0 + 0.125
''',
    }
    fixed = {name: {'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(),
                    'upstream_path': ik.SOURCES[name]['upstream_path']} for name, body in bodies.items()}
    monkeypatch.setattr(ik, 'SOURCES', fixed)
    directory = tmp_path / ik.SOURCE_DIRECTORY
    directory.mkdir(parents=True)
    for name, body in bodies.items():
        (directory / name).write_bytes(body)
    return tmp_path, ik.source_identity(tmp_path, fresh=True)


def test_frozen_source_identity_reads_actual_bytes_and_loader_ignores_module_side_effects(sources):
    root, binding = sources
    method = ik.load_compute_ik(binding, NS())
    assert method.__name__ == 'compute_ik'
    path = Path(binding['files']['pd_ee_pose.py']['path'])
    body = path.read_bytes()
    path.write_bytes(b'!' + body[1:])
    with pytest.raises(ValueError, match='fixed official revision'):
        ik.source_identity(root, fresh=True)
    with pytest.raises(ValueError, match='SHA256'):
        ik.load_compute_ik(binding, NS())


@pytest.mark.parametrize('damage', ['revision', 'symbol', 'digest', 'size', 'symlink'])
def test_changed_binding_or_source_path_cannot_execute(sources, damage):
    _, original = sources
    binding = deepcopy(original)
    entry = binding['files']['kinematics.py']
    if damage == 'revision':
        binding['revision'] = 'other'
    elif damage == 'symbol':
        binding['symbol'] = 'other'
    elif damage == 'digest':
        entry['sha256'] = '0' * 64
    elif damage == 'size':
        entry['size_bytes'] += 1
    else:
        path = Path(entry['path'])
        target = path.with_name('linked-source.py')
        path.rename(target)
        path.symlink_to(target)
    with pytest.raises(ValueError):
        ik.load_compute_ik(binding, NS())


@pytest.fixture
def native(monkeypatch):
    class Kinematics:
        use_gpu_ik = True
        active_ancestor_joint_idxs = list(range(7))
        qmask = np.ones(7, dtype=bool)

        def __init__(self):
            self.calls = []

        def compute_ik(self, *args, **kwargs):
            return 'original'

    monkeypatch.setitem(sys.modules, 'mani_skill.agents.controllers.utils.kinematics', NS(Kinematics=Kinematics))
    solver = Kinematics()
    env = NS(agent=NS(controller=NS(controllers={'arm': NS(kinematics=solver)})))
    return env, solver, Kinematics


@pytest.mark.parametrize('exception', [False, True])
def test_binding_is_instance_only_passes_position_delta_unchanged_and_restores_on_error(sources, native, exception):
    _, binding = sources
    env, solver, klass = native
    torch = NS(float32=np.dtype('float32'), isfinite=np.isfinite)
    method = ik.load_compute_ik(binding, torch)
    original = klass.compute_ik
    pose = np.array([[.1, -.02, .03, 0., 0., 0.]], dtype=np.float32)
    q0 = np.zeros((1, 7), dtype=np.float32)
    before = pose.copy()

    def run():
        with ik.bind_position_ik(env, binding, torch, method):
            assert klass.compute_ik is original and klass().compute_ik() == 'original'
            actual = solver.compute_ik(pose, q0, is_delta_pose=True,
                                       solver_config={'type': 'levenberg_marquardt', 'alpha': 1.0})
            np.testing.assert_array_equal(actual, q0 + .125)
            np.testing.assert_array_equal(pose, before)
            assert solver.calls[0][0] is None and solver.calls[0][1] and solver.calls[0][3]
            np.testing.assert_array_equal(solver.calls[0][2], pose[:, :3])
            if exception:
                raise RuntimeError('candidate stopped')

    if exception:
        with pytest.raises(RuntimeError, match='candidate stopped'):
            run()
    else:
        run()
    assert 'compute_ik' not in vars(solver) and klass.compute_ik is original
    assert solver.compute_ik() == 'original'


@pytest.mark.parametrize('damage', ['rotation', 'shape', 'qpos', 'nonfinite', 'absolute', 'solver', 'dtype'])
def test_bridge_refuses_other_native_action_contracts(sources, native, damage):
    _, binding = sources
    env, solver, _ = native
    torch = NS(float32=np.dtype('float32'), isfinite=np.isfinite)
    method = ik.load_compute_ik(binding, torch)
    pose = np.zeros((1, 6), dtype=np.float32)
    q0 = np.zeros((1, 7), dtype=np.float32)
    kwargs = {'is_delta_pose': True, 'solver_config': {'type': 'levenberg_marquardt', 'alpha': 1.0}}
    if damage == 'rotation': pose[0, 3] = .01
    elif damage == 'shape': pose = pose[:, :3]
    elif damage == 'qpos': q0 = np.zeros((1, 9), dtype=np.float32)
    elif damage == 'nonfinite': pose[0, 0] = np.nan
    elif damage == 'absolute': kwargs['is_delta_pose'] = False
    elif damage == 'solver': kwargs['solver_config']['alpha'] = .5
    elif damage == 'dtype': pose = pose.astype(np.float64)
    with ik.bind_position_ik(env, binding, torch, method):
        with pytest.raises(ValueError, match='different native delta contract'):
            solver.compute_ik(pose, q0, **kwargs)
    assert not solver.calls


@pytest.mark.parametrize('damage', ['cpu', 'partial_joints', 'joint_order', 'already_bound'])
def test_incompatible_or_already_modified_solver_is_not_rebound(sources, native, damage):
    _, binding = sources
    env, solver, _ = native
    if damage == 'cpu': solver.use_gpu_ik = False
    elif damage == 'partial_joints': solver.qmask = np.array([True] * 6 + [False])
    elif damage == 'joint_order': solver.active_ancestor_joint_idxs = list(reversed(range(7)))
    else: solver.compute_ik = lambda: 'other'
    with pytest.raises(ValueError, match='unmodified seven-joint GPU solver'):
        with ik.bind_position_ik(env, binding, NS(), lambda: None):
            pytest.fail('Incompatible controller was installed')


def test_position_recipe_has_new_identity_and_unaffected_modes_keep_their_ids():
    assert assets.MODES['pd_ee_delta_pos']['recipe_id'].endswith('.pd_ee_delta_pos.v2')
    assert assets.MODES['pd_ee_delta_pose']['recipe_id'].endswith('.pd_ee_delta_pose.v1')
    assert assets.MODES['pd_joint_delta_pos']['recipe_id'].endswith('.pd_joint_delta_pos.v1')


def test_repository_source_lock_matches_executable_pins():
    root = Path(__file__).resolve().parents[2]
    lock = json.loads((root / 'config/runtime-specs/maniskill/pusht-position-controller.json').read_text())
    assert lock['revision'] == ik.REVISION and lock['sources'] == ik.SOURCES
    assert lock['runtime_directory'] == ik.SOURCE_DIRECTORY


def test_offline_source_install_is_independent_idempotent_and_never_overwrites_damage(sources, tmp_path, monkeypatch):
    monkeypatch.setattr(installer, 'SOURCES', ik.SOURCES)
    _, binding = sources
    source = Path(binding['files']['kinematics.py']['path']).parent
    runtime = tmp_path / 'new-runtime'
    installed = installer.install(source, runtime)
    assert installer.install(source, runtime) == installed
    for name in ik.SOURCES:
        original = source / name
        copied = runtime / ik.SOURCE_DIRECTORY / name
        assert copied.read_bytes() == original.read_bytes()
        assert copied.stat().st_ino != original.stat().st_ino
    copied = runtime / ik.SOURCE_DIRECTORY / 'kinematics.py'
    copied.write_bytes(b'x' * copied.stat().st_size)
    with pytest.raises(ValueError, match='fixed official revision'):
        installer.install(source, runtime)
    assert copied.read_bytes() == b'x' * copied.stat().st_size


def test_offline_source_install_checks_all_inputs_before_creating_destination(sources, tmp_path, monkeypatch):
    monkeypatch.setattr(installer, 'SOURCES', ik.SOURCES)
    _, binding = sources
    source = Path(binding['files']['kinematics.py']['path']).parent
    (source / 'pd_ee_pose.py').unlink()
    destination = tmp_path / 'missing-input-runtime'
    with pytest.raises(ValueError, match='differs from fixed official source'):
        installer.install(source, destination)
    assert not destination.exists()


def test_concurrent_source_install_reuses_published_controller(sources, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    monkeypatch.setattr(installer, 'SOURCES', ik.SOURCES)
    _, binding = sources
    source = Path(binding['files']['kinematics.py']['path']).parent
    target = tmp_path / 'shared-runtime'
    copied = Barrier(2)
    copy = installer.shutil.copyfile
    def stage(src, dst):
        result = copy(src, dst)
        if src.name == 'kinematics.py':
            copied.wait(timeout=5)
        return result
    monkeypatch.setattr(installer.shutil, 'copyfile', stage)
    with ThreadPoolExecutor(max_workers=2) as pool:
        installs = [pool.submit(installer.install, source, target) for _ in range(2)]
        assert [job.result() for job in installs] == [ik.source_identity(target, fresh=True)] * 2
