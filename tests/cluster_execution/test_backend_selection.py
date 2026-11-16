import pytest

from local_platform.cluster_execution.service import ClusterService


@pytest.mark.parametrize('backend,path,message', [
    ('kubernetes', None, 'requires'), ('unknown', None, 'must be'),
    ('local', '/configured/cluster.json', 'conflicts')])
def test_invalid_backend_configuration_never_falls_back_to_local(tmp_path, monkeypatch, backend, path, message):
    monkeypatch.setenv('SIM_PLATFORM_EXECUTION_BACKEND', backend)
    monkeypatch.delenv('SIM_PLATFORM_CLUSTER_CONFIG', raising=False)
    if path:
        monkeypatch.setenv('SIM_PLATFORM_CLUSTER_CONFIG', path)
    with pytest.raises(ValueError, match=message):
        ClusterService.from_environment(tmp_path)


def test_unconfigured_instance_remains_local(tmp_path, monkeypatch):
    monkeypatch.delenv('SIM_PLATFORM_EXECUTION_BACKEND', raising=False)
    monkeypatch.delenv('SIM_PLATFORM_CLUSTER_CONFIG', raising=False)
    assert ClusterService.from_environment(tmp_path) is None
