"""CPU lifecycle regression checks; no simulator, GPU or model imports."""
from pathlib import Path
from types import SimpleNamespace
import weakref

import pytest

from local_platform.robocasa_execution import native as guard


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.setattr(guard, '_POISONED', False)
    events, current = [], {'handle': None}

    class EGL:
        def __init__(self, handle): self.handle = handle
        def make_current(self):
            events.append(('bind', self.handle)); current['handle'] = self.handle
        def free(self):
            events.append(('gl-free', self.handle, current['handle'])); current['handle'] = None

    class Context:
        def __init__(self, sim, handle): self.sim, self.gl_ctx = sim, EGL(handle)
        def __del__(self):
            events.append(('mjr-free', self.gl_ctx.handle, current['handle']))
            self.gl_ctx.free()

    class Sim:
        def __init__(self, handle): self._render_context_offscreen = Context(self, handle)
        def free(self): del self._render_context_offscreen

    class Env:
        renderer, has_renderer, has_offscreen_renderer = 'mjviewer', False, True
        hard_reset, deterministic_reset = True, False
        def __init__(self):
            self.sim, self.viewer, self.before_construct = None, None, lambda: None
        def _destroy_viewer(self):
            if self.viewer is not None:
                self.viewer.close()
                self.viewer = None
        def _destroy_sim(self):
            events.append(('destroy',))
            self.sim.free(); self.sim = None
        def reset(self, *args, **kwargs):
            self.before_construct()
            events.append(('original', args, kwargs))
            return 'original-result'

    return Env, EGL, Sim, events, current


def test_old_context_is_freed_in_own_context_before_original_reset(fixture):
    Env, EGL, Sim, events, current = fixture
    env = Env(); env.sim = Sim('old')
    renderer = weakref.ref(env.sim._render_context_offscreen)
    gl = weakref.ref(env.sim._render_context_offscreen.gl_ctx)
    current['handle'] = 'other'
    def before():
        assert renderer() is None and gl() is None
        assert env.sim is None
        events.append(('new-construction-boundary',))
    env.before_construct = before
    guard._install_reset_guard(Env, EGL)
    assert env.reset('unchanged-positional', seed=None) == 'original-result'
    assert events == [('bind', 'old'), ('destroy',), ('mjr-free', 'old', 'old'),
                      ('gl-free', 'old', 'old'), ('new-construction-boundary',),
                      ('original', ('unchanged-positional',), {'seed': None})]


@pytest.mark.parametrize('field,value', [('renderer','mujoco'), ('has_renderer',True),
    ('has_offscreen_renderer',False), ('hard_reset',False), ('deterministic_reset',True)])
def test_other_reset_paths_are_delegated_without_cleanup(fixture, field, value):
    Env, EGL, _, events, _ = fixture
    env = Env(); env.sim = object(); setattr(env, field, value)
    guard._install_reset_guard(Env, EGL)
    assert env.reset() == 'original-result'
    assert events == [('original', (), {})]


def test_first_constructor_reset_has_no_old_sim_and_install_is_idempotent(fixture):
    Env, EGL, _, events, _ = fixture
    guard._install_reset_guard(Env, EGL)
    installed = Env.reset
    guard._install_reset_guard(Env, EGL)
    assert Env.reset is installed
    assert Env().reset() == 'original-result'
    assert events == [('original', (), {})]


def test_empty_offscreen_slot_needs_no_context_binding(fixture):
    Env, EGL, Sim, events, _ = fixture
    env = Env(); env.sim = Sim('old')
    env.sim._render_context_offscreen = None
    events.clear()
    guard._install_reset_guard(Env, EGL)
    env.reset()
    assert events == [('destroy',), ('original', (), {})]


@pytest.mark.parametrize('stage', ['viewer', 'bind', 'destroy', 'original'])
def test_failure_propagates_without_fallback_or_new_reset(fixture, stage):
    Env, EGL, Sim, events, _ = fixture
    def fail(*args, **kwargs): raise RuntimeError(stage + ' failure')
    if stage == 'original': Env.reset = fail
    env = Env(); env.sim = Sim('old')
    if stage == 'viewer': env._destroy_viewer = fail
    if stage == 'bind': env.sim._render_context_offscreen.gl_ctx.make_current = fail
    if stage == 'destroy': env._destroy_sim = fail
    guard._install_reset_guard(Env, EGL)
    with pytest.raises(RuntimeError, match=stage + ' failure'): env.reset()
    assert not any(event[0] == 'original' for event in events)
    if stage == 'bind': assert not any(event[0] == 'destroy' for event in events)
    if stage == 'viewer': assert not events


