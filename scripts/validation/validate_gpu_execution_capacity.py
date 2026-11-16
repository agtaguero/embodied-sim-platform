"""Exercise real UUID leases and concurrent CUDA/PhysX child processes.

Use a fresh isolated output directory while the platform and other GPU jobs are
idle. Infrastructure validation only: no benchmark or model qualification.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def child(args):
    from local_platform.native.allocated_resources import configure_worker
    from local_platform.native.cpu_resources import assigned_cpu_threads
    configure_worker('sapien' if args.engine == 'maniskill' else None)
    import torch
    torch.set_num_threads(assigned_cpu_threads())
    assert torch.cuda.device_count() == 1
    selected = os.environ['SIM_PLATFORM_ASSIGNED_GPU']
    actual = 'GPU-' + str(torch.cuda.get_device_properties(0).uuid).removeprefix('GPU-')
    assert actual.lower() == selected.lower(), (actual, selected)
    env = None
    try:
        if args.engine == 'maniskill':
            import gymnasium as gym
            import mani_skill.envs  # noqa: F401  # register native tasks
            from local_platform.runners.maniskill import _enable_gpu_physics
            _enable_gpu_physics(args.runtime_root / '.runtimes/assets/maniskill')
            env = gym.make('PushCube-v1', num_envs=2, obs_mode='rgb',
                           sim_backend='physx_cuda', render_backend='gpu')
            observation, _ = env.reset(seed=42)
            assert str(env.unwrapped.device).startswith('cuda')
            images = [v['rgb'] for v in observation['sensor_data'].values()]
            assert images and all(image.is_cuda and image.shape[-1] == 3 for image in images)
            assert env.unwrapped.backend.render_backend == 'sapien_cuda'
        (args.output / (selected + '.ready')).write_text('ready\n')
        deadline = time.monotonic() + args.timeout
        while not (args.output / 'start').exists():
            if time.monotonic() > deadline:
                raise TimeoutError('Coordinator did not release start barrier')
            time.sleep(.02)
        started = time.time_ns()
        matrix = torch.ones((512, 512), device='cuda')
        until = time.monotonic() + 2
        steps = 0
        while time.monotonic() < until:
            result = matrix @ matrix
            if env is not None:
                env.step(torch.zeros(env.action_space.shape, device='cuda'))
            steps += 1
            torch.cuda.synchronize()
        assert result[0, 0].item() == 512
        report = dict(gpu_uuid=selected, actual_gpu_uuid=actual, engine=args.engine,
                      pid=os.getpid(), started_ns=started, ended_ns=time.time_ns(),
                      steps=steps, torch_version=torch.__version__, passed=True,
                      gpu_rgb_validated=env is not None)
        (args.output / (selected + '.json')).write_text(json.dumps(report, indent=2)+'\n')
    finally:
        if env is not None:
            env.close()


def coordinate(args):
    from local_platform.execution_capacity import ExecutionCapacity
    from local_platform.native.processes import OwnedProcesses
    from scripts.setup.runtime_installation import installation_environment
    args.output.mkdir(parents=True, exist_ok=False)
    capacity = ExecutionCapacity(args.output / 'capacity').start()
    processes, leases, logs = [], [], []
    owner = None
    report = dict(schema='gpu-execution-validation.v1', passed=False,
                  engine=args.engine, requested_devices=args.devices,
                  scope='Infrastructure only; no benchmark or model qualification')
    try:
        owner = OwnedProcesses(args.output/'processes.json')
        snapshot=capacity.configure(gpu_devices=args.devices,task_cpu_slots=args.cpu_threads)
        report['devices'] = snapshot['gpu_devices']
        if not report['devices']:
            raise RuntimeError('No visible GPUs are available for this diagnostic')
        for index,_ in enumerate(report['devices']):
            lease = capacity.claim('validation', str(index), mode='gpu', timeout=0)
            if lease is None:
                raise RuntimeError('Requested GPU could not be leased')
            leases.append(lease)
            log = (args.output / (lease.gpu_uuid + '.log')).open('x'); logs.append(log)
            environment = lease.child_environment(installation_environment(args.runtime_root))
            environment.update(PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE='1',
                               MS_ASSET_DIR=str(args.runtime_root / '.runtimes/assets/maniskill'))
            command = [str(args.runtime_root / '.runtimes/envs/maniskill/bin/python'), '-u', '-B',
                       str(Path(__file__).resolve()), '--child', '--runtime-root', str(args.runtime_root),
                       '--output', str(args.output), '--engine', args.engine, '--timeout', str(args.timeout)]
            processes.append(owner.start(command, cwd=ROOT, env=environment, stdout=log,
                                         pass_fds=lease.pass_fds))
        deadline = time.monotonic() + args.timeout
        while not all((args.output / (lease.gpu_uuid + '.ready')).exists() for lease in leases):
            if any(p.poll() is not None for p in processes):
                raise RuntimeError('GPU child exited before readiness; inspect log')
            if time.monotonic() >= deadline:
                raise TimeoutError('GPU children did not initialize before deadline')
            time.sleep(.05)
        (args.output / 'start').write_text('start\n')
        for p in processes:
            if p.wait(timeout=max(1, deadline-time.monotonic())):
                raise RuntimeError('GPU child failed; inspect log')
        results = [json.loads((args.output / (lease.gpu_uuid + '.json')).read_text()) for lease in leases]
        overlap = min(r['ended_ns'] for r in results) - max(r['started_ns'] for r in results)
        assert overlap > 0 and len({r['actual_gpu_uuid'] for r in results}) == len(report['devices'])
        report.update(passed=True, results=results, overlap_seconds=overlap/1e9,
                      dual_physical_gpu_validated=len(results)==2)
    except Exception as exc:
        report['error'] = str(exc)
    finally:
        cleanup_failed = False
        try:
            if owner is not None:
                owner.close()  # Includes live descendants after the leader exits.
            for lease in leases:
                lease.release(outcome='completed' if report['passed'] else 'failed')
        except Exception as exc:
            cleanup_failed = True
            report.update(passed=False,cleanup_error=str(exc),ownership_retained=True)
        for log in logs:
            log.close()
        report['active_after'] = capacity.snapshot()['active_count']
        if not cleanup_failed:
            capacity.close()
        (args.output / 'report.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, indent=2))
    return 0 if report['passed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--devices', nargs='+', type=int,help='Optional visible GPU indices; default discovers the visible pool')
    parser.add_argument('--cpu-threads',type=int,help='Optional per-task CPU budget; default follows the pool')
    parser.add_argument('--engine', choices=['torch', 'maniskill'], default='maniskill')
    parser.add_argument('--timeout', type=int, default=120)
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.runtime_root = args.runtime_root.resolve(); args.output = args.output.resolve()
    if args.timeout < 5 or args.timeout > 300:
        parser.error('--timeout must be in 5..300 seconds')
    if args.child:
        child(args); return 0
    return coordinate(args)


if __name__ == '__main__':
    raise SystemExit(main())
