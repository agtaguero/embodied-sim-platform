from types import SimpleNamespace

import numpy as np
import pytest

from scripts.validation import audit_libero_saved_predicate as module


def environment():
    data = SimpleNamespace(qpos=np.array([0.]), qvel=np.array([0.]), ctrl=np.array([.4]))
    def get_state():
        return SimpleNamespace(flatten=lambda: data.qpos.copy())
    sim = SimpleNamespace(model=SimpleNamespace(njnt=0,nq=1),data=data, get_state=get_state, forward=lambda:None, _render_context_offscreen=None)
    native = SimpleNamespace(has_renderer=False, has_offscreen_renderer=False, use_camera_obs=False, viewer=None,
                             parsed_problem={'goal_state':[['on','cup','plate'],['close','drawer']]})
    native._eval_predicate = lambda goal: bool(data.qpos[0] > .5) if goal[0]=='on' else True
    env = SimpleNamespace(sim=sim, env=native, _post_process=lambda:None,
                          check_success=lambda:bool(data.qpos[0]>.5))
    env.set_state = lambda saved:data.qpos.__setitem__(slice(None),saved)
    env.step = lambda _:pytest.fail('No actions may be stepped by saved-state auditing')
    return env


def test_initial_final_native_bddl_conjunction_is_recomputed_without_actions_or_render():
    env = environment()
    first = module.inspect_state(env,np.array([0.]))
    last = module.inspect_state(env,np.array([1.]))
    assert not first['native_success'] and last['native_success']
    assert first['goals'][0]['satisfied'] is False and first['goals'][1]['satisfied'] is True
    assert last['metadata_refresh_state_unchanged'] and last['controls_unchanged'] and not last['renderer_created']


@pytest.mark.parametrize('field',['qpos','qvel','ctrl'])
def test_native_refresh_cannot_mutate_physics_or_controls(field):
    env = environment()
    env._post_process = lambda:getattr(env.sim.data,field).__setitem__(0,2.)
    with pytest.raises(ValueError,match='physical state or controls'):
        module.inspect_state(env,np.array([1.]))


def test_forward_cannot_mutate_saved_state():
    env = environment();env.sim.forward=lambda:env.sim.data.qpos.fill(7)
    with pytest.raises(ValueError,match='Forward changed'):
        module.inspect_state(env,np.array([1.]))


def test_native_full_success_must_match_each_recomputed_goal():
    env = environment();env.check_success=lambda:False
    with pytest.raises(ValueError,match='conjunction differs'):
        module.inspect_state(env,np.array([1.]))


@pytest.mark.parametrize('field',['has_renderer','has_offscreen_renderer','use_camera_obs','viewer'])
def test_renderer_or_camera_configuration_is_rejected(field):
    env = environment();setattr(env.env,field,True)
    with pytest.raises(ValueError,match='renderer or camera'):
        module.inspect_state(env,np.array([1.]))


def test_created_render_context_is_rejected_even_when_flags_claim_disabled():
    env = environment();env.sim._render_context_offscreen=object()
    with pytest.raises(ValueError,match='renderer or camera'):
        module.inspect_state(env,np.array([1.]))


@pytest.mark.parametrize('kind,start,nq',[(0,4,7),(1,1,4)])
def test_only_free_and_ball_quaternion_rounding_is_allowed_with_explicit_hashes(kind,start,nq):
    model=SimpleNamespace(njnt=1,nq=nq,jnt_type=[kind],jnt_qposadr=[0])
    saved=np.zeros(1+nq,dtype=np.float64);saved[start:start+4]=[.5,.5,.5,.5]
    saved[start]+=2*np.finfo(np.float64).eps
    forwarded=saved.copy();forwarded[start:start+4]/=np.linalg.norm(saved[start:start+4])
    report=module.forward_state_check(model,saved,forwarded)
    assert not report['forward_state_bytes_unchanged']
    assert report['saved_state_sha256'] != report['forwarded_state_sha256']
    assert report['non_quaternion_state_unchanged'] and len(report['quaternion_normalization_changes'])==1
    assert report['quaternion_normalization_changes'][0]['flattened_slots']==list(range(start,start+4))


