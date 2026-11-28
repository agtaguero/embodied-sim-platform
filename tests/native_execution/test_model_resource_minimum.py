"""Published inference lower bounds cannot be lowered by request or profile data."""
from types import SimpleNamespace
import threading

import pytest

from local_platform.vla.resources import minimum_model_vram, require_model_vram

GROOT = {'algorithm': 'groot17-libero10'}


def profile(requested=16384, device=24576):
    return SimpleNamespace(resources=SimpleNamespace(gpu_memory_mib=requested),
                           gpu_class=SimpleNamespace(memory_mib=device))


def test_minimum_uses_pinned_official_metadata_not_client_resource_fields():
    assert minimum_model_vram({**GROOT, 'gpu_memory_mib': 1, 'minimum_vram_gb': 0}) == 16 * 1024
    assert minimum_model_vram({'algorithm': 'pi05-libero'}) == 0
    assert minimum_model_vram({'algorithm': 'oft-libero10'}) == 0
    assert minimum_model_vram({'algorithm': 'external-policy'}) == 0
    assert require_model_vram(profile(), GROOT) == 16 * 1024
    for invalid in (profile(requested=1), profile(device=8192),
                    SimpleNamespace(resources=SimpleNamespace(gpu_memory_mib=0), gpu_class=None)):
        with pytest.raises(ValueError, match='16384 MiB'):
            require_model_vram(invalid, GROOT)


def test_known_requirement_missing_metadata_fails_closed(monkeypatch):
    from local_platform.vla.catalog import MODELS
    monkeypatch.setitem(MODELS, 'groot17-libero10', {**MODELS['groot17-libero10'], 'runtime': 'missing-runtime'})
    with pytest.raises(FileNotFoundError):
        minimum_model_vram(GROOT)


def test_local_model_validation_and_run_pass_known_minimum_to_atomic_claim(monkeypatch):
    from local_platform.vla.control import PretrainedControl
    from local_platform.runs.manager import Manager
    observed = []
    def claim(*args, **kwargs):
        observed.append(kwargs)
        raise ValueError('stop before any process')
    control = PretrainedControl.__new__(PretrainedControl)
    control.compute_lock = SimpleNamespace(claim=claim)
    control.stop = threading.Event()
    control._owned = lambda _: {**GROOT, 'status': 'VALIDATING'}
    control._update = lambda *a, **kw: None
    with pytest.raises(ValueError, match='stop before'):
        control.execute('model')
    manager = Manager.__new__(Manager)
    manager.store = SimpleNamespace(get=lambda _: {'source_kind': 'qualified_composed_instances',
                                                   'benchmark_id': 'custom', 'model_id': 'model'})
    manager.models = SimpleNamespace(model=lambda _: GROOT)
    manager.compute_lock = SimpleNamespace(claim=claim)
    with pytest.raises(ValueError, match='stop before'):
        manager.execute('run')
    assert len(observed) == 2
    assert all(row['minimum_gpu_memory_mib'] == 16 * 1024 for row in observed)
    assert all(row['workload'] == 'execution' for row in observed)


def test_cloud_qualification_rejects_undersized_profile_before_registration(tmp_path):
    from local_platform.models.cluster_qualification import ClusterModelQualifications, run_qualification
    small = profile(requested=1024)
    small.qualification = {'vla': {'algorithms': ['groot17-libero10']}}
    facade = ClusterModelQualifications(SimpleNamespace(executor=SimpleNamespace(
        store=SimpleNamespace(directory=tmp_path), resolve_profile=lambda *a: small,
        configuration=SimpleNamespace(routes={}))))
    with pytest.raises(ValueError, match='16384 MiB'):
        facade.submit(SimpleNamespace(stop=threading.Event(), models=SimpleNamespace(lock=threading.RLock())), 'vla', algorithm='groot17-libero10')
    context = SimpleNamespace(envelope={'requirements': {'gpu_memory_mib': 1024}})
    with pytest.raises(ValueError, match='minimum VRAM'):
        run_qualification({'kind': 'vla', 'model_id': '0123456789abcdef', **GROOT}, context)


@pytest.mark.parametrize('source,benchmark', [('maniskill_native', 'maniskill'), ('simpler_native', 'simpler'),
    ('robodojo_native', 'robodojo'), ('robotwin_serial_native', 'robotwin'), ('robocasa_serial_native', 'robocasa')])
def test_native_catalog_checkpoint_ids_do_not_query_registered_models(source, benchmark):
    from local_platform.runs.manager import Manager
    manager = Manager.__new__(Manager)
    manager.store = SimpleNamespace(get=lambda _: {'source_kind': source, 'benchmark_id': benchmark,
        'purpose': 'model_evaluation', 'model_id': 'image-owned-checkpoint'})
    manager.models = SimpleNamespace(model=lambda _: pytest.fail('Catalog checkpoint is not a registered model'))
    def claim(*args, **kwargs):
        assert kwargs['minimum_gpu_memory_mib'] == 0
        assert kwargs['mode'] == 'gpu'
        raise ValueError('stop before any process')
    manager.compute_lock = SimpleNamespace(claim=claim)
    with pytest.raises(ValueError, match='stop before'):
        manager.execute('run')


def test_old_qualification_proof_cannot_bypass_consumer_profile_minimum(tmp_path):
    from local_platform.models import cluster_qualification as qualification
    from local_platform.cluster_execution.models import AttemptFenced
    from tests.cluster_execution.test_model_qualification import proof_for
    source = tmp_path / 'weights'
    source.write_bytes(b'synthetic test content')
    proof = proof_for(source)
    proof['model'].update(GROOT)
    proof['qualification_sha256'] = qualification._digest({key: value for key, value in proof.items()
                                                          if key != 'qualification_sha256'})
    context = SimpleNamespace(envelope={'profile_sha256': proof['profile_sha256'],
        'image_digest': proof['image_digest'], 'requirements': {'gpu_memory_mib': 1024}})
    with pytest.raises(AttemptFenced, match='minimum VRAM'):
        qualification.verify_proof(proof, context)
