"""Saved native state, actual cameras, six-axis commands and public-client loop."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pytest

from tests.resources.test_composed_task_worker import PANDA
from local_platform.composed_tasks import worker as task_worker
from local_platform.composed_tasks.runtime import NativePushRuntime, digest
from local_platform.resource_evaluation.contract import build_contract, validate_contract
from local_platform.resource_evaluation.native import PolicyRuntime, _quat_multiply
from local_platform.scene_composition import worker as composition_worker

ROOT = Path(__file__).resolve().parents[2]


def _contract(request, **changes):
    kwargs = dict(max_steps=3, policy_seed=2**32-1, instruction_text=request["task"]["data"]["instruction"],
                  instruction_locale="zh", algorithm="pi05-libero", capture=True, control_period_seconds=.02)
    return build_contract(**{**kwargs, **changes})


def _runtime(request, contract=None):
    import mujoco as mj
    initial = task_worker.execute(request)
    model, summary = composition_worker._compose(request["composition"], mj, np)
    summary["source_composed_model_identity_sha256"] = summary["model_identity_sha256"]
    summary["task_native_option_overrides"] = {"integrator": {"composition": int(model.opt.integrator), "task": "implicitfast"}}
    model.opt.integrator = mj.mjtIntegrator.mjINT_IMPLICITFAST
    summary["model_identity_sha256"] = digest({"composition": summary["source_composed_model_identity_sha256"],
        "task_native_option_overrides": summary["task_native_option_overrides"]})
    runtime = PolicyRuntime(mj, np, model, summary, request["task"], initial["runtime_identity"],
                            contract=contract or _contract(request), deadline=time.monotonic()+60)
    runtime.restore(initial["snapshot"])
    return runtime, initial


def test_frozen_contract_rejects_tampering_and_separates_seeds(composed_task_worker_native_request):
    contract = _contract(composed_task_worker_native_request)
    assert validate_contract(contract) == contract
    assert contract["timing"]["execution_horizon"] == 5
    assert contract["timing"]["period_matches_source"] is False
    assert composed_task_worker_native_request["composition"]["seed"] == 2**63-1
    assert contract["policy_seed"] == 2**32-1
    tampered = deepcopy(contract)
    tampered["action"]["rotation_scale_rad"] = 0
    tampered["sha256"] = digest({k: v for k, v in tampered.items() if k != "sha256"})
    with pytest.raises(ValueError, match="frozen"):
        validate_contract(tampered)
    with pytest.raises(ValueError, match="uint32"):
        _contract(composed_task_worker_native_request, policy_seed=2**63-1)


def test_exact_restore_and_real_six_axis_ik_without_original_state_mutation(composed_task_worker_native_request, monkeypatch):
    runtime, initial = _runtime(composed_task_worker_native_request)
    before = runtime.integration_state()
    assert np.array_equal(before, initial["snapshot"]["values"])
    monkeypatch.setattr(NativePushRuntime, "initialize", lambda *_: pytest.fail("Policy evaluation may not initialize"))
    monkeypatch.setattr(NativePushRuntime, "trial", lambda *_: pytest.fail("Policy evaluation may not use expert trial"))
    runtime.restore(initial["snapshot"])
    angle = .1
    delta = np.array([np.cos(angle/2), 0., 0., np.sin(angle/2)])
    desired = _quat_multiply(delta, runtime.data.xquat[runtime.tcp_body])
    target = runtime.tcp().copy()
    solved = runtime.ik_pose(target, desired, runtime.data.qpos[runtime.qadr])
    assert np.array_equal(before, runtime.integration_state())
    scratch = runtime.scratch
    scratch.qpos[runtime.qadr] = solved
    runtime.mj.mj_kinematics(runtime.model, scratch)
    assert np.linalg.norm(runtime.tcp(scratch)-target) < 1e-4
    assert abs(np.dot(scratch.xquat[runtime.tcp_body], desired)) > .999999
    result = runtime.step_policy([0., 0., 0., 0., 0., .2, 1.])
    assert result["applied"]["delta_rotation_world_rad"] == pytest.approx([0., 0., .1])
    assert result["applied"]["gripper_masked_source_value"] == 1.
    assert runtime.data.ctrl[list(runtime.auxiliary)] == pytest.approx([0.])
    assert np.linalg.norm(np.array(result["applied"]["ik_joint_targets_rad"])-initial["observation"]["joint_positions"]) > .01
    assert runtime.data.time-initial["observation"]["simulation_seconds"] == pytest.approx(.02)
    assert not result["success"]
    runtime.close()


def test_physical_success_requires_five_stable_steps_without_expert_phase(composed_task_worker_native_request):
    runtime, _ = _runtime(composed_task_worker_native_request)
    observation = deepcopy(runtime.baseline)
    observation["object_position_m"] = list(runtime.baseline["goal_position_m"])
    observation["object_linear_velocity_m_s"] = [0., 0., 0.]
    observation["contacts"] = {"robot_object": False, "object_supported": True}
    assert runtime.predicate(observation)["checks"]["robot_contact_observed"] is False
    runtime.contact_steps = 1
    for expected in range(1, 6):
        measured = runtime.predicate(observation)
        assert measured["consecutive_success_steps"] == expected
        assert all(measured["checks"].values())
    observation["contacts"]["object_supported"] = False
    assert runtime.predicate(observation)["consecutive_success_steps"] == 0
    runtime.close()


def _subprocess_probe(tmp_path, composed_task_worker_native_request, source):
    request = tmp_path / "native-request.json"
    request.write_text(json.dumps(composed_task_worker_native_request))
    env = {**os.environ, "PYTHONPATH": str(ROOT),
           "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl", "LIBGL_ALWAYS_SOFTWARE": "1",
           "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json"}
    program = "import json,sys\nfrom pathlib import Path\nimport numpy as np\nfrom tests.resources.test_resource_evaluation_native import _runtime,_contract\nfrom local_platform.composed_tasks import worker as task_worker\ntask_worker._configure_render_device()\nrequest=json.loads(Path(sys.argv[1]).read_text())\n"+source
    result = subprocess.run([sys.executable, "-c", program, str(request), str(tmp_path)],
                            cwd=PANDA, env=env, text=True, capture_output=True, timeout=65)
    assert result.returncode == 0, result.stdout+result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_actual_hand_camera_and_rgb_observation_do_not_change_snapshot(tmp_path, composed_task_worker_native_request):
    report = _subprocess_probe(tmp_path, composed_task_worker_native_request, '''
runtime,initial=_runtime(request)
before=runtime.integration_state()
observation=runtime.policy_observation()
assert np.array_equal(before,runtime.integration_state())
assert set(observation)=={'agentview_image','robot0_eye_in_hand_image','robot0_eef_pos','robot0_eef_quat','robot0_gripper_qpos'}
assert observation['agentview_image'].shape==(256,256,3)
assert observation['agentview_image'].dtype==np.uint8
assert not np.array_equal(observation['agentview_image'],observation['robot0_eye_in_hand_image'])
assert np.array_equal(observation['robot0_eye_in_hand_image'],runtime.last_images['wrist'][::-1,::-1])
assert runtime.last_images['wrist'].std()>5
assert all(observation[key].dtype==np.float32 for key in ('robot0_eef_pos','robot0_eef_quat','robot0_gripper_qpos'))
assert abs(np.linalg.norm(observation['robot0_eef_quat'])-1)<1e-6
image=runtime.last_images['wrist'].copy()
runtime.step_policy([0,0,0,0,0,.2,0])
before=runtime.integration_state()
runtime.render_pair()
assert np.array_equal(before,runtime.integration_state())
assert not np.array_equal(image,runtime.last_images['wrist'])
print(json.dumps({'two_actual_cameras':True,'render_physics_steps':0,'wrist_std':float(runtime.last_images['wrist'].std())}))
runtime.close()
''')
    assert report["two_actual_cameras"] and report["render_physics_steps"] == 0


def test_worker_executes_only_client_actions_and_records_real_command_evidence(tmp_path, composed_task_worker_native_request):
    report = _subprocess_probe(tmp_path, composed_task_worker_native_request, '''
from types import SimpleNamespace
from local_platform.resource_evaluation import worker
from local_platform.models.policy_client import PolicyStep
runtime,initial=_runtime(request)
contract=_contract(request)
identity=worker.runtime_identity()
entry={'instance':{'version_id':'v_saved','data':{'seed':2**63-1}},'task':request['task'],'snapshot':initial['snapshot']}
config={'endpoint':'127.0.0.1:1','scope':{'policy_epoch':'epoch'},'binding':{'model_id':'model','model_manifest_sha256':'manifest'},'token':'private','model_identity':{'weights_sha256':'weights'}}
binding={'identity_sha256':'binding'}
worker._inputs=lambda _: (contract,binding,identity,Path(sys.argv[2]),entry,config)
worker.restore_runtime=lambda *args,**kwargs: runtime
runtime.trial=lambda *_: (_ for _ in ()).throw(AssertionError('Expert must not execute'))
runtime.initialize=lambda *_: (_ for _ in ()).throw(AssertionError('Must restore only'))
class Client:
 def __init__(self,*args): self.closed=False
 def describe(self,**kwargs): return SimpleNamespace(prediction_horizon=10,execution_horizon=5)
 def open_episode(self,*args,**kwargs):
  assert kwargs['policy_seed']==2**32-1
  return 'context'
 def act(self,context,env,episode,sequence,observation,**kwargs):
  assert len(observation)==5 and 'object_position_m' not in observation
  assert kwargs['task_context']['locale']=='zh'
  return PolicyStep(np.asarray([.02,0,0,0,0,.1,1],dtype=np.float32),100 if sequence==1 else 0,'payload-'+str(sequence),sequence,'chunk',sequence-1,10,5)
 def close_episode(self,*args,**kwargs): self.closed=True
 def close(self): assert self.closed
result=worker.execute({'output_dir':sys.argv[2],'max_wall_seconds':60},client_factory=Client)
assert result['execution_status']=='completed',result
episode=result['episodes'][0]
assert episode['seed']==2**63-1 and episode['policy_seed']==2**32-1
assert episode['control_steps']==3 and episode['actual_forward_chunks']==1
assert episode['termination']=='time_limit' and not episode['success']
assert result['official_benchmark_score'] is False
assert len(episode['images'])==4
assert result['resource_evaluation']['renders']['before_wrist_png_base64']!=result['resource_evaluation']['renders']['before_png_base64']
rows=[json.loads(line) for line in (Path(sys.argv[2])/'policy-actions.jsonl').read_text().splitlines()]
assert len(rows)==3 and rows[2]['inference_seq']==3
assert rows[0]['observation_payload_sha256']=='payload-1'
assert rows[0]['applied']['gripper_masked_source_value']==1
assert rows[0]['applied']['auxiliary_controls']=={'actuator8':0.}
assert rows[0]['applied']['delta_rotation_world_rad'][2]>0
assert episode['snapshot_restored_exactly']
print(json.dumps({'control_steps':episode['control_steps'],'actual_forward_chunks':episode['actual_forward_chunks']}))
''')
    assert report == {"control_steps": 3, "actual_forward_chunks": 1}


def test_materialized_saved_instance_policy_timeout_never_advances_physics(tmp_path, resource_evaluation_fixtures_saved_source):
    from local_platform.resource_evaluation import worker
    _, _, package, original, native, initial = resource_evaluation_fixtures_saved_source
    binding = deepcopy(original)
    binding.update(schema_version="resource-evaluation-binding.v1", evaluation_runtime_identity=worker.runtime_identity())
    binding["identity_sha256"] = digest({key: value for key, value in binding.items() if key != "identity_sha256"})
    request = {"schema_version": "composed-model-evaluation-request.v1", "resource_binding": binding,
        "resource_inputs_root": str(package), "frozen_contract": _contract(native,
            instruction_text="Push the object into the target region.", instruction_locale="en"), "output_dir": str(tmp_path),
        "max_wall_seconds": 60, "policy_config": {"endpoint": "127.0.0.1:1", "scope": {"policy_epoch": "epoch"},
            "binding": {"model_id": "model", "model_manifest_sha256": "manifest",
                        "policy_adapter_release_id": "pi05-libero", "io_profile_id": "libero-raw-two-camera-v1"},
            "token": "private", "model_identity": {"weights_sha256": "weights"}}}
    path = tmp_path / "evaluation-request.json"
    path.write_text(json.dumps(request))
    source = '''
import json,sys
from pathlib import Path
from types import SimpleNamespace
from local_platform.resource_evaluation import worker
worker.task_worker._configure_render_device()
class Client:
 def __init__(self,*args): pass
 def describe(self,**kwargs): return SimpleNamespace(prediction_horizon=10,execution_horizon=5)
 def open_episode(self,*args,**kwargs): return 'context'
 def act(self,*args,**kwargs):
  assert kwargs['task_context']['instruction_text']=='Push the object into the target region.'
  assert kwargs['task_context']['locale']=='en'
  raise TimeoutError('Inference result is unknown; do not advance physics')
 def close_episode(self,*args,**kwargs): pass
 def close(self): pass
result=worker.execute(json.loads(Path(sys.argv[1]).read_text()),client_factory=Client)
episode=result['episodes'][0]
assert result['execution_status']=='failed',result
assert episode['termination']=='policy_error',episode
assert episode['snapshot_restored_exactly']
assert episode['initial_observation']==episode['final_observation']
assert episode['control_steps']==episode['actual_forward_chunks']==0
assert episode['trace']['size_bytes']==0
assert (Path(sys.argv[2])/'policy-actions.jsonl').read_bytes()==b''
assert len(episode['images'])==2
print(json.dumps({'snapshot_restored_exactly':True,'executed_commands':0,'termination':episode['termination']}))
'''
    env = {**os.environ, "PYTHONPATH": str(ROOT), "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
           "LIBGL_ALWAYS_SOFTWARE": "1", "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json"}
    completed = subprocess.run([sys.executable, "-c", source, str(path), str(tmp_path)], cwd=ROOT,
                               env=env, text=True, capture_output=True, timeout=65)
    assert completed.returncode == 0, completed.stdout+completed.stderr
    assert json.loads(completed.stdout.strip().splitlines()[-1])["executed_commands"] == 0
