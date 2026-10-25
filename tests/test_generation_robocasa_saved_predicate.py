from types import SimpleNamespace

import numpy as np
import pytest

from scripts.validation import audit_robocasa_saved_predicate as module


def environment(*, contact=(1, 2), distance=.3, xy=.06):
    obj = SimpleNamespace(contact_geoms=['object'])
    container = SimpleNamespace(contact_geoms=['container'])
    counter = SimpleNamespace(contact_geoms=['counter'])
    model = SimpleNamespace(geom_name2id={'object': 1, 'container': 2, 'counter': 3}.__getitem__)
    contacts = [] if contact is None else [SimpleNamespace(geom1=contact[0], geom2=contact[1])]
    data = SimpleNamespace(ncon=len(contacts), contact=contacts,
                           body_xpos=np.array([[0., 0., 0.], [xy, 0., 0.]]),
                           site_xpos=np.array([[0., 0., distance]]))
    return SimpleNamespace(objects={'obj': obj, 'container': container}, counter=counter,
                           obj_body_id={'obj': 0, 'container': 1},
                           robots=[SimpleNamespace(eef_site_id={'right': 0})],
                           sim=SimpleNamespace(model=model, data=data))


@pytest.mark.parametrize('task', ['PickPlaceCounterToStove', 'PickPlaceStoveToCounter'])
@pytest.mark.parametrize('contact,distance,xy,expected', [
    ((1, 2), .3, .06, True), ((2, 1), .3, .06, True),
    (None, .3, .06, False), ((1, 3), .3, .06, False),
    ((1, 2), .25, .06, False), ((1, 2), .3, .07, False),
])
def test_stove_success_requires_exact_contact_groups_and_strict_distances(task, contact, distance, xy, expected):
    assert module.independent_predicate(environment(contact=contact, distance=distance, xy=xy), task)['success'] is expected


def test_cabinet_uses_selected_counter_and_has_no_container_xy_condition():
    assert module.independent_predicate(environment(contact=(3, 1), xy=100), 'PickPlaceCabinetToCounter')['success']
    assert not module.independent_predicate(environment(contact=(1, 2)), 'PickPlaceCabinetToCounter')['success']
    assert not module.independent_predicate(environment(contact=(1, 3), distance=.25), 'PickPlaceCabinetToCounter')['success']


def test_unknown_task_is_not_silently_given_another_native_predicate():
    with pytest.raises(ValueError, match='Unsupported'):
        module.independent_predicate(environment(), 'OpenDoor')


def xml_box(center=(0, 0, 0), halfsize=(.01, .01, .01)):
    from xml.etree.ElementTree import Element
    return {'elem': Element('geom', pos=' '.join(map(str, center)), size=' '.join(map(str, halfsize)))}


def region(center=(0, 0, 0), halfsize=(.5, .5, .5)):
    result = xml_box(center, halfsize)
    for name, sign in zip(('p0', 'px', 'py', 'pz'),
                          ((-1, -1, -1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1))):
        result[name] = np.asarray(center)+np.asarray(halfsize)*sign
    return result


def geometry_environment(*, object_position=(0, 0, 0), object_halfsize=(.01, .01, .01),
                         object_center=(0, 0, 0), object_quat=(1, 0, 0, 0),
                         fixture_position=(0, 0, 0), fixture_yaw=0, halfsize=(.5, .5, .5)):
    env = environment(contact=None)
    env.objects['obj']._regions = {'bbox': xml_box(object_center, object_halfsize)}
    env.sim.data.body_xpos[0] = object_position
    env.sim.data.body_xquat = np.array([object_quat], dtype=float)
    env.sim.data.site_xpos[0] = np.asarray(object_position)+[0, 0, .3]
    env.cab = SimpleNamespace(pos=np.array(fixture_position), rot=fixture_yaw, num_levels=1,
                              _regions={'level0': region(halfsize=halfsize)})
    return env


@pytest.mark.parametrize('position,expected', [((.54, 0, 0), True), ((.540001, 0, 0), False)])
def test_cabinet_all_bbox_corners_and_inclusive_projection_limit(position, expected):
    env = geometry_environment(object_position=position)
    measured = module.independent_predicate(env, 'PickPlaceCounterToCabinet')
    assert measured['success'] is expected
    assert len(measured['fixture_geometry']['object_bbox_world_corners']) == 8


