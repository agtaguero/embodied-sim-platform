"""Guarded RGB readback contract tests; no native engine, renderer or policy."""
from copy import deepcopy
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.robocasa_execution import io, native


@pytest.fixture
def readback(monkeypatch):
    events = []
    integration_spec = object()
    integration = np.array([.15, .2, .3, .4, .5], dtype=np.float64)
    data = SimpleNamespace(time=.15, _data=SimpleNamespace(integration=integration))
    context = SimpleNamespace(gl_ctx=SimpleNamespace(_context=object()), con=SimpleNamespace(offWidth=640, offHeight=480))
    physical = np.array([.15, .2, .3], dtype=np.float64)
    controls = SimpleNamespace(callback=None, error=None, pixels=None)

    def forbidden(*args, **kwargs):
        pytest.fail("Readback must not step/reset/forward/refresh observations or run controllers")

    monkeypatch.setattr(np.random, "seed", forbidden)
    def state_size(model, spec):
        assert spec is integration_spec
        return len(integration)

    def get_state(model, native_data, destination, spec):
        assert spec is integration_spec
        events.append("integration-state")
        destination[:] = native_data.integration

    mujoco = SimpleNamespace(mjtState=SimpleNamespace(mjSTATE_INTEGRATION=integration_spec),
                             mj_stateSize=state_size, mj_getState=get_state)
    macros = SimpleNamespace(IMAGE_CONVENTION="opengl")
    monkeypatch.setitem(sys.modules, "mujoco", mujoco)
    monkeypatch.setitem(sys.modules, "robosuite.macros", macros)
    monkeypatch.setitem(sys.modules, "robosuite.utils.mjcf_utils",
                        SimpleNamespace(IMAGE_CONVENTION_MAPPING={"opengl": 1, "opencv": -1}))
    monkeypatch.setattr(native.importlib, "import_module", forbidden)
    row_image = np.broadcast_to(np.arange(256, dtype=np.uint8)[:, None, None], (256, 256, 3)).copy()

    def render(*, camera_name, width, height, depth):
        assert (width, height, depth) == (256, 256, False)
        events.append(camera_name)
        if controls.callback:
            controls.callback()
        if controls.error:
            raise controls.error
        return row_image.copy() if controls.pixels is None else controls.pixels

    sim = SimpleNamespace(model=SimpleNamespace(_model=object()), data=data,
                          _render_context_offscreen=context, render=render,
                          get_state=lambda: SimpleNamespace(flatten=lambda: physical.copy()),
                          step=forbidden, forward=forbidden)
    arm = SimpleNamespace(goal_pos=np.array([.1, .2, .3]), goal_ori=np.eye(3),
                          interpolator_pos=SimpleNamespace(goal=np.ones(3), step=2, order=1),
                          interpolator_ori=None, run_controller=forbidden, set_goal=forbidden)
    composite = SimpleNamespace(part_controllers={"right": arm},
                                _applied_action_dict={"right": np.zeros(6)}, set_goal=forbidden)
    env = SimpleNamespace(sim=sim, rng=np.random.default_rng(7), timestep=3, cur_time=.15,
                          done=False, model_timestep=.002, control_timestep=.05,
                          robots=[SimpleNamespace(composite_controller=composite)],
                          step=forbidden, reset=forbidden, _get_observations=forbidden)
    raw = {name: np.arange(size, dtype=np.float32) for name, size in io.STATE_FIELDS}
    raw.update({name: np.full((256, 256, 3), 11, dtype=np.uint8) for name in io.CAMERAS})
    raw.update({io.INSTRUCTION: "Close the toaster oven door.", "extra": {"preserved": [1, 2]}})
    owner = native.NativeRoboCasa.__new__(native.NativeRoboCasa)
    owner._pid, owner._closed, owner._faulted = os.getpid(), False, False
    owner._env = SimpleNamespace(unwrapped=SimpleNamespace(env=env), step=forbidden, reset=forbidden)
    owner.seed, owner.steps, owner.reset_count, owner._ended = 7, 3, 2, True
    owner._last_observation = raw
    saved_rng = np.random.get_state()
    yield SimpleNamespace(owner=owner, env=env, sim=sim, arm=arm, context=context,
                          physical=physical, integration=integration, controls=controls,
                          events=events, macros=macros, pixels=row_image)
    np.random.set_state(saved_rng)


