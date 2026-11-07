"""CPU tests for task-owned role recording; no simulator is imported."""
from copy import deepcopy
from types import SimpleNamespace
import ast
import json
from pathlib import Path
import time

import numpy as np
import pytest

from local_platform.generation import native_robotwin_semantic as native
from local_platform.generation import catalog, native_robotwin, provider_registry
from local_platform.generation.native import EpisodeBuffer
from local_platform.generation.dataset import read_episode, write_episode


class Actor:
    def __init__(self, name, p):
        self.name = name
        self.p = np.asarray(p, np.float32)
    def get_name(self):
        return self.name
    def get_pose(self):
        return SimpleNamespace(p=self.p.copy(), q=np.asarray([1, 0, 0, 0], np.float32))


class Wrapper:
    def __init__(self, actor):
        self.actor = actor
    def get_pose(self):
        return self.actor.get_pose()


class Robot:
    left_gripper_val = 1.
    right_gripper_val = 1.
    def is_left_gripper_open(self):
        return self.left_gripper_val > .8
    def is_right_gripper_open(self):
        return self.right_gripper_val > .8


class Scene:
    def __init__(self, actors):
        self.actors = actors
        self.steps = 0
    def get_all_actors(self):
        return list(self.actors)
    def get_timestep(self):
        return .004
    def step(self):
        self.steps += 1


def fixture(task='place_container_plate'):
    if task == 'place_container_plate':
        roles = {'container': Wrapper(Actor('021_cup', [.25, 0., .8])),
                 'plate': Wrapper(Actor('003_plate', [0., 0., .8]))}
        # Same-name distractors AND a different candidate container model.
        actors = [Actor('021_cup', [.01, 0., .8]), roles['plate'].actor,
                  Actor('002_bowl', [.02, 0., .8]), roles['container'].actor]
        model = dict(actor_name='021_cup', container_id=np.int64(2), plate_id=0)
    else:
        roles = {'playingcards': Wrapper(Actor('081_playingcards', [.07, 0., .8]))}
        actors = [Actor('081_playingcards', [.3, 0., .8]), roles['playingcards'].actor]
        model = dict(playingcards_id=1)
    env = SimpleNamespace(**roles, **model, robot=Robot(), scene=Scene(actors))
    def success():
        if task == 'place_container_plate':
            geometric = np.all(abs(env.container.get_pose().p-env.plate.get_pose().p)<np.array([.05,.05,.03]))
        else:
            geometric = np.all(abs(env.playingcards.get_pose().p[0])>.23)
        return geometric and env.robot.is_left_gripper_open() and env.robot.is_right_gripper_open()
    env.check_success = success
    return env, actors


def frame(env, entities, actors):
    return {'obs__rgb_head': np.arange(12, dtype=np.uint8).reshape(2,2,3),
            'state__actor_pose_wxyz': np.asarray([[*a.get_pose().p,*a.get_pose().q] for a in actors],np.float32)}


@pytest.fixture(autouse=True)
def only_cpu(monkeypatch):
    monkeypatch.setattr(native, 'observation_frame', frame)


@pytest.mark.parametrize('task', native.TASK_ROLES)
def test_direct_task_handle_not_name_or_creation_order(task):
    env, actors = fixture(task)
    s = native.SemanticState(env, task, [], actors)
    assert all(actors[i] is getattr(env, role).actor for role,i in s.objects.items())
    env.scene.actors.reverse()  # Enumeration order is not a semantic contract.
    s.verify()
    assert s.capture()['state__gripper_command_cache'].dtype == np.float64
    start = s.capture()
    assert s.endpoint(start,0,0)['native_success'] is False
    role = 'container' if task == 'place_container_plate' else 'playingcards'
    getattr(env,role).actor.p = np.asarray([0.,0.,.8] if task == 'place_container_plate' else [.31,0.,.8],np.float32)
    end = s.capture()
    assert s.endpoint(end,1,60_000_000)['native_success'] is True


