from types import SimpleNamespace

import httpx
import pytest

from local_platform.generation.cluster_capture import CaptureAllocation, CaptureTransport
from local_platform.cluster_execution.models import AttemptFenced


class Handle:
    def __init__(self):
        self.attempt_id, self.fencing_token = 'attempt-capture', 9
        self.cancelled = 0
        self.inputs_cleaned = 0
        self.attempt = {'pod_uid': 'pod-current', 'state': 'running', 'cleanup_complete': False,
                        'envelope': {'requirements': {'cpu_slots': 2}}}
        self.executor = SimpleNamespace(
            store=SimpleNamespace(worker_token=lambda _: 'private-worker-token'),
            _owned_pods=lambda _: [{'metadata': {'uid': 'pod-current'},
                                   'status': {'phase': 'Running', 'podIP': '10.1.2.3'}}],
            _validate_pod_spec=lambda *_: None)

    def assert_current(self):
        if self.cancelled:
            raise AttemptFenced('Attempt cancelled')

    def cancel(self):
        self.cancelled += 1

    def cleanup_inputs(self):
        self.inputs_cleaned += 1


def transport(handle):
    result = CaptureTransport(handle)
    result.session = {'port': 8081}
    return result


@pytest.mark.parametrize(('operation', 'timeout'), [('step', 35), ('finish', 65)])
def test_lost_capture_response_cancels_and_never_retries(monkeypatch, operation, timeout):
    handle, requests = Handle(), []
    capture = transport(handle)
    class Client:
        def __init__(self, **kwargs):
            assert kwargs == {'timeout': timeout, 'trust_env': False, 'follow_redirects': False}
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def post(self, url, **kwargs):
            requests.append((url, kwargs))
            raise httpx.ReadTimeout('Acknowledgement lost after physics may have advanced')
    monkeypatch.setattr(httpx, 'Client', Client)
    with pytest.raises(httpx.ReadTimeout):
        capture.command(operation, {'deadman': True})
    assert capture.sequence == 1 and capture.failed and handle.cancelled == 1
    assert len(requests) == 1
    assert requests[0][1]['json']['sequence'] == 1
    with pytest.raises(AttemptFenced):
        capture.command(operation, {'deadman': True})
    assert len(requests) == 1


def test_capture_does_not_contact_a_replacement_pod():
    handle = Handle()
    handle.executor._owned_pods = lambda _: [{'metadata': {'uid': 'replacement'},
                                            'status': {'phase': 'Running', 'podIP': '10.9.9.9'}}]
    with pytest.raises(AttemptFenced, match='current running'):
        transport(handle)._endpoint()


def test_capture_retains_remote_allocation_when_reclamation_is_unconfirmed():
    handle = Handle()
    def unavailable(*args, **kwargs):
        raise TimeoutError('Node has not confirmed termination')
    handle.executor.wait = unavailable
    allocation = CaptureAllocation(handle, 'cpu_shared')
    with pytest.raises(TimeoutError):
        allocation.release('cancelled')
    assert handle.cancelled == 1
    assert handle.attempt['cleanup_complete'] is False


def test_capture_success_release_never_cancels_an_accepted_result():
    handle = Handle()
    handle.attempt.update(state='succeeded', cleanup_complete=True)
    allocation = CaptureAllocation(handle, 'cpu_shared')
    allocation.release('completed')
    assert handle.cancelled == 0
    assert handle.inputs_cleaned == 1
