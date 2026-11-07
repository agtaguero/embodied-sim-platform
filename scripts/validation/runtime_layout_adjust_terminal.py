# Derived from the preserved independent_adjust_terminal_auditor_v2.py.
# Original file SHA256: fa122e5fa77c4441a42208a4796e04746ea91da2e9fbd68477430fa6572d669f
# Only source location is a caller-authenticated parameter; math/hashes unchanged.
"""CPU-only, source-conditioned sufficient terminal predicate certificate.

Independent implementation: stdlib Fraction error envelope, no primary auditor,
provider, simulator, SAPIEN, or YAML imports. This is an episode-level component;
its caller must authenticate the supplied spec/execution against immutable
metadata, ledger, provider guarded result, and all published/worker copies.
Three reviewed semantic files are read completely on every formal call. A new
valid model/config identity requires explicit auditor review; old records never
acquire new binding through this module. No lock against concurrent writers.

Math assumptions: IEEE binary32/binary64 round-to-nearest, gradual underflow,
standard Eigen quaternion polynomial and normalization (division or reciprocal
plus multiply), no unsafe approximate reciprocal/fast-math. Headers establish
source semantics, not compiler flags or historical binary execution.
"""
from __future__ import annotations
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from fractions import Fraction as F
import numpy as np

FIELD = 'robotwin_adjust_semantic_assets'
FILE_SHA = {
    'assets/objects/001_bottle/model_data13.json': 'a0b94d276bf41e03a7b0c2fa7f8352c8c45b7bcaa8db2925328955fc8e18ef1f',
    'assets/objects/001_bottle/model_data16.json': '1c7fa677c6879c2ff3b31b0bb1e433330a9ca427a32dca5e20e6bd44680885c4',
    'assets/embodiments/aloha-agilex/config.yml': 'a4f043d2d4b44cca5ec47fb498a3194da3f87ff9530dcbfdcee1539a44423d57',
}
SOURCE_SHA = {
    'envs/adjust_bottle.py': '4f76b35e718a4c5a364dae564d35d68268755818d9062e3ed4ff393d158d0548',
    'envs/utils/actor_utils.py': '252d43c526b23adcf4ba549fec64a49f037fc4a24e9edd1998e5f60d3e13d5d9',
    'envs/utils/create_actor.py': '6bababee8e70da2460b2bbf47d3b5fbb20ccf73368782a7be596a63c962dce6d',
    'envs/utils/rand_create_actor.py': '6c409ff1d97528b9dc654d39cc34683f51af6e797c1c5d92c076c29c09f9bedb',
    'envs/_base_task.py': '76a12a3ce2254c019e5c291e29c99b421dabbb0c6e0b9ec24db9155b2dcf81f5',
    'envs/utils/rand_create_cluttered_actor.py': '87199b296e199b91701365f94247ee593946eb6b4567ba2e4f7af6960560d41a',
    'envs/utils/action.py': '7bf69e226b98ae7f5b21a523f722271530885cf4778873900f3564003a9b591d',
    'envs/robot/robot.py': '3dcd80acc8cab489a4c5edb507cc460dab1724be0226b8d5c4c1b218dee605cb',
    'env_cfg/task_config/demo_clean.yml': '3acfcd508078a51e3a48fd7e2f6e61c1b9a6ced0cc44dedd149b55114248e2ab',
    'env_cfg/task_config/demo_randomized.yml': '2c4637952d5c80b521e4d24a3f9f5257262abcd2f15933616b1e58d2430473c0',
}
U32, U64 = F(1, 2**24), F(1, 2**53)
G7 = 7*U32/(1-7*U32)
E = 8*U32
# Exact squared inequalities prove normalization component error <= 8u.
assert (1+U32)**4 < (1+E)**2*(1-U32)**2*(1-G7)
assert (1-U32)**4 > (1-E)**2*(1+U32)**2*(1+G7)
ROTATION_ERROR = E*(2+E) + (4*U32/(1-4*U32))*(1+E)**2 + F(16, 2**149)
G64 = 7*U64/(1-7*U64)
OPEN, CLOSED = np.float32(.045), np.float32(-.01)
LIMITS = [
    'Sufficient terminal certificate only; no first-success time or bit-exact native replay.',
    'Unknown sampled model is not inferred; both reviewed models 13 and 16 must pass.',
    'qpose_tag is source-conditioned on the complete unique active-arm/closure path, not directly recorded.',
    'IEEE standard rounding/gradual-underflow and ordinary Eigen operations assumed; compiler flags not independently proved.',
    'No concurrent source/asset writer is allowed; fresh reads are not an execution-wide filesystem lock.',
    'Outer audit must authenticate spec digest, execution/source/provider identity, original metadata and arrays, ledger, guarded boundaries, and triplicate equality.',
]

class AuditReject(ValueError):
    pass