def test_inside_tolerance_uses_unnormalised_axis_and_all_corners():
    env = geometry_environment(object_position=(.33, 0, 0), halfsize=(.25, .5, .5))
    # x-axis length .5: .05 projection tolerance allows .1 m, not .05 m.
    assert module.independent_predicate(env, 'PickPlaceCounterToCabinet')['success']
    env.objects['obj']._regions['bbox'] = xml_box(halfsize=(.7, .01, .01))
    env.sim.data.body_xpos[0] = 0  # Center is inside; outer corners are not.
    assert not module.independent_predicate(env, 'PickPlaceCounterToCabinet')['success']


def test_cabinet_level_selection_translation_rotation_and_bbox_offset():
    env = geometry_environment(fixture_position=(4, 5, 6), fixture_yaw=np.pi/2,
                               object_position=(4, 5, 8), object_halfsize=(.2, .01, .01),
                               object_center=(.1, 0, 0),
                               object_quat=(np.sqrt(.5), 0, 0, np.sqrt(.5)), halfsize=(.05, .4, .5))
    env.cab.num_levels = 2
    env.cab._regions['level1'] = region(center=(0, 0, 2), halfsize=(.4, .05, .5))
    measured = module.independent_predicate(env, 'PickPlaceCounterToCabinet')
    assert measured['success']
    rows = measured['fixture_geometry']['regions']
    assert not rows[0]['inside'] and rows[1]['inside']
    corners = np.array(measured['fixture_geometry']['object_bbox_world_corners'])
    np.testing.assert_allclose(corners.mean(axis=0), [4, 5.1, 8])
    env.cab.num_levels = 1
    assert not module.independent_predicate(env, 'PickPlaceCounterToCabinet')['success']


def test_inside_requires_all_corners_in_one_region_not_union():
    env = geometry_environment(object_halfsize=(.8, .01, .01))
    env.cab.num_levels = 2
    env.cab._regions = {'level0': region(center=(-.5, 0, 0)),
                        'level1': region(center=(.5, 0, 0))}
    assert not module.independent_predicate(env, 'PickPlaceCounterToCabinet')['success']


def install_counter_types(monkeypatch, env):
    import sys
    class Counter:
        def __init__(self, name, geoms):
            self.name, self.contact_geoms = name, geoms
    class Island(Counter):
        pass
    monkeypatch.setitem(sys.modules, 'robocasa.models.fixtures', SimpleNamespace(Counter=Counter))
    env.counter = Counter('selected_counter', ['counter'])
    env.fixtures = {'selected': env.counter, 'another': Island('other_island', ['other_counter']),
                    'looks_like_counter': SimpleNamespace(name='counter', contact_geoms=['not_counter'])}
    names = {'object': 1, 'container': 2, 'counter': 3, 'other_counter': 4, 'not_counter': 5, 'microwave': 6}
    env.sim.model.geom_name2id = names.__getitem__


def set_contacts(env, pairs):
    # Positive separation is still a contact entry in native check_contact.
    env.sim.data.contact = [SimpleNamespace(geom1=a, geom2=b, dist=.001) for a, b in pairs]
    env.sim.data.ncon = len(pairs)


@pytest.mark.parametrize('pairs,expected', [([(1, 4)], True), ([(4, 1)], True),
                                           ([(1, 5)], False), ([], False)])
def test_drawer_to_counter_checks_all_counter_instances_and_subclasses(monkeypatch, pairs, expected):
    env = environment()
    install_counter_types(monkeypatch, env)
    set_contacts(env, pairs)
    measured = module.independent_predicate(env, 'PickPlaceDrawerToCounter')
    assert measured['success'] is expected
    assert [row['name'] for row in measured['counter_contacts']] == ['selected_counter', 'other_island']