def test_wrong_context_type_fails_before_destroy_or_reset(fixture):
    Env, EGL, Sim, events, _ = fixture
    env = Env(); env.sim = Sim('old')
    guard._install_reset_guard(Env, type('OtherEGL', (), {}))
    with pytest.raises(RuntimeError, match='pinned EGL'): env.reset()
    assert events == []


def test_failed_cleanup_that_leaves_sim_cannot_construct_another(fixture):
    Env, EGL, Sim, events, _ = fixture
    env = Env(); env.sim = Sim('old')
    env._destroy_sim = lambda: None
    guard._install_reset_guard(Env, EGL)
    with pytest.raises(RuntimeError, match='survived'): env.reset()
    assert events == [('bind', 'old')]
    assert guard._POISONED


def test_external_renderer_reference_poison_owner_before_new_sim(fixture):
    Env, EGL, Sim, events, _ = fixture
    env = Env(); env.sim = Sim('old')
    retained = env.sim._render_context_offscreen
    guard._install_reset_guard(Env, EGL)
    with pytest.raises(RuntimeError, match='Old renderer survived'): env.reset()
    assert env.sim is None and guard._POISONED
    assert events == [('bind', 'old'), ('destroy',)]
    assert retained.gl_ctx.handle == 'old'


def test_viewer_reference_is_released_before_old_renderer_and_new_reset(fixture):
    Env, EGL, Sim, events, _ = fixture
    env = Env(); env.sim = Sim('old')
    renderer = weakref.ref(env.sim._render_context_offscreen)
    class Viewer:
        def __init__(self): self.renderer = env.sim._render_context_offscreen
        def close(self):
            events.append(('viewer-close',))
            del self.renderer
    env.viewer = Viewer()
    def before():
        assert env.viewer is None and renderer() is None
    env.before_construct = before
    guard._install_reset_guard(Env, EGL)
    env.reset()
    assert events == [('viewer-close',), ('bind', 'old'), ('destroy',),
                      ('mjr-free', 'old', 'old'), ('gl-free', 'old', 'old'), ('original', (), {})]


@pytest.mark.parametrize('backend', ['egl', 'osmesa'])
def test_load_installs_only_egl_guard_before_gym_construction(fixture, monkeypatch, tmp_path, backend):
    Env, EGL, _, _, _ = fixture
    source, suite = tmp_path / 'robocasa-source', tmp_path / 'robosuite-source'
    calls = []
    def make():
        calls.append('make')
        assert hasattr(Env.reset, '_robocasa_reset_adapter') is (backend == 'egl')
    gym = SimpleNamespace(make=make)
    modules = {
        'robocasa': SimpleNamespace(__file__=str(source / 'robocasa/__init__.py')),
        'robosuite': SimpleNamespace(__file__=str(suite / 'robosuite/__init__.py')),
        'gymnasium': gym,
        'robocasa.utils.dataset_registry_utils': SimpleNamespace(get_task_horizon=lambda task: 450),
        'robosuite.utils.binding_utils': SimpleNamespace(_MUJOCO_GL=backend),
        'robosuite.environments.base': SimpleNamespace(MujocoEnv=Env),
        'robosuite.renderers.context.egl_context': SimpleNamespace(EGLGLContext=EGL),
    }
    imports = []
    def load(name):
        imports.append(name)
        return modules[name]
    monkeypatch.setattr(guard.importlib, 'import_module', load)
    monkeypatch.setattr(guard.sys, 'path', list(guard.sys.path))
    result = guard._load(source, {'robosuite_source': {'path': str(suite)}, 'task_id': 'CloseToasterOvenDoor', 'horizon': 450})
    assert result is gym and not calls
    assert ('robosuite.renderers.context.egl_context' in imports) is (backend == 'egl')
    result.make()