def require(condition, reason):
    if not condition:
        raise AuditReject(reason)

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()

def _stamp(st):
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns

def _fresh_bytes(path, max_bytes=8*1024*1024):
    """Full double read through the same FD, with no symlink path components."""
    path = Path(path)
    require(path.is_absolute() and str(path) == os.path.normpath(str(path)), 'noncanonical path')
    require('..' not in path.parts and str(path.resolve(strict=True)) == str(path), 'symlink or traversal')
    # resolve equality alone does not reject /a/link/../; canonical test above does.
    for parent in [path, *path.parents]:
        require(not parent.is_symlink(), 'symlink path component')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= max_bytes, 'unbounded/nonregular file')
        def read_all():
            chunks, count = [], 0
            while True:
                raw = os.read(fd, min(65536, max_bytes+1-count))
                if not raw:
                    return b''.join(chunks)
                chunks.append(raw)
                count += len(raw)
                require(count <= max_bytes, 'oversized file')
        first = read_all()
        os.lseek(fd, 0, os.SEEK_SET)
        require(read_all() == first and len(first) == before.st_size, 'file bytes changed during read')
        require(_stamp(before) == _stamp(os.fstat(fd)) == _stamp(path.stat(follow_symlinks=False)), 'file identity changed during read')
        return first
    finally:
        os.close(fd)

def _unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, 'duplicate JSON key')
        out[key] = value
    return out

def _finite_number(x):
    try:
        return type(x) in (int, float) and math.isfinite(x)
    except OverflowError:
        return False

def _model_local(model):
    require(type(model) is dict, 'model must be object')
    scale, matrices = model.get('scale'), model.get('functional_matrix')
    require(type(scale) is list and len(scale) == 3 and all(_finite_number(v) and v > 0 for v in scale), 'invalid model scale')
    require(type(matrices) is list and len(matrices) >= 1, 'missing functional point 0')
    matrix = matrices[0]
    require(type(matrix) is list and len(matrix) == 4 and all(type(row) is list and len(row) == 4 and all(_finite_number(v) for v in row) for row in matrix), 'invalid functional matrix')
    require(matrix[3] == [0, 0, 0, 1] and matrix[0][3] == matrix[2][3] == 0, 'unsupported functional point transform')
    exact = F(matrix[1][3]) * F(scale[1])
    rounded = F(float(exact))
    require(F(1, 1024) <= abs(rounded) <= 1, 'unsupported scaled local offset')
    # Extra half-ulp-relative envelope is conservative beyond the exact product error.
    error = abs(rounded-exact) + U64*abs(exact)/(1-U64)
    return rounded, error