@pytest.mark.parametrize('kind', ['missing','duplicate','same_roles','replacement','wrapper','addition','removal','renamed','model'])
def test_ambiguous_or_changing_role_fails_closed(kind):
    env, actors = fixture()
    if kind == 'missing':
        actors.remove(env.container.actor)
    elif kind == 'duplicate':
        actors.append(env.container.actor)
    elif kind == 'same_roles':
        env.container.actor = env.plate.actor
    if kind in {'missing','duplicate','same_roles'}:
        with pytest.raises(ValueError):native.SemanticState(env,'place_container_plate',[],actors)
        return
    s = native.SemanticState(env,'place_container_plate',[],actors)
    if kind == 'replacement':env.container.actor = Actor('021_cup',[.25,0,.8])
    elif kind == 'wrapper':env.container = Wrapper(env.container.actor)
    elif kind == 'addition':actors.append(Actor('another',[0,0,.8]))
    elif kind == 'removal':actors.pop(0)
    elif kind == 'renamed':env.container.actor.name = '002_bowl'
    elif kind == 'model':env.container_id = 3
    with pytest.raises(ValueError):s.capture()


@pytest.mark.parametrize('value', [True,1,[],[1.],np.nan,np.inf,-.1,1.1,np.array([1.])])
def test_invalid_command_cache_is_not_substituted_by_drive_or_qpos(value):
    env, actors = fixture();s=native.SemanticState(env,'place_container_plate',[],actors)
    env.robot.left_gripper_val=value
    with pytest.raises(ValueError):s.capture()


@pytest.mark.parametrize('cache', [np.nextafter(.8,0),.8,np.nextafter(.8,1)])
def test_threshold_values_preserved_without_float32_compression(cache):
    env, actors=fixture();s=native.SemanticState(env,'place_container_plate',[],actors)
    env.robot.left_gripper_val=cache
    recorded=s.capture()['state__gripper_command_cache']
    assert recorded.dtype==np.float64 and recorded[0]==cache
    assert bool(recorded[0]>.8)==bool(cache>.8)


@pytest.mark.parametrize('steps',[14,15,16])
def test_terminal_snapshot_is_saved_frame_not_an_invented_step(steps):
    env, actors=fixture();s=native.SemanticState(env,'place_container_plate',[],actors)
    buffer=EpisodeBuffer(10,100000,time.monotonic()+60);buffer.reset(s.capture())
    scene=native.RecordingScene(env.scene,buffer,lambda:{'joint_drive_position':np.zeros(2,np.float32)},s.capture)
    env.scene=scene
    for _ in range(steps):scene.step()
    scene.flush()
    assert buffer.steps==(steps+14)//15
    s.endpoint(buffer.frames[-1],buffer.steps,buffer.times[-1])
    before=[v.copy() for v in buffer.frames[-1].values()]
    env.robot.left_gripper_val=.9  # Logical change after the final physical step.
    with pytest.raises(ValueError,match='endpoint cache'):s.endpoint(buffer.frames[-1],buffer.steps,buffer.times[-1])
    assert all(np.array_equal(a,b) for a,b in zip(before,buffer.frames[-1].values()))
    assert scene.physics_steps==steps


@pytest.mark.parametrize('damage',['shape','precision','pose','cache','modelbool'])
def test_endpoint_rejects_saved_state_mismatch(damage):
    env,actors=fixture();s=native.SemanticState(env,'place_container_plate',[],actors);f=s.capture()
    if damage=='shape':f['state__actor_pose_wxyz']=f['state__actor_pose_wxyz'][:2]
    elif damage=='precision':f['state__actor_pose_wxyz']=f['state__actor_pose_wxyz'].astype(float)
    elif damage=='pose':f['state__actor_pose_wxyz'][3,0]+=.1
    elif damage=='cache':f['state__gripper_command_cache']=f['state__gripper_command_cache'].astype(np.float32)
    elif damage=='modelbool':env.container_id=True
    with pytest.raises(ValueError):s.endpoint(f,0,0)


def recipe(task='place_container_plate'):
    return {'id':f'robotwin.{task}.randomized.script.v1','task_id':task,'provider':native.PROVIDER,
            'benchmark_id':'robotwin','backend_id':'sapien','release':'1.1.0','method':'SCRIPT_PLANNER',
            'robot_id':'aloha-agilex','control_mode':'native_dense_joint_position_velocity',
            'sampling_preset':'randomized','robotwin_task_config':'randomized'}


@pytest.mark.parametrize('key,value',[('task_id','shake_bottle'),('provider','robotwin_expert'),('sampling_preset','clean'),
 ('robotwin_task_config','clean'),('release','1.0.0'),('id','robotwin.place_container_plate.clean.script.v1'),
 ('robot_id','panda'),('control_mode','native_expert'),('backend_id','mujoco'),('method','SOURCE_REPLAY')])