@pytest.mark.parametrize("convention, first_row, last_row", [("opengl", 255, 0), ("opencv", 0, 255)])
def test_rerender_uses_official_sensor_then_gym_orientation_at_horizon(readback, convention, first_row, last_row):
    case = readback
    case.macros.IMAGE_CONVENTION = convention
    before = deepcopy(case.owner._last_observation)
    result = case.owner.rerender_observation()
    for name in io.CAMERAS:
        assert np.all(result[name][0] == first_row)
        assert np.all(result[name][-1] == last_row)
        assert np.array_equal(case.owner._last_observation[name], before[name])
    for name, _ in io.STATE_FIELDS:
        assert np.array_equal(result[name], before[name])
        result[name][:] = -1
        assert np.array_equal(case.owner._last_observation[name], before[name])
    assert result[io.INSTRUCTION] == before[io.INSTRUCTION]
    result["extra"]["preserved"].append(3)
    assert case.owner._last_observation["extra"] == before["extra"]
    assert [e for e in case.events if e != "integration-state"] == [name.removeprefix("video.") for name in io.CAMERAS]
    assert case.events.count("integration-state") == 4  # Before, and after each read.
    assert (case.owner.steps, case.owner.reset_count, case.owner._ended) == (3, 2, True)
    assert case.sim._render_context_offscreen is case.context
    assert not case.owner._faulted and not case.owner._closed


@pytest.mark.parametrize("mutation", [
    "integration", "physical", "simulation_time", "env_rng", "numpy_rng", "steps", "reset_count",
    "ended", "timestep", "cur_time", "done", "goal", "interpolator", "cache", "context", "gl_context", "gl_handle", "render_context",
])
def test_rerender_rejects_state_or_context_mutation_without_restoring_it(readback, mutation):
    case = readback

    def mutate():
        if mutation == "integration": case.integration[-1] += 1  # Not in sim.get_state().
        elif mutation == "physical": case.physical[-1] += 1
        elif mutation == "simulation_time": case.sim.data.time += 1
        elif mutation == "env_rng": case.env.rng.random()
        elif mutation == "numpy_rng": np.random.random()
        elif mutation == "steps": case.owner.steps += 1
        elif mutation == "reset_count": case.owner.reset_count += 1
        elif mutation == "ended": case.owner._ended = False
        elif mutation == "timestep": case.env.timestep += 1
        elif mutation == "cur_time": case.env.cur_time += 1
        elif mutation == "done": case.env.done = True
        elif mutation == "goal": case.arm.goal_pos[0] += 1
        elif mutation == "interpolator": case.arm.interpolator_pos.step += 1
        elif mutation == "cache": case.owner._last_observation[io.STATE_ORDER[0]][0] += 1
        elif mutation == "context": case.sim._render_context_offscreen = deepcopy(case.context)
        elif mutation == "gl_context": case.context.gl_ctx = object()
        elif mutation == "gl_handle": case.context.gl_ctx._context = object()
        elif mutation == "render_context": case.context.con = deepcopy(case.context.con)

    case.controls.callback = mutate
    with pytest.raises(native.NativeBoundaryError, match="changed during RGB readback") as caught:
        case.owner.rerender_observation()
    assert caught.value.stage == "rerender"
    assert case.events.count("integration-state") == 2
    assert len([e for e in case.events if e != "integration-state"]) == 1
    assert case.owner._faulted and not case.owner._closed
    assert case.env.sim is case.sim
    if mutation == "integration": assert case.integration[-1] == 1.5
    with pytest.raises(RuntimeError, match="faulted"):
        case.owner.observation()


@pytest.mark.parametrize("mutate", [False, True])
def test_render_exception_still_checks_after_state_and_faults(readback, mutate):
    case = readback
    case.controls.error = RuntimeError("actual renderer failure")
    if mutate:
        case.controls.callback = lambda: case.integration.fill(9)
    with pytest.raises(native.NativeBoundaryError, match="changed during RGB readback" if mutate else "actual renderer failure"):
        case.owner.rerender_observation()
    assert case.events.count("integration-state") == 2
    assert case.owner._faulted and not case.owner._closed
    if mutate: assert np.all(case.integration == 9)


@pytest.mark.parametrize("fault", ["no_context", "closed_gl_context", "resize", "bad_pixels", "unknown_convention"])
def test_readback_never_creates_context_or_accepts_invalid_images(readback, fault):
    case = readback
    if fault == "no_context": case.sim._render_context_offscreen = None
    elif fault == "closed_gl_context": case.context.gl_ctx._context = None
    elif fault == "resize": case.context.con.offWidth = 128
    elif fault == "bad_pixels": case.controls.pixels = np.zeros((256, 256, 3), dtype=np.float32)
    elif fault == "unknown_convention": case.macros.IMAGE_CONVENTION = "unknown"
    with pytest.raises(native.NativeBoundaryError):
        case.owner.rerender_observation()
    assert case.owner._faulted
    if fault != "bad_pixels": assert not case.events


@pytest.mark.parametrize("state", ["closed", "faulted", "not_reset"])
def test_readback_owner_guards_remain_active(readback, state):
    if state == "closed": readback.owner._closed = True
    elif state == "faulted": readback.owner._faulted = True
    else: readback.owner._last_observation = None
    with pytest.raises(RuntimeError):
        readback.owner.rerender_observation()
    assert not readback.events
