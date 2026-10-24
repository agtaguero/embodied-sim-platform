from pathlib import Path
from types import SimpleNamespace
import time

import numpy as np
import pytest

from local_platform.generation import robocasa_sources as source
from local_platform.generation import source_replay_robocasa as replay
from local_platform.generation.native import CandidateStop, EpisodeBuffer


def test_native_permutation_preserves_original_float64_values():
    raw = np.arange(36,dtype=np.float64).reshape(3,12) + np.float64(.12345678912345)
    out = replay.native_actions(raw)
    assert out.dtype == raw.dtype
    assert np.array_equal(out[:,7:11],raw[:,:4])
    assert np.array_equal(out[:,:7],raw[:,5:])
    assert np.array_equal(out[:,11],raw[:,4])
    with pytest.raises(ValueError):replay.native_actions(raw.astype(np.float32))


def test_asset_relocation_allows_reviewed_internal_parent_path_only():
    path = source.asset_path('/old/robocasa/models/assets/fixtures/cabinets/../../textures/ceramic.png','/runtime')
    assert str(path).endswith('fixtures/cabinets/../../textures/ceramic.png')
    for value in ('/old/robocasa/models/assets/../../../secret','https://example/model.obj','/arbitrary/model.obj'):
        with pytest.raises(ValueError):source.asset_path(value,'/runtime')
    with pytest.raises(ValueError):source.relative_path('../outside')


class Native:
    def __init__(self,success,done=None,dt=.05):
        self.success,self.done,self.dt=success,done or [False]*len(success),dt
        self.sim=SimpleNamespace(data=SimpleNamespace(time=.5))
        self.index=0
        self.submitted=[]
    def step(self,command):
        self.submitted.append(command.copy());self.index+=1;self.sim.data.time+=self.dt
        return {},float(self._check_success()),self.done[self.index-1],{}
    def _check_success(self):return self.success[self.index-1] if self.index else False


def run(monkeypatch,env):
    def frame(env,obs,*,native_done=False):
        return {'state__native_success':np.asarray(env._check_success()),
                'state__native_done':np.asarray(native_done),
                'obs__rgb':np.full((2,2,3),env.index,np.uint8)}
    monkeypatch.setattr(replay,'observation_frame',frame)
    raw=np.arange(len(env.success)*12,dtype=np.float64).reshape(-1,12)
    buffer=EpisodeBuffer(10,10000,time.monotonic()+10)
    buffer.reset(frame(env,{}))
    first=replay.execute_commands(env,raw,buffer)
    return raw,first,buffer.finish()


def test_first_success_does_not_terminate_or_discard_source_suffix(monkeypatch):
    env=Native([True,False,True])
    raw,first,arrays=run(monkeypatch,env)
    assert first==1 and len(env.submitted)==3
    assert np.array_equal(arrays['command__source_lerobot_action'],raw)
    assert arrays['state__native_success'].tolist()==[False,True,False,True]
    assert arrays['state__native_done'].tolist()==[False]*4
    assert arrays['terminated'].tolist()==[False,False,True]
    assert arrays['sim_time_ns'].tolist()==[0,50000000,100000000,150000000]


def test_transient_success_with_failed_final_state_is_rejected(monkeypatch):
    with pytest.raises(CandidateStop,match='without_final_native_success'):
        run(monkeypatch,Native([True,False]))


def test_early_native_done_and_extra_physics_step_are_rejected(monkeypatch):
    with pytest.raises(CandidateStop,match='before_source_exhausted'):
        run(monkeypatch,Native([True,True],[True,False]))
    with pytest.raises(ValueError,match='clock differs'):
        run(monkeypatch,Native([True],dt=.1))
