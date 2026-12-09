"""Worker request/lifetime wiring with a synthetic model and evaluator."""
import json
import os

from local_platform.native.input_identity import file_identity
from local_platform.robotwin_serial import worker


def test_worker_passes_frozen_inputs_and_closes_policy_before_publication(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    monkeypatch.setenv('PATH', os.environ['PATH'])
    events = []
    binding_path = tmp_path/'binding.json'
    binding_path.write_text(json.dumps({'python':'/fixture/model-python'}))
    ffmpeg = tmp_path/'ffmpeg'
    ffmpeg.write_bytes(b'fixture')
    identity = {'protocol_id':'robotwin-serial-native.v4'}
    request = {'model_binding_path':str(binding_path), 'model_identity':'a'*64,
               'ffmpeg':{'path':str(ffmpeg),'identity':file_identity(ffmpeg)},
               'configuration':{'task':'stack_blocks_two','difficulty':'easy','episodes':2,'eval_seed':1},
               'source':'/fixture/source','native_identity':identity,'ownership':{'run_id':'fixture'},
               'request_sha256':'b'*64}

    class Policy:
        def __init__(self, command, model, **kwargs):
            assert command[0] == '/fixture/model-python' and model == 'a'*64
            assert kwargs['bind_parent'] and kwargs['pass_fds'] == ()
            assert callable(kwargs['process_starting']) and callable(kwargs['process_started'])
            events.append('open')
        def __enter__(self): return self
        def __exit__(self, *_):
            assert not (tmp_path/'native-result.json').exists()
            events.append('closed')
        def export_state(self): return {'fixture':True}

    def evaluate(source, task, difficulty, policy, output, **kwargs):
        assert (source, task, difficulty) == ('/fixture/source','stack_blocks_two','easy')
        on_episode = kwargs.pop("on_episode")
        assert kwargs == {'episodes':2,'eval_seed':1,'expected_identity':identity}
        on_episode({"episode_index": 0, "success": False})
        row = json.loads((output / "live-episodes.jsonl").read_text())
        assert (row["run_id"], row["task_id"], row["success"]) == ("fixture", task, False)
        assert json.loads((output/'phase.json').read_text()) == {'phase':'evaluating'}
        events.append('native')
        return {'fixture':True}

    monkeypatch.setattr(worker,'binding_identity',lambda _: 'a'*64)
    monkeypatch.setattr(worker,'JsonPolicyProcess',Policy)
    monkeypatch.setattr(worker,'evaluate',evaluate)
    worker.run(request,tmp_path,())
    assert events == ['open','native','closed']
    result=json.loads((tmp_path/'native-result.json').read_text())
    assert result['request_sha256']=='b'*64 and result['invocation']==request['configuration']
    assert result['schema']=='robotwin-serial-native-result.v1'