@pytest.mark.parametrize('tamper',['time','translation','velocity','large_change','bad_norm','not_normalisation','nonfinite'])
def test_forward_rejects_nonquat_mutation_abnormal_norm_or_excessive_quat_change(tamper):
    model=SimpleNamespace(njnt=1,nq=7,jnt_type=[0],jnt_qposadr=[0])
    saved=np.zeros(15,dtype=np.float64);saved[4:8]=[.5,.5,.5,.5];forwarded=saved.copy()
    if tamper=='time':forwarded[0]+=np.finfo(float).eps
    elif tamper=='translation':forwarded[1]+=np.finfo(float).eps
    elif tamper=='velocity':forwarded[8]+=np.finfo(float).eps
    elif tamper=='large_change':forwarded[4]+=.01
    elif tamper=='bad_norm':saved[4:8]*=1.01;forwarded[:]=saved;forwarded[4:8]/=np.linalg.norm(saved[4:8])
    elif tamper=='not_normalisation':forwarded[4]+=1e-14
    else:forwarded[4]=np.nan
    with pytest.raises(ValueError):module.forward_state_check(model,saved,forwarded)


def test_scalar_hinge_slot_never_gets_quaternion_tolerance():
    model=SimpleNamespace(njnt=1,nq=1,jnt_type=[3],jnt_qposadr=[0])
    saved=np.array([0.,1.]);forwarded=saved.copy();forwarded[1]+=np.finfo(float).eps
    with pytest.raises(ValueError,match='non-quaternion'):module.forward_state_check(model,saved,forwarded)


def test_forward_cannot_change_control_even_when_flattened_state_is_same():
    env=environment();env.sim.forward=lambda:env.sim.data.ctrl.fill(9)
    with pytest.raises(ValueError,match='outside quaternion slots'):module.inspect_state(env,np.array([1.]))


def test_forward_solver_cache_recomputation_is_recorded_but_later_mutation_rejected():
    env=environment();env.sim.data.qacc_warmstart=np.zeros(2)
    env.sim.forward=lambda:env.sim.data.qacc_warmstart.fill(22.)
    report=module.inspect_state(env,np.array([1.]))
    assert report['forward_recomputed_solver_cache']['max_abs_change']==22.
    env._post_process=lambda:env.sim.data.qacc_warmstart.fill(23.)
    with pytest.raises(ValueError,match='post-process/predicate changed'):
        module.inspect_state(env,np.array([1.]))


@pytest.mark.parametrize('tamper',['provider','interpreter','python_version','package'])
def test_saved_audit_rejects_execution_binding_drift(monkeypatch,tamper):
    import platform
    import sys
    from local_platform.generation import provider_registry
    execution={'code_sha256':'fixed','python':sys.executable,'python_version':platform.python_version(),
               'versions':{'fixture-package':'1.0'}}
    monkeypatch.setattr(provider_registry,'code_identity',lambda _: 'fixed')
    monkeypatch.setattr(module.importlib.metadata,'version',lambda _: '1.0')
    module.check_execution(execution)
    if tamper=='provider':execution['code_sha256']='changed'
    elif tamper=='interpreter':execution['python']='/different/python'
    elif tamper=='python_version':execution['python_version']='0.0.0'
    else:execution['versions']['fixture-package']='2.0'
    with pytest.raises(ValueError):module.check_execution(execution)


def test_raw_source_initial_state_is_forwarded_without_input_normalisation_and_matches_recorded_exactly():
    model=SimpleNamespace(njnt=1,nq=7,jnt_type=[0],jnt_qposadr=[0])
    original=np.zeros(8,dtype=np.float64);original[4:8]=.5;original[4]+=2*np.finfo(float).eps
    untouched=original.copy();recorded=original.copy();recorded[4:8]/=np.linalg.norm(recorded[4:8])
    restored=[];data=SimpleNamespace(ctrl=np.array([0.]))
    sim=SimpleNamespace(model=model,data=data)
    sim.get_state=lambda:SimpleNamespace(flatten=lambda:restored[0].copy())
    def forward():restored[0][4:8]/=np.linalg.norm(restored[0][4:8])
    sim.forward=forward
    def set_state(value):
        np.testing.assert_array_equal(value,untouched)
        restored[:]=[value.copy()]
    env=SimpleNamespace(sim=sim,set_state=set_state)
    report=module.verify_original_initial_state(env,original,recorded)
    assert report['native_forward_matches_recorded_initial'] and not report['forward_state_bytes_unchanged']
    np.testing.assert_array_equal(original,untouched)
    sim.forward=lambda:restored[0].fill(0.)
    with pytest.raises(ValueError,match='exactly reproduce recorded'):
        module.verify_original_initial_state(env,original,recorded)


