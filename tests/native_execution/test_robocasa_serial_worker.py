"""Worker request/lifetime wiring with a synthetic model and evaluator."""
import json
import os
from pathlib import Path

from local_platform.native.input_identity import file_identity
from local_platform.robocasa_serial import worker


def test_worker_passes_frozen_inputs_and_closes_policy_before_publication(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    monkeypatch.setenv('PATH', os.environ['PATH'])
    events = []
    binding_path = tmp_path/'binding.json'
    binding_path.write_text(json.dumps({'python':'/fixture/model-python','source_root':'/fixture/evaluator'}))
    ffmpeg = tmp_path/'ffmpeg'
    ffmpeg.write_bytes(b'fixture')
    identity = {'TaskA': {'fixture':True}}
    request = {'model_binding_path':str(binding_path), 'model_identity':'a'*64,
               'ffmpeg':{'path':str(ffmpeg),'identity':file_identity(ffmpeg)},
               'configuration':{'tasks':[{'task_id':'TaskA','episodes':2,'max_steps':900}],'split':'pretrain','eval_seed':7},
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

    def evaluate(source, evaluator_source, tasks, policy, output, **kwargs):
        assert (source, evaluator_source) == ('/fixture/source','/fixture/evaluator')
        assert tasks == request['configuration']['tasks']
        assert kwargs == {'split':'pretrain','seed':7,'expected_identities':identity}
        assert json.loads((output/'phase.json').read_text()) == {'phase':'evaluating'}
        events.append('native')
        return {'fixture':True}

    monkeypatch.setattr(worker,'load_evaluator',lambda source: events.append('imports'))
    monkeypatch.setattr(worker,'binding_identity',lambda _: 'a'*64)
    monkeypatch.setattr(worker,'JsonPolicyProcess',Policy)
    monkeypatch.setattr(worker,'evaluate',evaluate)
    worker.run(request,tmp_path,())
    assert events == ['imports','open','native','closed']
    result=json.loads((tmp_path/'native-result.json').read_text())
    assert result['request_sha256']=='b'*64 and result['invocation']==request['configuration']
    assert result['schema']=='robocasa-native-sequence-result.v1'


def test_readonly_published_native_assets_check_the_current_tree_and_mounts(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pytest
    from local_platform import robocasa_assets
    from local_platform.native import input_stamp
    from local_platform.robocasa_execution.reference import asset_identity

    project, source = tmp_path / "installation", tmp_path / "source"
    spec = project / "config/runtime-specs/robocasa/assets.json"
    spec.parent.mkdir(parents=True)
    (project / ".runtimes").mkdir()
    checksum = "a" * 64
    spec.write_text(json.dumps({"schema": "robocasa-installed-assets-binding.v1",
                                "manifest": robocasa_assets.MANIFEST, "manifest_sha256": checksum}))
    mounts = {**robocasa_assets.TREES, "inventory": str(Path(robocasa_assets.MANIFEST).parent)}
    for area, relative in mounts.items():
        (source / area).mkdir(parents=True)
        mounted = project / relative
        mounted.parent.mkdir(parents=True, exist_ok=True)
        mounted.symlink_to(source / area, target_is_directory=True)
    leaf = source / "robocasa" / "mesh"
    leaf.write_bytes(b"abc")
    binding = {"layout": "robocasa-native/pretrain-v4", "sha256": "b" * 64}
    seal = input_stamp.replica_seal(source, "source", binding, str(project))
    receipt = tmp_path / input_stamp.SOURCE_RECEIPT
    receipt.write_text(json.dumps({"binding": binding, "directory": str(source), "seal": seal}))
    monkeypatch.setenv("SIM_PLATFORM_FROZEN_MODEL_ROOT", str(tmp_path / "model"))
    monkeypatch.setenv("SIM_PLATFORM_FROZEN_SOURCE_LAYOUT", binding["layout"])
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
    def manifest(root, *, fresh, portable, expected_manifest_sha256):
        assert root == project and portable and not fresh and expected_manifest_sha256 == checksum
        return {"assets_verified": False, "manifest_sha256": checksum}
    monkeypatch.setattr(robocasa_assets, "identity", manifest)
    assert asset_identity(project) == {"assets_verified": True, "manifest_sha256": checksum}
    stamp = leaf.stat()
    leaf.write_bytes(b"xyz")
    os.utime(leaf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(ValueError, match="changed after verified"):
        asset_identity(project)
    location = project / mounts["robocasa"]
    location.unlink()
    location.mkdir()
    with pytest.raises(ValueError, match="native mount differs"):
        asset_identity(project)