def test_only_exact_two_recipe_bindings_allowed_before_native(key,value,tmp_path):
    value_recipe=recipe();value_recipe[key]=value
    with pytest.raises(ValueError,match='Unregistered'):
        native.generate({'recipe':value_recipe,'request':{},'execution':{}},tmp_path,lambda *a,**k:None)


def test_generic_reader_accepts_float64_cache_without_policy_observation_leak(tmp_path):
    env,actors=fixture();s=native.SemanticState(env,'place_container_plate',[],actors)
    b=EpisodeBuffer(3,100000,time.monotonic()+30);b.reset(s.capture());initial=s.endpoint(b.frames[0],0,0)
    env.container.actor.p=env.plate.actor.p.copy()
    b.append({'command__joint_drive_position':np.zeros((15,2),np.float32)},s.capture(),0,False,False,60_000_000)
    final=s.endpoint(b.frames[-1],1,60_000_000)
    metadata={'task_id':'place_container_plate','profile':{'semantic_objects':s.objects,'semantic_schema':native.SCHEMA,
       'semantic_object_bindings':s.bindings,'predicate_endpoints':{'initial':initial,'final':final}},
       'quality':{'native_success':True},'provenance':{'provider':native.PROVIDER}}
    relative=write_episode(tmp_path,'candidate-000000',b.finish(),metadata)
    m,z=read_episode(tmp_path,relative)
    assert z['state__gripper_command_cache'].dtype==np.float64
    assert m['profile']['semantic_objects']=={'container':3,'plate':1}
    assert not any(k.startswith('obs__') and 'cache' in k for k in z)


def test_catalog_scoped_dispatch_only_changes_two_randomized_recipes():
    tree=ast.parse(Path(catalog.__file__).read_text())
    func=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='get_catalog')
    loop=next(x for x in func.body if isinstance(x,ast.For) and isinstance(x.iter,ast.Subscript)
              and isinstance(x.iter.value,ast.Call) and isinstance(x.iter.value.func,ast.Name)
              and x.iter.value.func.id=='manifest' and x.iter.value.args[0].value=='robotwin')
    records=[];tasks=json.loads((Path(catalog.ROOT)/'config/runtime-specs/robotwin/tasks.json').read_text())
    exec(compile(ast.Module(body=[loop],type_ignores=[]),'<isolated-recipe-definitions>','exec'),
         {'manifest':lambda name:tasks,'add':lambda item,runtime:records.append(item)})
    selected=[r for r in records if r['provider']==native.PROVIDER]
    assert len(records)==100 and {r['id'] for r in selected}=={recipe(t)['id'] for t in native.TASK_ROLES}
    assert all(r['release']=='1.1.0' for r in selected)
    assert all(r['provider']=='robotwin_expert' and r['release']=='1.0.0' for r in records
               if r['task_id'] in native.TASK_ROLES and r['sampling_preset']=='clean')
    assert provider_registry.registration(native.PROVIDER)['module']=='native_robotwin_semantic'
    assert 'local_platform/generation/native_robotwin.py' in provider_registry.registration(native.PROVIDER)['sources']


def test_old_selected_identity_cannot_open_new_contract_gate(monkeypatch,tmp_path):
    from local_platform.runners import robotwin
    monkeypatch.setattr(catalog,'_runtime',lambda *a:{'available':True,'reason':'','source_path':'/fixed/source','python':'/fixed/python'})
    monkeypatch.setattr(catalog,'runtime_root',lambda:tmp_path)
    monkeypatch.setattr(robotwin,'source_identity',lambda *a:{'assets':{'revision':'fixed'}})
    monkeypatch.setattr(robotwin,'asset_reason',lambda *a:'')
    ids={recipe(t)['id'] for t in native.TASK_ROLES};monkeypatch.setattr(catalog,'_evidence',lambda:{})
    rows=catalog.get_catalog(recipe_ids=ids)['items'];old_gate={}
    for row in rows:
        old={k:v for k,v in row.items() if k not in {'execution','identity_sha256','available','reason','validation_status','validation_evidence'}}
        old.update(provider='robotwin_expert',release='1.0.0')
        execution={**row['execution'],'code_sha256':catalog.code_identity('robotwin_expert')}
        old_gate[row['id']]={'status':'passed','accepted_episodes':20,'identity_sha256':catalog.canonical_hash({'recipe':old,'execution':execution})}
    monkeypatch.setattr(catalog,'_evidence',lambda:old_gate)
    assert all(not r['available'] and r['validation_evidence'] is None for r in catalog.get_catalog(recipe_ids=ids)['items'])


