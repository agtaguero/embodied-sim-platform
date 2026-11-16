"""Device binding is independent of host ordinals and never broadens a lease."""
import os
from types import SimpleNamespace

import pytest

from local_platform.native import allocated_resources as resources
from local_platform.native.resource_requirements import run_mode


def test_egl_matches_uuid_not_cuda_or_host_index(monkeypatch):
    monkeypatch.setenv('SIM_PLATFORM_ASSIGNED_GPU', 'GPU-b')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', 'GPU-b')
    monkeypatch.setenv('SIM_PLATFORM_CPU_SLOTS', '3')
    monkeypatch.setenv('SIM_PLATFORM_CPU_THREADS', '3')
    monkeypatch.setattr(resources, '_verify_cuda', lambda assigned: None)
    monkeypatch.setattr(resources, '_egl_devices', lambda: [(7, 'GPU-a'), (3, 'GPU-b')])
    assert resources.configure_worker('egl') == 3
    assert os.environ['MUJOCO_EGL_DEVICE_ID'] == '3'
    assert os.environ['CUDA_VISIBLE_DEVICES'] == 'GPU-b'


@pytest.mark.parametrize('devices', [[(1, 'GPU-a')], [(1, 'GPU-b'), (2, 'GPU-b')]])
def test_egl_rejects_missing_or_ambiguous_allocated_device(monkeypatch, devices):
    monkeypatch.setattr(resources, '_egl_devices', lambda: devices)
    with pytest.raises(RuntimeError, match='exactly one'):
        resources.configure_egl('GPU-b')


def test_worker_cannot_override_lease_or_render_on_cpu_lease(monkeypatch):
    monkeypatch.setenv('SIM_PLATFORM_ASSIGNED_GPU', 'GPU-b')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', 'GPU-a')
    with pytest.raises(RuntimeError, match='differs'):
        resources.configure_worker()
    monkeypatch.delenv('SIM_PLATFORM_ASSIGNED_GPU')
    monkeypatch.setenv('SIM_PLATFORM_CPU_SLOTS', '2')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '')
    assert resources.configure_worker() is None
    with pytest.raises(RuntimeError, match='requires a GPU'):
        resources.configure_worker('egl')


def test_cpu_thread_count_uses_allocation(monkeypatch):
    monkeypatch.setenv('SIM_PLATFORM_CPU_THREADS', '7')
    monkeypatch.setenv('OMP_NUM_THREADS', '4')
    assert resources.cpu_threads() == 7
    monkeypatch.setenv('SIM_PLATFORM_CPU_THREADS', '0')
    with pytest.raises(ValueError):
        resources.cpu_threads()


def test_physical_allocation_is_not_frozen_input_identity():
    assert resources.renderer_identity({'CUDA_VISIBLE_DEVICES': 'GPU-a', 'MUJOCO_EGL_DEVICE_ID': '3'}) == resources.renderer_identity({'CUDA_VISIBLE_DEVICES': 'GPU-b', 'MUJOCO_EGL_DEVICE_ID': '8'})


@pytest.mark.parametrize('benchmark', ['maniskill', 'libero', 'robocasa', 'robotwin', 'simpler', 'robodojo'])
def test_every_rendered_evaluation_entrypoint_declares_gpu(benchmark):
    assert run_mode({'benchmark_id': benchmark, 'purpose': 'model_evaluation'}) == 'gpu'
    assert run_mode({'benchmark_id': benchmark, 'purpose': 'environment_smoke_test'}) == 'gpu'


def test_unregistered_execution_cannot_guess_resource_requirements():
    with pytest.raises(ValueError, match='no declared'):
        run_mode({'benchmark_id': 'unknown'})


