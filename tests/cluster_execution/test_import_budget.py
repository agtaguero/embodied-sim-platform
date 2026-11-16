import resource
import pytest

from local_platform.generation.worker import constrain_import_memory


def test_import_uses_allocated_memory_and_respects_existing_hard_limit(monkeypatch):
    calls = []
    monkeypatch.setenv('SIM_PLATFORM_MEMORY_MIB', '700')
    monkeypatch.setattr(resource, 'getrlimit', lambda kind: (resource.RLIM_INFINITY, 600 * 1024**2))
    monkeypatch.setattr(resource, 'setrlimit', lambda kind, limits: calls.append((kind, limits)))
    constrain_import_memory()
    assert calls == [(resource.RLIMIT_AS, (600 * 1024**2, 600 * 1024**2))]


@pytest.mark.parametrize('value', ['', '0', '-1', 'auto', '1.5', '１'])
def test_import_rejects_missing_or_invalid_admission(monkeypatch, value):
    monkeypatch.setenv('SIM_PLATFORM_MEMORY_MIB', value)
    with pytest.raises(RuntimeError, match='admitted memory'):
        constrain_import_memory()