@pytest.mark.parametrize('owner', ['libero_source_replay', 'libero_suite_source_replay', module.PROVIDER])
def test_auditor_binds_old_two_suite_four_and_registry_to_their_own_fresh_reader(monkeypatch, owner):
    from local_platform.generation import source_replay, libero_registry_sources
    from local_platform.generation.source_replay_libero_suites import source as libero_suite_sources
    readers = {'libero_source_replay': source_replay, 'libero_suite_source_replay': libero_suite_sources,
               module.PROVIDER: libero_registry_sources}
    calls = []
    for provider, reader in readers.items():
        monkeypatch.setattr(reader, 'definitions', lambda p=provider: [
            {'id': p+'-source', 'benchmark_id': 'libero'}])
        def identity(source_id, runtime_root, *, fresh, p=provider):
            calls.append((p, source_id, runtime_root, fresh))
            return {'source': {'id': source_id}}
        monkeypatch.setattr(reader, 'source_identity', identity)
    provider, fixed = module.source_binding(owner+'-source', '/fixed')
    assert provider == owner and fixed['source']['id'] == owner+'-source'
    assert calls == [(owner, owner+'-source', '/fixed', True)]


@pytest.mark.parametrize('reason', ['unknown', 'other_benchmark', 'duplicate'])
def test_auditor_rejects_ambiguous_or_non_libero_source_before_reading(monkeypatch, reason):
    from local_platform.generation import source_replay, libero_registry_sources
    from local_platform.generation.source_replay_libero_suites import source as libero_suite_sources
    for index, reader in enumerate((source_replay, libero_suite_sources, libero_registry_sources)):
        entries = []
        if reason != 'unknown' and (index == 0 or reason == 'duplicate'):
            entries = [{'id': 'source', 'benchmark_id': 'maniskill' if reason == 'other_benchmark' else 'libero'}]
        monkeypatch.setattr(reader, 'definitions', lambda e=entries: e)
        monkeypatch.setattr(reader, 'source_identity', lambda *a, **kw: pytest.fail('Unsafe source must not be read'))
    with pytest.raises(ValueError, match='exactly one provider'):
        module.source_binding('source', '/fixed')


def test_auditor_cannot_accept_an_unrelated_provider():
    with pytest.raises(ValueError, match='only supports'):
        module.check_execution({}, 'maniskill_source_replay')


@pytest.fixture
def fresh_proprio():
    robot = SimpleNamespace(_ref_joint_pos_indexes=[0, 1], _ref_joint_vel_indexes=[0, 1],
                            _ref_gripper_joint_pos_indexes=[2, 3], _ref_gripper_joint_vel_indexes=[2, 3],
                            eef_site_id=0, robot_model=SimpleNamespace(eef_name='hand'))
    data = SimpleNamespace(qpos=np.array([1., 2., 3., 4.]), qvel=np.array([5., 6., 7., 8.]),
                           site_xpos=np.array([[9., 10., 11.]]), get_body_xquat=lambda _: np.array([1., 0., 0., 0.]))
    env = SimpleNamespace(env=SimpleNamespace(robots=[robot]), sim=SimpleNamespace(data=data))
    fields = {'joint_pos': [1., 2.], 'joint_vel': [5., 6.], 'gripper_qpos': [3., 4.],
              'gripper_qvel': [7., 8.], 'eef_pos': [9., 10., 11.], 'eef_quat': [0., 0., 0., 1.]}
    arrays = {'obs__'+k: np.array([v, v], dtype=np.float64) for k, v in fields.items()}
    return env, arrays


def test_all_recorded_proprio_values_match_fresh_state_and_xyzw_quaternion_order(fresh_proprio):
    env, arrays = fresh_proprio
    result = module.verify_current_proprio(env, arrays, 1)
    assert result['dtype_and_values_exact'] and len(result['fields']) == 6


@pytest.mark.parametrize('field', ['joint_pos', 'joint_vel', 'gripper_qpos', 'gripper_qvel', 'eef_pos', 'eef_quat'])
def test_stale_or_missing_saved_proprio_is_rejected(fresh_proprio, field):
    env, arrays = fresh_proprio
    arrays['obs__'+field][1, 0] = np.nextafter(arrays['obs__'+field][1, 0], np.inf)
    with pytest.raises(ValueError, match='differs from fresh'):
        module.verify_current_proprio(env, arrays, 1)
    del arrays['obs__'+field]
    with pytest.raises(ValueError, match='field is missing'):
        module.verify_current_proprio(env, arrays, 1)
