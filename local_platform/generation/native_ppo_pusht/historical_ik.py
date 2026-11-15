"""Explicit historical position-control binding for the published PushT policy.

The task, physics, reset and action preprocessing remain ManiSkill 3.0.1. Only
the position IK call uses the unchanged official demonstration-era method.
This is a declared component compatibility binding, not a historical runtime.
"""
from __future__ import annotations

import ast
import hashlib
from contextlib import contextmanager
from pathlib import Path
from types import MethodType

from ..maniskill_shared.ppo_assets import _file, _regular

REVISION = 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'
SOURCE_DIRECTORY = '.runtimes/sources/maniskill-pusht-controller/' + REVISION
SOURCES = {
    'pd_ee_pose.py': {'bytes': 11464,
        'sha256': '324405d63a4d683e5036caccec93a25a2ff069048c7f3eefc3c8d707858afd0e',
        'upstream_path': 'mani_skill/agents/controllers/pd_ee_pose.py'},
    'kinematics.py': {'bytes': 8038,
        'sha256': '7f7a90a7c898e27a629618cbcc2b536d25feb9c8743c9e46b4882b8a39917e96',
        'upstream_path': 'mani_skill/agents/controllers/utils/kinematics.py'},
}
SYMBOL = 'Kinematics.compute_ik: GPU delta branch, pos_only=True'


def source_identity(runtime_root, *, fresh=False):
    root = Path(runtime_root).absolute()
    files = {}
    for name, expected in SOURCES.items():
        bound = _file(root / SOURCE_DIRECTORY / name, root, fresh)
        if bound['sha256'] != expected['sha256'] or bound['size_bytes'] != expected['bytes']:
            raise ValueError('PushT historical controller source differs from its fixed official revision')
        files[name] = bound
    return {'schema_version': 'maniskill-pusht-position-controller.v1',
            'revision': REVISION, 'symbol': SYMBOL, 'files': files}


def load_compute_ik(binding, torch):
    """Compile the exact hash-verified method, without executing module imports."""
    if (binding.get('revision') != REVISION or binding.get('symbol') != SYMBOL
            or set(binding.get('files', {})) != set(SOURCES)):
        raise ValueError('PushT historical controller binding differs')
    bodies = {}
    for name, expected in SOURCES.items():
        entry = binding['files'][name]
        path = Path(entry['path']).absolute()
        _regular(path, path.parent)
        if path.stat().st_size != expected['bytes']:
            raise ValueError('PushT historical controller source size differs')
        body = path.read_bytes()
        if (len(body) != expected['bytes'] or hashlib.sha256(body).hexdigest() != expected['sha256']
                or entry['sha256'] != expected['sha256'] or entry['size_bytes'] != expected['bytes']):
            raise ValueError('PushT historical controller source SHA256 differs')
        bodies[name] = body
    path = binding['files']['kinematics.py']['path']
    tree = ast.parse(bodies['kinematics.py'], filename=path)
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Kinematics']
    methods = ([node for node in classes[0].body if isinstance(node, ast.FunctionDef)
                and node.name == 'compute_ik'] if len(classes) == 1 else [])
    if len(methods) != 1:
        raise ValueError('PushT official historical IK definition is missing or duplicated')
    module = ast.Module(body=[ast.ImportFrom(module='__future__',
        names=[ast.alias(name='annotations')], level=0), methods[0]], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {'__name__': 'maniskill_official_pusht_ik_' + REVISION, 'torch': torch}
    exec(compile(module, path, 'exec'), namespace)
    return namespace['compute_ik']


@contextmanager
def bind_position_ik(native, binding, torch, compute_ik):
    """Bind one reset environment's solver; never patch the installed class."""
    from mani_skill.agents.controllers.utils.kinematics import Kinematics

    arm = native.agent.controller.controllers['arm']
    solver = arm.kinematics
    if (type(solver) is not Kinematics or not solver.use_gpu_ik
            or list(solver.active_ancestor_joint_idxs) != list(range(7))
            or tuple(solver.qmask.shape) != (7,) or not bool(solver.qmask.all())
            or 'compute_ik' in vars(solver)
            or binding['revision'] != REVISION):
        raise ValueError('PushT historical position IK requires the unmodified seven-joint GPU solver')

    def position_delta(self, pose, q0, is_delta_pose=False, current_pose=None, solver_config=None):
        # Native3.0.1 has already clipped/scaled the three position actions and
        # appended zero rotation. The historical position-only branch consumes
        # exactly those three position deltas; it imposes no orientation target.
        if (not is_delta_pose or tuple(pose.shape) != (1, 6) or tuple(q0.shape) != (1, 7)
                or pose.dtype != torch.float32 or q0.dtype != torch.float32
                or not bool(torch.isfinite(pose).all()) or not bool(torch.isfinite(q0).all())
                or bool((pose[:, 3:] != 0).any())
                or solver_config != {'type': 'levenberg_marquardt', 'alpha': 1.0}):
            raise ValueError('PushT historical position IK received a different native delta contract')
        result = compute_ik(self, None, q0, pos_only=True, action=pose[:, :3], use_delta_ik_solver=True)
        if (tuple(result.shape) != (1, 7) or result.dtype != q0.dtype
                or not bool(torch.isfinite(result).all())):
            raise ValueError('PushT historical IK returned invalid joint targets')
        return result

    solver.compute_ik = MethodType(position_delta, solver)
    try:
        yield
    finally:
        del solver.compute_ik