def test_counter_to_drawer_uses_current_geom_and_rejects_any_counter_contact(monkeypatch):
    env = geometry_environment(object_position=(3, 4, 5))
    install_counter_types(monkeypatch, env)
    env.drawer = SimpleNamespace(name='drawer', naming_prefix='drawer_', pos=np.array([3, 3, 5]),
                                 rot=np.pi/2, _regions={'int': region(center=(100, 100, 100))})
    env.sim.data.get_geom_xpos = lambda name: np.array([3, 4, 5]) if name == 'drawer_reg_int' else None
    measured = module.independent_predicate(env, 'PickPlaceCounterToDrawer')
    assert measured['success']  # Cached initial p0 is deliberately irrelevant.
    set_contacts(env, [(4, 1)])
    assert not module.independent_predicate(env, 'PickPlaceCounterToDrawer')['success']
    set_contacts(env, [(1, 5)])
    assert module.independent_predicate(env, 'PickPlaceCounterToDrawer')['success']
    env.sim.data.site_xpos[0] = env.sim.data.body_xpos[0]+[.25, 0, 0]
    assert not module.independent_predicate(env, 'PickPlaceCounterToDrawer')['success']


@pytest.mark.parametrize('task', ['PickPlaceMicrowaveToCounter', 'PickPlaceSinkToCounter'])
@pytest.mark.parametrize('xy,expected', [(.349999, True), (.35, False), (.350001, False)])
def test_default_receptacle_radius_is_bbox_half_diagonal_with_strict_limit(task, xy, expected):
    env = environment(xy=xy)
    env.objects['container']._regions = {'bbox': xml_box(halfsize=(.3, .4, .01))}
    # No native horizontal_radius property, no gripper/contact helper calls.
    set_contacts(env, [(1, 2), (2, 3)])
    measured = module.independent_predicate(env, task)
    assert measured['object_container_xy_threshold_m'] == .35
    assert measured['success'] is expected


def test_sink_requires_container_selected_counter_but_microwave_out_does_not():
    env = environment(xy=.01)
    env.objects['container']._regions = {'bbox': xml_box(halfsize=(.3, .4, .01))}
    assert module.independent_predicate(env, 'PickPlaceMicrowaveToCounter')['success']
    assert not module.independent_predicate(env, 'PickPlaceSinkToCounter')['success']
    set_contacts(env, [(2, 1), (3, 2)])
    assert module.independent_predicate(env, 'PickPlaceSinkToCounter')['success']
    set_contacts(env, [(1, 3), (2, 3)])
    assert not module.independent_predicate(env, 'PickPlaceSinkToCounter')['success']


@pytest.mark.parametrize('pairs,expected', [([(1, 2), (2, 6)], True), ([(2, 1), (6, 2)], True),
                                           ([(1, 2)], False), ([(1, 6), (2, 6)], False)])
def test_microwave_in_requires_exact_two_contacts_without_xy_or_door(monkeypatch, pairs, expected):
    env = environment(xy=100)
    install_counter_types(monkeypatch, env)
    env.microwave = SimpleNamespace(contact_geoms=['microwave'])
    set_contacts(env, pairs)
    measured = module.independent_predicate(env, 'PickPlaceCounterToMicrowave')
    assert measured['success'] is expected
    assert measured['object_container_xy_distance_m'] is None


def drawer_environment(fraction):
    data = SimpleNamespace(qpos=np.array([-fraction]), ctrl=np.array([.123]))
    sim = SimpleNamespace(data=data, model=SimpleNamespace(get_joint_qpos_addr=lambda name: 0))
    def set_state(saved):
        data.qpos[:] = saved
    sim.set_state_from_flattened = set_state
    sim.forward = lambda: None
    sim.get_state = lambda: SimpleNamespace(flatten=lambda: data.qpos.copy())
    drawer = SimpleNamespace(name='drawer', size=[.6, 1/.55, .2], refreshed=False)
    def refresh(env):
        env.drawer.refreshed = True
    drawer.update_state = refresh
    env = SimpleNamespace(drawer=drawer, sim=sim)
    def native_success():
        assert drawer.refreshed  # Native comparison must see restored region state.
        return -data.qpos[0] >= .95
    env._check_success = native_success
    return env


@pytest.mark.parametrize('task,fraction,expected', [
    ('OpenDrawer', .95, True), ('OpenDrawer', .9499999, False), ('OpenDrawer', 1.2, True),
    ('CloseDrawer', .05, True), ('CloseDrawer', .0500001, False), ('CloseDrawer', -.2, True),
])
def test_drawer_fraction_thresholds_inclusive_unclamped_and_need_no_objects(task, fraction, expected):
    measured = module.independent_predicate(drawer_environment(fraction), task)
    assert measured['success'] is expected
    assert measured['drawer_open_fraction'] == fraction