def verify_binding(execution, source_path):
    """Return (exact binding, decoded models); absence/staleness always rejects."""
    require(type(execution) is dict and type(execution.get(FIELD)) is dict, 'missing new semantic binding; historical evidence is research only')
    expected = execution[FIELD]
    require(set(expected) == {'schema_version', 'source_path', 'task_id', 'robot_id', 'files', 'sha256'}, 'binding fields differ')
    require(expected['schema_version'] == 'robotwin-adjust-semantic-assets.v1' and expected['task_id'] == 'adjust_bottle' and expected['robot_id'] == 'aloha-agilex', 'binding task/schema mismatch')
    require(expected['source_path'] == execution.get('source_path') == str(source_path), 'unreviewed source location')
    require(type(expected['files']) is dict and set(expected['files']) == set(FILE_SHA), 'binding must contain exactly three files')
    require(expected['sha256'] == digest({k:v for k,v in expected.items() if k != 'sha256'}), 'binding digest mismatch')
    models = {}
    for relative, reviewed_sha in FILE_SHA.items():
        raw = _fresh_bytes(Path(source_path)/relative, 64*1024)
        actual = {'size_bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        require(type(expected['files'][relative]) is dict and expected['files'][relative] == actual, 'semantic full-file digest/size mismatch: '+relative)
        require(actual['sha256'] == reviewed_sha, 'semantic bytes outside independent reviewed identity: '+relative)
        if relative.endswith('.json'):
            model = json.loads(raw, object_pairs_hook=_unique)
            _model_local(model)
            models[int(Path(relative).stem.removeprefix('model_data'))] = model
    return expected, models

def verify_source_contract(source_path):
    for relative, expected in SOURCE_SHA.items():
        require(hashlib.sha256(_fresh_bytes(Path(source_path)/relative)).hexdigest() == expected, 'source contract changed: '+relative)
    return dict(SOURCE_SHA)

def _outward(value, upper):
    out = float(value)
    if (F(out) < value) if upper else (F(out) > value):
        out = math.nextafter(out, math.inf if upper else -math.inf)
    return out

def functional_xz_bounds(pose, model):
    """Exact rational normalized center plus derived binary32/64 error envelope."""
    require(isinstance(pose, np.ndarray) and pose.dtype == np.float32 and pose.shape == (7,) and np.isfinite(pose).all(), 'pose must be finite binary32 xyz/wxyz')
    w, x, y, z = map(lambda a:F(float(a)), pose[3:])
    norm2 = w*w+x*x+y*y+z*z
    require(F(1,4) <= norm2 <= 4, 'quaternion norm outside proved domain')
    require(all(v == 0 or v*v >= F(1,2**126) for v in (w,x,y,z)), 'quaternion square underflow outside proved domain')
    local, local_error = _model_local(model)
    result = {}
    for axis, index, rotation in [('x',0,2*(x*y-w*z)/norm2), ('z',2,2*(y*z+w*x)/norm2)]:
        position = F(float(pose[index]))
        center = position + rotation*local
        error = abs(local)*ROTATION_ERROR + (abs(rotation)+ROTATION_ERROR)*local_error
        error += G64*(abs(position)+(abs(rotation)+ROTATION_ERROR)*(abs(local)+local_error)) + F(16,2**1074)
        result[axis] = {'lower': _outward(center-error, False), 'upper': _outward(center+error, True), 'center': float(center), 'absolute_error_bound': _outward(error, True)}
    return result

def _float32(arrays, name, shape):
    v = arrays.get(name)
    require(isinstance(v, np.ndarray) and v.dtype == np.float32 and v.shape == shape and np.isfinite(v).all(), 'malformed finite binary32 '+name)
    return v

def _branch(profile, arrays):
    order = profile.get('joint_order')
    require(type(order) is list and len(order) == 38 and all(type(x) is str for x in order) and len(set(order)) == 38, 'ambiguous joint order')
    fields = profile.get('command_fields', {})
    for field in ('joint_drive_position', 'joint_drive_velocity', 'feedforward_force'):
        require(fields.get(field, {}).get('joint_order') == order and fields[field].get('chunk_shape') == [15,38], 'command mapping mismatch')
    require(fields.get('valid_substeps', {}).get('chunk_shape') == [15], 'mask profile mismatch')
    mask = arrays.get('command__valid_substeps')
    require(isinstance(mask,np.ndarray) and mask.dtype == np.bool_ and mask.ndim == 2 and mask.shape[1] == 15 and mask.shape[0] > 0, 'invalid dense mask')
    T = len(mask)
    counts = mask.sum(axis=1)
    require((counts > 0).all() and np.array_equal(mask, np.arange(15)[None,:] < counts[:,None]) and (counts[:-1] == 15).all(), 'incomplete or nonprefix dense trace')
    p = _float32(arrays,'command__joint_drive_position',(T,15,38))
    v = _float32(arrays,'command__joint_drive_velocity',(T,15,38))
    force = _float32(arrays,'command__feedforward_force',(T,15,38))
    require(np.all(p[~mask] == 0) and np.all(v[~mask] == 0) and np.all(force[~mask] == 0), 'nonzero padded command')
    p,v = p[mask],v[mask]
    summaries = {}
    for tag, prefix in enumerate(('fl','fr')):
        required = [f'entity0:{prefix}_joint{i}' for i in range(1,9)]
        require(all(j in order for j in required), 'missing configured arm/gripper joint')
        idx = [order.index(j) for j in required]
        ap,av,gp,gv = p[:,idx[:6]],v[:,idx[:6]],p[:,idx[6:]],v[:,idx[6:]]
        require(np.array_equal(gp[:,0],gp[:,1]) and np.array_equal(gv[:,0],gv[:,1]), 'gripper mimic disagreement')
        require(np.all(gp >= CLOSED) and np.all(gp <= OPEN), 'gripper outside configured range')
        changed,velocity = bool(np.any(ap != ap[0])), bool(np.any(av != 0))
        summaries[tag] = {'arm_position_changed':changed, 'arm_velocity_nonzero':velocity,
            'idle':not changed and not velocity and bool(np.all(gp == OPEN)) and bool(np.all(gv == 0)),
            'selected':changed and velocity and bool(np.all(gp[0] == OPEN)) and bool(np.all(gp[-1] == CLOSED)) and bool(np.all(np.diff(gp,axis=0) <= 0)) and bool(np.any(gp == CLOSED)),
            'closure_first_substep':int(np.flatnonzero(gp[:,0] == CLOSED)[0]) if np.any(gp[:,0] == CLOSED) else None}
    eligible = [t for t in (0,1) if summaries[t]['selected'] and summaries[1-t]['idle']]
    require(len(eligible) == 1, 'ambiguous active-arm/closure source branch')
    tag=eligible[0]
    # Explicit tag claims are not used for inference; any contradiction rejects.
    for holder in (profile,):
        if 'qpose_tag' in holder:
            require(type(holder['qpose_tag']) is int and holder['qpose_tag'] == tag, 'claimed qpose_tag contradicts command path')
    return {'qpose_tag_under_fixed_source':tag,'side':'left' if tag == 0 else 'right','source_variable_observed':False,'trace_by_tag':summaries},T,int(mask.sum())

def _predicate(recipe_id, profile, arrays, quality, models):
    require(recipe_id in ('robotwin.adjust_bottle.clean.script.v1','robotwin.adjust_bottle.randomized.script.v1'), 'unreviewed recipe')
    for key,value in {'benchmark_id':'robotwin','backend_id':'sapien','robot_id':'aloha-agilex','control_mode':'native_dense_joint_position_velocity','state_pose_convention':'native world xyz metres + quaternion wxyz','timing_mode':'dense_physics_commands_in_observation_windows'}.items():
        require(profile.get(key) == value, 'profile binding mismatch: '+key)
    for key in ('accepted','complete_episode','finite','native_success'):
        require(quality.get(key) is True, 'quality flag rejected: '+key)
    require(quality.get('initial_state_success') is False, 'initial-success quality mismatch')
    branch,T,steps = _branch(profile,arrays)
    tag=branch['qpose_tag_under_fixed_source']
    if 'qpose_tag' in quality:
        require(type(quality['qpose_tag']) is int and quality['qpose_tag'] == tag, 'claimed qpose_tag contradicts command path')
    require(type(quality.get('steps')) is int and quality['steps'] == T and type(quality.get('physics_steps')) is int and quality['physics_steps'] == steps, 'quality trace length mismatch')
    require(_finite_number(quality.get('planned_joint_max_excess')) and quality['planned_joint_max_excess'] <= 0, 'planned joint legality failed')
    entries=profile.get('state_actor_order')
    require(type(entries) is list and len(entries) >= 4, 'missing actor map')
    names=[]
    for i,item in enumerate(entries):
        require(type(item) is str and item.startswith(str(i)+':'), 'malformed actor index')
        names.append(item.split(':',1)[1])
    require(all(names.count(n) == 1 for n in ('001_bottle','ground','wall','table')), 'ambiguous or missing task/background role')
    if '.clean.' in recipe_id:
        require(len(names) == 4, 'clean scene has extra actor')
    actor=names.index('001_bottle')
    poses=_float32(arrays,'state__actor_pose_wxyz',(T+1,len(names),7))
    require(set(models) == {13,16}, 'unknown/missing candidate model set')
    results={}
    for model_id in (13,16):
        initial=functional_xz_bounds(poses[0,actor],models[model_id])
        final=functional_xz_bounds(poses[-1,actor],models[model_id])
        xmargin = final['x']['lower']-.15 if tag == 1 else -.15-final['x']['upper']
        zmargin = final['z']['lower']-.9
        initially_false = initial['z']['upper'] <= .9 or (initial['x']['upper'] <= .15 if tag == 1 else initial['x']['lower'] >= -.15)
        require(initially_false, 'initial predicate not certifiably false for model '+str(model_id))
        require(xmargin > 0 and zmargin > 0, 'strict native predicate unproved/threshold overlap for model '+str(model_id))
        results[str(model_id)]={'initial':initial,'final':final,'initial_predicate_false':True,'strict_x_margin_m':xmargin,'strict_z_margin_m':zmargin}
    return {'recipe_id':recipe_id,'actor_index':actor,'steps':T,'physics_steps':steps,'branch':branch,'model_id_observed':False,'all_possible_model_ids':[13,16],'model_bounds':results,'strict_predicate':'(tag=0 and x < -0.15 OR tag=1 and x > 0.15) AND z > 0.9','numerics':'exact Fraction normalized center with derived binary32/binary64 absolute error; outward binary64 endpoints','rotation_absolute_error_bound':_outward(ROTATION_ERROR,True)}

def certify_terminal(recipe_id, profile, arrays, quality, execution, *, spec_sha256, source_path):
    """No legacy fallback. Returns component certificate or raises AuditReject."""
    require(type(spec_sha256) is str and re.fullmatch('[0-9a-f]{64}',spec_sha256), 'missing authenticated spec digest')
    binding,models=verify_binding(execution, source_path)
    source_contract=verify_source_contract(source_path)
    proof=_predicate(recipe_id,profile,arrays,quality,models)
    # Detect persistent asset mutation during computation, never reuse cached bytes.
    end_binding,_=verify_binding(execution, source_path)
    require(end_binding == binding, 'semantic assets changed during certificate')
    return {'schema_version':'robotwin-adjust-independent-terminal.v2','status':'SOURCE_CONDITIONED_TERMINAL_CERTIFICATE','terminal_predicate_certified':True,'publication_acceptance':False,'spec_sha256':spec_sha256,'semantic_binding':binding,'source_contract':source_contract,**proof,'limitations':LIMITS}
