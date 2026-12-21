"""Provider-local declarations and shared implementations have distinct identities."""
import pytest

from local_platform.generation import provider_registry as registry
from local_platform.generation.robocasa_shared import source_repositories


G1 = 'robocasa_mimicgen'
DRAWERS = 'robocasa_mimicgen_drawers'
CLOSE = 'robocasa_mimicgen_close_microwave'
OPEN = 'robocasa_mimicgen_open_microwave'
DOORS = 'robocasa_mimicgen_close_cabinet'
OPEN_DOORS = 'robocasa_mimicgen_open_cabinet'
REPLAY = 'robocasa_source_replay'
REGISTRY_REPLAY = 'robocasa_registry_source_replay'
MIMICGEN = {G1, DRAWERS, CLOSE, OPEN, DOORS, OPEN_DOORS}
PROVIDERS = MIMICGEN | {REPLAY, REGISTRY_REPLAY}
PREFIX = 'local_platform/generation/'


@pytest.fixture
def identity_checkout(tmp_path):
    names = {name for provider in PROVIDERS for name in registry.code_sources(provider)}
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((registry.ROOT / name).read_bytes())
    return tmp_path


@pytest.mark.parametrize('name,affected', [
    (PREFIX + 'robocasa_mimicgen.py', {G1}),
    (PREFIX + 'robocasa_mimicgen_runtime.py', {G1}),
    (PREFIX + 'robocasa_mimicgen_source.py', {G1}),
    ('config/generation/robocasa-mimicgen.json', {G1}),
    (PREFIX + 'robocasa_mimicgen_tasks.py', {CLOSE, OPEN}),
    ('config/generation/robocasa-mimicgen-tasks/CloseMicrowave.json', {CLOSE}),
    (PREFIX + 'robocasa_shared/mimicgen.py', MIMICGEN),
    (PREFIX + 'robocasa_shared/source_conversion.py', MIMICGEN),
    (PREFIX + 'robocasa_shared/source_repositories.py', MIMICGEN),
    (PREFIX + 'robocasa_shared/object_scratch.py', PROVIDERS),
    (PREFIX + 'robocasa_shared/mimicgen_recording.py', {CLOSE, OPEN, DOORS, OPEN_DOORS}),
    (PREFIX + 'robocasa_shared/replay.py', {REPLAY, REGISTRY_REPLAY}),
    (PREFIX + 'source_replay_robocasa.py', {REPLAY}),
])
def test_identity_changes_only_for_actual_dependents(identity_checkout, name, affected):
    before = {provider: registry.code_identity(provider, identity_checkout) for provider in PROVIDERS}
    path = identity_checkout / name
    path.write_bytes(path.read_bytes() + b'\n')
    changed = {provider for provider in PROVIDERS
               if registry.code_identity(provider, identity_checkout) != before[provider]}
    assert changed == affected


def test_new_shared_helper_does_not_invalidate_unrelated_providers(identity_checkout):
    before = {provider: registry.code_identity(provider, identity_checkout) for provider in PROVIDERS}
    (identity_checkout / PREFIX / 'robocasa_shared/future_helper.py').write_text('# unrelated helper\n')
    assert {provider: registry.code_identity(provider, identity_checkout) for provider in PROVIDERS} == before


@pytest.mark.parametrize('revision,status', [('different-revision', ''), ('fixed-revision', ' M tracked.py')])
def test_frozen_source_verifier_rejects_changed_or_dirty_source(tmp_path, monkeypatch, revision, status):
    source = tmp_path / '.runtimes/sources/robocasa-source'
    source.mkdir(parents=True)
    calls = []

    def git(command, **kwargs):
        assert command[:3] == ['git', '-C', str(source)]
        from local_platform.native.environment import allowed_environment
        assert kwargs == {'text': True, 'stderr': source_repositories.subprocess.PIPE, 'timeout': 15,
                          'env': allowed_environment()}
        calls.append(command[3:])
        return revision if command[3] == 'rev-parse' else status

    monkeypatch.setattr(source_repositories.subprocess, 'check_output', git)
    with pytest.raises(ValueError, match='clean frozen official source: robocasa'):
        source_repositories.frozen_sources(tmp_path, {
            'robocasa': {'directory': 'robocasa-source', 'revision': 'fixed-revision'}})
    assert calls[0] == ['rev-parse', 'HEAD']
    if revision == 'fixed-revision':
        assert calls[1] == ['status', '--porcelain', '--untracked-files=no', '--ignore-submodules=untracked']


def test_frozen_source_verifier_propagates_git_failure(tmp_path, monkeypatch):
    source = tmp_path / '.runtimes/sources/robocasa-source'
    source.mkdir(parents=True)
    failure = source_repositories.subprocess.TimeoutExpired('git', 15)

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(source_repositories.subprocess, 'check_output', fail)
    with pytest.raises(source_repositories.subprocess.TimeoutExpired) as raised:
        source_repositories.frozen_sources(tmp_path, {
            'robocasa': {'directory': 'robocasa-source', 'revision': 'fixed-revision'}})
    assert raised.value is failure
