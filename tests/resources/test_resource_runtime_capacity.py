"""Runtime identity probes share admission with their caller or acquire CPU."""
from contextlib import nullcontext
import json
from types import SimpleNamespace

import pytest

from local_platform.native.serde import digest
from local_platform.resource_evaluation.bindings import ResourceEvaluationBindings

pytest_plugins = ['tests.resources.test_resource_evaluation_service']


@pytest.mark.parametrize('borrowed', [False, True])
def test_runtime_probe_budgets_threads_and_reuses_running_lease(setup, monkeypatch, borrowed):
    service, manager, *_ = setup
    capacity = manager.compute_lock
    capacity.configure(cpu_slots=1)
    identity = {'source_runtime_identity': {'versions': {'python': 'test', 'numpy': 'test', 'mujoco': 'test'}}}
    identity['sha256'] = digest(identity)
    observed = []

    def popen(command, **kwargs):
        assert capacity.snapshot()['active_count'] == 1
        assert kwargs['env']['SIM_PLATFORM_CPU_THREADS'] == '1'
        assert len(kwargs['pass_fds']) == 3
        observed.append(kwargs['env']['CUDA_VISIBLE_DEVICES'])
        return SimpleNamespace(returncode=0, args=command,
            communicate=lambda **_: (json.dumps(identity).encode(), b''))

    monkeypatch.setattr('local_platform.resource_evaluation.bindings.SupervisedProcess', popen)
    monkeypatch.setattr('local_platform.resource_evaluation.bindings.reap_process', lambda _: None)
    allocation = capacity.claim('run', 'probe-owner', mode='gpu') if borrowed else nullcontext(None)
    with allocation as lease:
        result = ResourceEvaluationBindings.runtime(service.bindings, lease=lease)
        assert result['evaluation_runtime_identity'] == identity
        assert capacity.snapshot()['active_count'] == int(borrowed)
    assert observed == [lease.gpu_uuid if borrowed else '']
    assert not service.bindings.leases.processes
