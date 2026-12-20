"""Task resources follow registered model qualification, never request budgets."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.configuration import ClusterProfile, GPUClass
from local_platform.models.cluster_qualification import ClusterModelQualifications
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.native_adapter import execution_profile
from local_platform.cluster_execution.service import ClusterService
from local_platform.execution_capacity.resources import Resources


def profiles():
    cpu = ClusterProfile('environment', 'test/cpu@sha256:' + 'a' * 64,
                         ('service.evaluation',), Resources(1, 512, 0, 1024))
    gpu = GPUClass('qualified', 'NVIDIA-A100', 40960, {'nvidia.com/gpu.product': 'NVIDIA-A100',
                   'execution.sim-platform.io/gpu-sharing': 'exclusive'})
    model = ClusterProfile('registered-model', 'test/model@sha256:' + 'b' * 64,
        ('service.model_qualification', 'service.native', 'service.evaluation', 'service.external_validation'),
        Resources(4, 8192, 32768, 8192), gpu_class=gpu, qualification={'vla': {'algorithms': ['groot17-libero10']}})
    return cpu, model


def service_for(cpu, model):
    service = object.__new__(ClusterService)
    service.executor = SimpleNamespace(configuration=SimpleNamespace(profiles={cpu.id: cpu, model.id: model}),
        resolve_profile=lambda route, handler: model if route == 'external_model_validation.dep' else cpu)
    service.model_qualifications = SimpleNamespace(binding=lambda model_id, profile: {'qualification_sha256': 'c' * 64})
    return service


def test_registered_model_chooses_its_profile_over_environment_business_route():
    cpu, profile = profiles()
    service = service_for(cpu, profile)
    record = {'status': 'READY', 'cluster_profile_id': profile.id, 'cluster_profile_sha256': profile.sha256,
              'cluster_image_digest': profile.image, 'cluster_qualification_sha256': 'c' * 64}
    models = SimpleNamespace(_get=lambda table, model_id: record)
    assert service.profile_for_model(None, models, 'service.evaluation', 'generic_run') == cpu
    assert service.profile_for_model('model', models, 'service.evaluation', 'generic_run') == profile
    service.executor.configuration.profiles[profile.id] = replace(profile, resources=Resources(4, 4096, 32768, 8192))
    with pytest.raises(AttemptFenced, match='current target-image'):
        service.profile_for_model('model', models, 'service.evaluation', 'generic_run')


def test_model_route_requires_current_proof_and_handler_authority():
    cpu, profile = profiles()
    service = service_for(cpu, profile)
    record = {'status': 'READY', 'cluster_profile_id': profile.id, 'cluster_profile_sha256': profile.sha256,
              'cluster_image_digest': profile.image, 'cluster_qualification_sha256': 'old'}
    models = SimpleNamespace(_get=lambda *_: record)
    with pytest.raises(AttemptFenced, match='registered qualification'):
        service.profile_for_model('model', models, 'service.evaluation', 'generic_run')
    record['cluster_qualification_sha256'] = 'c' * 64
    with pytest.raises(AttemptFenced, match='does not authorize'):
        service.profile_for_model('model', models, 'capture', 'capture')


def test_managed_external_model_uses_its_deployment_validation_profile():
    cpu, profile = profiles()
    service = service_for(cpu, profile)
    service.executor.configuration.routes = {'external_model_validation.dep': profile.id}
    checked = []
    service.external_models = SimpleNamespace(consumer_identity=lambda: 'consumer',
        route_for=lambda deployment: 'external_model_validation.' + deployment,
        registry=SimpleNamespace(model=lambda *_a, **_k: {'status': 'READY', 'deployment': {'id': 'dep'}}),
        projection=lambda identifier, selected: checked.append((identifier, selected.id)))
    assert service.profile_for_model('mv_model', None, 'service.evaluation', 'generic_run') == profile
    assert checked == [('mv_model', profile.id)]


def test_native_catalog_policy_does_not_query_registered_model_store():
    cpu, _ = profiles()
    called = []
    cluster = SimpleNamespace(profile_for_model=lambda *args: called.append(args) or cpu)
    models = object()
    service = SimpleNamespace(source='robodojo_native', manager=SimpleNamespace(models=models))
    assert execution_profile(cluster, service, {'model_id': 'image-owned-catalog-policy'}) == cpu
    assert called == [(None, models, 'service.native', 'robodojo_native')]


def test_vla_algorithm_override_is_frozen_independently_of_later_default_route(tmp_path):
    cpu, profile = profiles()
    configuration = SimpleNamespace(routes={'model_validation.groot17-libero10': profile.id},
                                    profiles={profile.id: profile})
    calls = []
    executor = SimpleNamespace(configuration=configuration, store=SimpleNamespace(directory=tmp_path),
        resolve_profile=lambda route, handler: calls.append((route, handler)) or profile)
    qualification = ClusterModelQualifications(SimpleNamespace(executor=executor))
    assert qualification._profile('vla', algorithm='groot17-libero10') == profile
    assert calls == [('model_validation.groot17-libero10', 'service.model_qualification')]
    configuration.routes.clear()
    frozen = {'cluster_profile_id': profile.id, 'cluster_profile_sha256': profile.sha256,
              'cluster_image_digest': profile.image}
    assert qualification._profile('vla', model=frozen) == profile
    assert len(calls) == 1


def test_model_adapters_are_attached_once_before_reconciliation():
    service = ClusterService(SimpleNamespace())
    with pytest.raises(RuntimeError, match='attached before'):
        service.start()
    adapters = dict(model_qualifications=object(), external_models=object(), native_routing=object())
    service.attach_model_adapters(**adapters)
    assert (service.model_qualifications, service.external_models, service.native_routing) == tuple(adapters.values())
    with pytest.raises(RuntimeError, match='already attached'):
        service.attach_model_adapters(**adapters)
    assert service.thread is None
