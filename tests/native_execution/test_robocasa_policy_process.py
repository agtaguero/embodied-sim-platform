"""Real child-process fault injection; the fake worker is never model evidence."""
import json
import os
from pathlib import Path
import sys

import numpy as np
import pytest

from local_platform.robocasa_execution import io
from local_platform.robocasa_execution.process import JsonPolicyProcess, PolicyError, PolicyTimeout


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[2]))
    path = tmp_path / "synthetic_worker.py"
    path.write_text('''import sys, json, time
import numpy as np
from local_platform.robocasa_execution import policy, io
mode = sys.argv[1]
class Fake:
 identity_sha256 = "a"*64
 metadata = {"profile":io.PROFILE,"prediction_horizon":50,"execution_horizon":5,
             "action_dtype":"float32" if mode=="old_dtype" else "float64",
             "action_width":14 if mode=="wrong_profile" else 12,"synthetic_worker":True}
 def __init__(self): self.count=0;self.key=[0,0]
 def export_state(self):
  return {"schema":"robocasa-pi05-rng.v1","identity_sha256":self.identity_sha256,
          "policy_sha256":policy.POLICY_SHA256,"forward_count":self.count,
          "rng":{"implementation":"threefry2x32","key_data":self.key}}
 def restore_state(self,state):
  self.count=state["forward_count"];self.key=state["rng"]["key_data"];return state
 def reset(self):return {"reseeded":False,"rng":self.export_state()["rng"]}
 def prepare_case(self,value):return value
 def predict(self, packet):
  if mode=="timeout":time.sleep(30)
  if packet.get("schema") == policy.native_input.SCHEMA: policy.native_input.decode(packet)
  else: policy.decode_observation(packet)
  before=self.export_state()["rng"];self.count+=1;self.key=[self.count,99]
  a=np.full((50,7 if mode=="wrong_width" else 12),0.125,dtype=np.float64)
  if mode=="precision":a[0,6]=a[0,11]=np.nextafter(0.5,0.0)
  if mode.startswith("nonfinite_"):a[int(mode.split("_")[1]),0]=np.nan
  digest=policy._digest(a.astype("<f4" if mode=="float32_digest" else "<f8").tobytes())
  if mode=="tamper_low_bits":a[0,0]=np.nextafter(a[0,0],1.0)
  return {"actions":a.tolist(),"forward":{"index":self.count,
    "real_model_forward":False,"identity_sha256":self.identity_sha256,
    "observation_sha256":packet["observation_sha256"],
    "actions_sha256": "0"*64 if mode=="tamper" else digest,
    "rng_before":before,"rng_after":self.export_state()["rng"]}}
Fake.predict_native = Fake.predict
if mode=="wrong_width":policy._pack_action_chunk=lambda value:value
policy.serve(Fake)
''')
    return lambda mode="normal", **kw: JsonPolicyProcess(
        [sys.executable, str(path), mode], "a" * 64, startup_timeout=5,
        stderr_path=tmp_path / (mode + ".log"), **kw)


@pytest.fixture
def observation():
    return {"profile": io.PROFILE, "state": np.zeros(16, dtype=np.float32),
            "images": {key: np.zeros((256, 256, 3), dtype=np.uint8) for key in io.CAMERAS},
            "instruction": "Close the blender lid"}


def test_complete_child_roundtrip_and_fresh_process_rng_restore(worker, observation):
    with worker(allow_synthetic=True) as child:
        assert child.reset()["rng"]["key_data"] == [0, 0]
        assert child.predict_chunk(observation).shape == (50, 12)
        state = child.export_state()
        assert state["forward_count"] == 1
        assert child.reset()["rng"] == state["rng"]
        with pytest.raises(PolicyError):
            child.restore_state(state)
    assert child.process.poll() is not None
    with worker(allow_synthetic=True) as restored:
        assert restored.restore_state(state) == state
        restored.predict_chunk(observation)
        assert restored.export_state()["forward_count"] == 2


def test_default_does_not_admit_synthetic_model(worker):
    with pytest.raises(PolicyError, match="Synthetic"):
        worker()


def test_bilateral_profile_cannot_handshake_as_mobile_model(worker):
    with pytest.raises(PolicyError, match="dimensions"):
        worker("wrong_profile", allow_synthetic=True)


def test_float32_worker_cannot_handshake_as_native_float64(worker):
    with pytest.raises(PolicyError, match="dimensions"):
        worker("old_dtype", allow_synthetic=True)


def test_child_roundtrip_preserves_native_control_thresholds(worker, observation):
    with worker("precision", allow_synthetic=True) as child:
        actions = child.predict_chunk(observation)
        assert actions.dtype == np.float64
        assert actions[0, 6] == actions[0, 11] == np.nextafter(0.5, 0.0)
        mapped = io.gym_action(actions[0])
        assert mapped["action.gripper_close"][0] < 0.5
        assert mapped["action.control_mode"][0] < 0.5
        assert child.forward_count == 1


@pytest.mark.parametrize("mode", ["tamper", "wrong_width", "tamper_low_bits", "float32_digest"])
def test_invalid_actions_close_owned_child_without_accepting_a_forward(worker, observation, mode):
    child = worker(mode, allow_synthetic=True)
    with pytest.raises(PolicyError):
        child.predict_chunk(observation)
    assert child.process.poll() is not None and child.forward_count == 0


def test_prediction_timeout_closes_process_and_never_replays(worker, observation):
    child = worker("timeout", allow_synthetic=True, timeout=.2)
    with pytest.raises(PolicyTimeout):
        child.predict_chunk(observation)
    assert child.process.poll() is not None and child.forward_count == 0
    with pytest.raises(PolicyError, match="closed"):
        child.predict_chunk(observation)




def test_native_evaluator_input_uses_same_owned_process_and_rng(worker, observation):
    from tests.native_execution.test_robocasa_native_reference import model_input
    with worker(allow_synthetic=True) as child:
        actions = child.predict_native(model_input())
        assert actions.shape == (50, 12) and child.forward_count == 1
        child.predict_chunk(observation)
        assert child.forward_count == 2
        assert child.export_state()["forward_count"] == 2