def test_isaac_uses_physical_renderer_index_and_masked_physics(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    import sys
    class AppLauncher:
        _SIM_APP_CFG_TYPES = {}
        def _resolve_device_settings(self, args):
            args.update(active_gpu=0, physics_gpu=0, multi_gpu=True)
        def _resolve_kit_args(self, args):
            self._kit_args = []
    monkeypatch.setitem(sys.modules, 'isaaclab', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'isaaclab.app', SimpleNamespace(AppLauncher=AppLauncher))
    monkeypatch.setenv('SIM_PLATFORM_ASSIGNED_GPU', 'GPU-b')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', 'GPU-b')
    monkeypatch.setenv('SIM_PLATFORM_CPU_THREADS', '3')
    monkeypatch.setenv('SIM_PLATFORM_CPU_SLOTS', '3')
    monkeypatch.setenv('SIM_PLATFORM_CPU_THREADS', '3')
    monkeypatch.setattr(resources, '_verify_cuda', lambda assigned: None)
    monkeypatch.setattr(resources.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout='9, GPU-b\n'))
    resources.configure_isaaclab()
    args = {}
    AppLauncher()._resolve_device_settings(args)
    assert args == {'device': 'cuda:0', 'active_gpu': 9, 'physics_gpu': 0,
                    'multi_gpu': False, 'max_gpu_count': 1, 'limit_cpu_threads': 3}
    monkeypatch.setattr(sys, 'argv', ['entry.py'])
    launcher = AppLauncher()
    launcher._resolve_kit_args({})
    assert launcher._kit_args == ['--/app/tokens/data=' + str(tmp_path / 'kit-runtime/data'),
                                  '--/app/tokens/logs=' + str(tmp_path / 'kit-runtime/logs'),
                                  '--/persistent/physics/numThreads=3']
    assert sys.argv == ['entry.py', *launcher._kit_args]


def test_sapien_default_scene_and_both_renderer_namespaces_use_lease(monkeypatch):
    import sys

    class Device:
        def __init__(self, name):
            self.pci_string = "allocated" if name == "cuda:0" else "other"
            self.cuda_id = 0
        def is_cuda(self):
            return True

    class RenderSystem:
        def __init__(self, device=None):
            self.device = device

    class NativeRenderer:
        def __init__(self, device=None):
            self.device = device

    class CompatibilityRenderer(NativeRenderer):
        def __init__(self, **kwargs):
            super().__init__()

    native = SimpleNamespace(RenderSystem=RenderSystem, SapienRenderer=NativeRenderer)
    exported = SimpleNamespace(RenderSystem=RenderSystem, SapienRenderer=NativeRenderer)
    sapien = SimpleNamespace(Device=Device, render=exported, pysapien=SimpleNamespace(render=native),
                             SapienRenderer=CompatibilityRenderer)
    monkeypatch.setitem(sys.modules, 'sapien', sapien)
    monkeypatch.setattr(resources, '_BOUND_SAPIEN', None)
    resources.configure_sapien('GPU-allocated')
    for namespace in (native, exported):
        assert namespace.RenderSystem().device.pci_string == 'allocated'
        assert namespace.RenderSystem(device='cuda:0').device.pci_string == 'allocated'
        assert namespace.SapienRenderer().device.pci_string == 'allocated'
        with pytest.raises(RuntimeError, match='outside'):
            namespace.RenderSystem(device='cuda:1')
        with pytest.raises(RuntimeError, match='outside'):
            namespace.SapienRenderer(device='cuda:1')
    assert sapien.SapienRenderer().device.pci_string == 'allocated'
    with pytest.raises(RuntimeError, match='outside'):
        sapien.SapienRenderer(device='cuda:1')


@pytest.mark.parametrize('renderer', ['egl', 'sapien', 'kit'])
def test_rendering_requires_gpu_and_cpu_lease_even_for_direct_cli(monkeypatch, renderer):
    monkeypatch.delenv('SIM_PLATFORM_ASSIGNED_GPU', raising=False)
    monkeypatch.delenv('SIM_PLATFORM_CPU_SLOTS', raising=False)
    monkeypatch.delenv('SIM_PLATFORM_CPU_THREADS', raising=False)
    configure = resources.configure_isaaclab if renderer == 'kit' else lambda: resources.configure_worker(renderer)
    with pytest.raises(RuntimeError, match='execution lease'):
        configure()
    monkeypatch.setenv('SIM_PLATFORM_ASSIGNED_GPU', 'GPU-a')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', 'GPU-a')
    with pytest.raises(RuntimeError, match='CPU budget'):
        configure()


def test_native_self_restart_reenters_allocation_boundary(monkeypatch, tmp_path):
    import sys
    from local_platform.native.allocated_entry import _bind_reexec
    calls = []
    script = tmp_path / 'native.py'
    monkeypatch.setattr(os, 'execv', lambda path, argv: calls.append((path, argv)))
    _bind_reexec(script, 'kit')
    os.execv(sys.executable, [sys.executable, str(script), '--seed', '4'])
    assert calls[-1][1] == [sys.executable, '-m', 'local_platform.native.allocated_entry',
                            '--renderer', 'kit', str(script), '--seed', '4']
    os.execv('/usr/bin/other', ['other', 'args'])
    assert calls[-1] == ('/usr/bin/other', ['other', 'args'])