@pytest.mark.parametrize('late_change',[False,True])
def test_generate_records_native_expert_and_closes_even_on_late_cache_change(monkeypatch,tmp_path,late_change):
    import sys
    from local_platform.runners import robotwin, robocasa
    envs=[]
    class Joint:
        type='revolute'
        def get_name(self):return 'joint1'
        def get_drive_mode(self):return 'force'
        def get_stiffness(self):return 1000.
        def get_damping(self):return 200.
        def get_force_limit(self):return 1.e30
    entity=SimpleNamespace(get_active_joints=lambda:[Joint()])
    class Env:
        def __init__(self):self.closed=False;envs.append(self)
        def setup_demo(self,**args):
            fake,actors=fixture();self.__dict__.update(fake.__dict__);self.plan_success=True
        def play_once(self):
            self.container.actor.p=self.plate.actor.p.copy()
            for _ in range(15):self.scene.step()
            if late_change:self.robot.left_gripper_val=.9
        def planned_joints_legal(self):return True,0.
        def close_env(self,**kw):self.closed=True
    monkeypatch.setattr(robotwin,'source_identity',lambda p:{'source_path':str(tmp_path),'revision':'test'})
    monkeypatch.setattr(robotwin,'asset_reason',lambda *a:'')
    monkeypatch.setattr(robotwin,'_configuration',lambda *a:({},'aloha-agilex'))
    monkeypatch.setattr(robocasa,'catalog',lambda *a:{'tasks':[{'id':'place_container_plate','native_id':'place_container_plate'}]})
    monkeypatch.setattr(native,'_activate',lambda *a:None)
    monkeypatch.setattr(native,'_unstable_error_type',lambda source:type('OfficialUnstable',(Exception,),{}))
    monkeypatch.setattr(native,'robot_entities',lambda *a:[entity])
    calls=[]
    def command(*a):
        calls.append(len(calls));return {k:np.asarray([len(calls)],np.float32) for k in ('joint_drive_position','joint_drive_velocity','feedforward_force')}
    monkeypatch.setattr(native,'drive_command',command)
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:True)))
    core=SimpleNamespace(__version__='test');monkeypatch.setitem(sys.modules,'sapien',SimpleNamespace(core=core))
    monkeypatch.setitem(sys.modules,'sapien.core',core)
    monkeypatch.setattr(native.importlib,'import_module',lambda name:SimpleNamespace(place_container_plate=Env))
    monkeypatch.setattr(native_robotwin,'generate',lambda *a:pytest.fail('old generate delegate called'))
    monkeypatch.setattr(native,'generation_loop',lambda spec,out,emit,run,**kw:run(0,42,time.monotonic()+30,1000000))
    spec={'recipe':recipe(),'request':{'max_steps':20},'execution':{'source_path':str(tmp_path)}}
    if late_change:
        with pytest.raises(ValueError,match='endpoint cache'):native.generate(spec,tmp_path,lambda *a:None)
    else:
        arrays,profile,quality,provenance=native.generate(spec,tmp_path,lambda *a:None)
        assert profile['semantic_objects']=={'container':3,'plate':1}
        assert profile['predicate_endpoints']['initial']['native_success'] is False
        assert profile['predicate_endpoints']['final']['native_success'] is True
        assert arrays['state__gripper_command_cache'].shape==(2,2)
        assert arrays['command__valid_substeps'].all()
        np.testing.assert_array_equal(arrays['command__joint_drive_position'][0,:,0],np.arange(1,16))
        assert provenance['provider']==native.PROVIDER and quality['physics_steps']==15
    assert len(calls)==15 and envs[0].closed


def test_swallowed_guard_error_stays_fatal_after_role_is_restored():
    env,actors=fixture();s=native.SemanticState(env,'place_container_plate',[],actors)
    old=env.container;env.container=Wrapper(old.actor)
    try:s.verify()
    except ValueError:pass
    env.container=old
    with pytest.raises(ValueError,match='role changed'):s.capture()