def test_restore_refreshes_drawer_metadata_without_changing_physics_or_control():
    env = drawer_environment(.96)
    saved = env.sim.data.qpos.copy()
    measured, native, refreshed = module.inspect_saved_state(env, 'OpenDrawer', saved)
    assert measured['success'] and native and refreshed
    np.testing.assert_array_equal(env.sim.data.qpos, saved)
    np.testing.assert_array_equal(env.sim.data.ctrl, [.123])


@pytest.mark.parametrize('field', ['qpos', 'ctrl'])
def test_drawer_refresh_rejects_physics_or_control_mutation(field):
    env = drawer_environment(.96)
    def corrupt_refresh(env):
        getattr(env.sim.data, field)[0] += .001
    env.drawer.update_state = corrupt_refresh
    with pytest.raises(ValueError, match='refresh changed saved physical state or controls'):
        module.inspect_saved_state(env, 'OpenDrawer', env.sim.data.qpos.copy())


def test_restore_rejects_forward_changing_saved_physical_state():
    env = drawer_environment(.96)
    env.sim.forward = lambda: env.sim.data.qpos.fill(0)
    with pytest.raises(ValueError, match='Forward changed saved physical state'):
        module.inspect_saved_state(env, 'OpenDrawer', np.array([-.96]))


@pytest.mark.parametrize('x,expected',[(.5,True),(.50000001,False)])
def test_existing_sink_partial_predicate_checks_center_without_point_zero_five_tolerance(x,expected):
    env=geometry_environment(object_position=(x,0,0),object_halfsize=(10,10,10))
    env.sink=SimpleNamespace(pos=np.zeros(3),rot=0.,_regions={'basin':region()})
    measured=module.independent_predicate(env,'PickPlaceCounterToSink')
    assert measured['success'] is expected
    geometry=measured['fixture_geometry']
    assert geometry['projection_tolerance']==0.
    assert geometry['partial_center_check']
    assert len(geometry['object_bbox_world_corners'])==1


def proprio_environment(monkeypatch):
    import sys
    # Noncontiguous references distinguish actual robot/gripper indices from
    # generic qpos slices; body orientation intentionally differs from site.
    qpos=np.array([1.,2.,3.,4.,5.],dtype=np.float64)
    qvel=np.array([11.,12.,13.,14.,15.],dtype=np.float64)
    data=SimpleNamespace(qpos=qpos,qvel=qvel,ctrl=np.array([.25]),
        site_xpos=np.array([[21.,22.,23.],[31.,32.,33.]]),
        get_body_xquat=lambda name:np.array([.5,.1,.2,.3]),
        get_site_xmat=lambda name:np.eye(3))
    transforms=SimpleNamespace(mat2quat=lambda matrix:np.array([0.,0.,0.,1.],np.float32))
    monkeypatch.setitem(sys.modules,'robosuite.utils.transform_utils',transforms)
    robot=SimpleNamespace(arms=['right'],_ref_joint_pos_indexes=[2,0],_ref_joint_vel_indexes=[1,3],
        _ref_gripper_joint_pos_indexes={'right':[4]},_ref_gripper_joint_vel_indexes={'right':[0]},
        eef_site_id={'right':1},robot_model=SimpleNamespace(eef_name={'right':'eef_body'},
        base=SimpleNamespace(correct_naming=lambda name:'base_center')))
    sim=SimpleNamespace(data=data,model=SimpleNamespace(site_name2id=lambda name:0),
        get_state=lambda:SimpleNamespace(flatten=lambda:np.r_[0.,data.qpos,data.qvel]))
    env=SimpleNamespace(sim=sim,robots=[robot])
    def stale_observations(*args,**kwargs):
        raise AssertionError('Auditor must not use cached observations')
    env._get_observations=stale_observations
    expected={'robot0_joint_pos':np.array([3.,1.]),'robot0_joint_vel':np.array([12.,14.]),
        'robot0_eef_pos':np.array([31.,32.,33.]),'robot0_eef_quat':np.array([.1,.2,.3,.5]),
        'robot0_gripper_qpos':np.array([5.]),'robot0_gripper_qvel':np.array([11.]),
        'robot0_base_pos':np.array([21.,22.,23.]),'robot0_base_quat':np.array([0.,0.,0.,1.],np.float32)}
    arrays={'obs__'+key:value[None] for key,value in expected.items()}
    return env,arrays,transforms


def test_proprio_reads_native_indices_world_site_body_quaternion_and_base_dtype(monkeypatch):
    env,arrays,_=proprio_environment(monkeypatch)
    checks=module.inspect_proprio(env,arrays,0)
    assert len(checks)==8 and all(row['exact'] for row in checks.values())
    assert checks['robot0_eef_quat']['dtype']=='float64'
    assert checks['robot0_base_quat']['dtype']=='float32'


@pytest.mark.parametrize('name',['joint_pos','joint_vel','eef_pos','eef_quat',
                                'gripper_qpos','gripper_qvel','base_pos','base_quat'])
def test_every_stale_proprio_field_is_rejected(monkeypatch,name):
    env,arrays,_=proprio_environment(monkeypatch)
    arrays['obs__robot0_'+name][0,0]+=.001
    with pytest.raises(ValueError,match=name):module.inspect_proprio(env,arrays,0)


@pytest.mark.parametrize('change',['dtype','shape','missing','signed_zero'])
def test_proprio_requires_exact_native_dtype_shape_presence_and_bytes(monkeypatch,change):
    env,arrays,_=proprio_environment(monkeypatch)
    key='obs__robot0_base_quat'
    if change=='dtype':arrays[key]=arrays[key].astype(np.float64)
    elif change=='shape':arrays[key]=arrays[key].reshape(1,2,2)
    elif change=='missing':del arrays[key]
    else:arrays[key][0,0]=-0.
    with pytest.raises(ValueError,match='proprio'):module.inspect_proprio(env,arrays,0)


def test_direct_sensor_read_cannot_mutate_physics_or_control(monkeypatch):
    env,arrays,transforms=proprio_environment(monkeypatch)
    def corrupt(matrix):
        env.sim.data.ctrl[0]+=1
        return np.array([0.,0.,0.,1.],np.float32)
    transforms.mat2quat=corrupt
    with pytest.raises(ValueError,match='changed saved state or controls'):
        module.inspect_proprio(env,arrays,0)


def test_saved_auditor_binds_both_existing_fixed_provider_registries():
    from local_platform.generation import robocasa_sources,robocasa_registry_sources
    original=robocasa_sources.definitions()[0]['id']
    registry=robocasa_registry_sources.definitions()[0]['id']
    assert module.source_binding(original)==('robocasa_source_replay',robocasa_sources)
    assert module.source_binding(registry)==('robocasa_registry_source_replay',robocasa_registry_sources)
    with pytest.raises(ValueError,match='exactly one'):module.source_binding('unregistered')


def test_ambiguous_source_provider_is_rejected_without_fallback(monkeypatch):
    from local_platform.generation import robocasa_sources,robocasa_registry_sources
    monkeypatch.setattr(robocasa_sources,'definitions',lambda:[{'id':'duplicate'}])
    monkeypatch.setattr(robocasa_registry_sources,'definitions',lambda:[{'id':'duplicate'}])
    with pytest.raises(ValueError,match='exactly one'):module.source_binding('duplicate')


def test_bbox_rotation_preserves_fixed_float32_quaternion_intermediates():
    env = geometry_environment(object_center=(1, 0, 0), object_quat=(.35, .2, -.4, .8))
    # Fixed-source float32 outer-product golden values; float64 normalisation
    # differs near exact inclusive boundaries and must not replace these values.
    np.testing.assert_allclose(module.object_corners(env).mean(axis=0),
                               [-.6623378992080688, .41558438539505005, .6233766674995422],
                               rtol=0, atol=3e-16)


def test_contact_ignores_stale_entries_beyond_current_ncon():
    env = environment(contact=(1, 2))
    env.sim.data.ncon = 0
    assert not module.independent_predicate(env, 'PickPlaceStoveToCounter')['success']
