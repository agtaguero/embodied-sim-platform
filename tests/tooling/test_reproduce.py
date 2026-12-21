"""Cold installation plans, resumable material acquisition and source contracts."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
from threading import Barrier
from urllib.error import HTTPError

import pytest

from scripts.setup import bootstrap_tools, native_materials, reproduce


@pytest.mark.parametrize('missing', ['uv', 'node'])
def test_offline_bootstrap_never_fetches_a_missing_tool(tmp_path, monkeypatch, missing):
    # Exercise the CLI, including the branch that bootstraps the tools without --wheel.
    monkeypatch.delenv('UV_BIN', raising=False)
    monkeypatch.delenv('SIM_PLATFORM_NODE_BIN_DIR', raising=False)
    if missing == 'node':
        existing = tmp_path / '.runtimes/tools/bin/uv'
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b'existing uv')
    monkeypatch.setattr('urllib.request.urlopen', lambda *a, **kw: pytest.fail('Unexpected network transfer'))
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('Unexpected tool execution'))
    script = bootstrap_tools.__file__
    monkeypatch.setattr(sys, 'argv', [script, '--root', str(tmp_path), '--offline'])
    with pytest.raises(ValueError, match=f'Missing verified download in offline mode: .*{missing}-'):
        runpy.run_path(script, run_name='__main__')
    assert not list(tmp_path.rglob('*.partial'))
    if missing == 'node':
        assert existing.read_bytes() == b'existing uv'


@pytest.mark.parametrize('diagnostic,retry', [('RPC failed\nfatal: early EOF', True), ('Authentication failed', False)])
def test_github_fetch_retries_only_a_truncated_release_transfer(tmp_path, monkeypatch, diagnostic, retry):
    commands = []
    def run(args, **kwargs):
        commands.append(args)
        return subprocess.CompletedProcess(args, 128 if len(commands) == 1 else 0, stderr=diagnostic)
    monkeypatch.setattr(subprocess, 'run', run)
    args = ('https://github.com/octo-models/octo.git', tmp_path, 'a' * 40, None)
    if retry:
        bootstrap_tools._fetch_source(*args)
        assert commands[1] == ['git', '-c', 'http.version=HTTP/1.1', *commands[0][1:]]
    else:
        with pytest.raises(subprocess.CalledProcessError):
            bootstrap_tools._fetch_source(*args)
        assert len(commands) == 1


def test_simultaneous_fixed_checkouts_reuse_the_published_source(tmp_path, monkeypatch):
    upstream, target = tmp_path / 'upstream', tmp_path / 'shared checkout'
    subprocess.run(['git', 'init', '-q', upstream], check=True)
    (upstream / 'source').write_text('release')
    subprocess.run(['git', '-C', upstream, 'add', 'source'], check=True)
    subprocess.run(['git', '-C', upstream, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'release'], check=True)
    revision = subprocess.check_output(['git', '-C', upstream, 'rev-parse', 'HEAD'], text=True).strip()
    barrier, run = Barrier(2), subprocess.run
    def concurrent_fetch(args, **kwargs):
        result = run(args, **kwargs)
        if 'fetch' in args:
            assert '--depth=1' in args and '--filter=blob:none' not in args
            barrier.wait(timeout=10)
        return result
    monkeypatch.setattr(subprocess, 'run', concurrent_fetch)
    def install():
        bootstrap_tools.checkout(upstream.as_uri(), revision, target)
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(install) for _ in range(2)]
        for call in calls:
            call.result()
    assert (target / 'source').read_text() == 'release'
    (target / 'source').write_text('local edit')
    with pytest.raises(subprocess.CalledProcessError):
        install()
    assert (target / 'source').read_text() == 'local edit'


def test_plan_in_a_checkout_without_installed_tools(tmp_path):
    src = reproduce.ROOT
    root = tmp_path / 'new clone'
    for name in ('.sim-platform-root', 'scripts/setup/setup_local.sh', 'scripts/setup/reproduce.py',
                 'scripts/setup/runtime_installation.py', 'scripts/lib/project_root.sh', 'scripts/lib/runtime_paths.sh'):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src / name, target)
    def plan(*args):
        output = subprocess.check_output(['bash', root / 'scripts/setup/setup_local.sh', '--plan', *args],
                                         cwd=tmp_path, text=True, env={'PATH': '/usr/bin:/bin'})
        return json.loads(output)['phases']
    phases = plan('--profile', 'full')
    assert len(phases) == len(set(phases))
    assert set(native_materials.phase_actions()) == set(reproduce.PHASES) - reproduce.GROUPS - {'local'}
    for phase in phases:
        assert all(phases.index(dep) < phases.index(phase) for dep in reproduce.PHASES[phase])
    assert {'fixtures', 'benchmarks', 'models', 'generation', 'trajectories', 'reference-clients', 'benchmark-assets'} <= set(phases)
    assert plan('--profile', 'ci') == ['local', 'mesa', 'fixtures', 'browser']
    assert plan('--only', 'pusht-inputs') == ['local', 'pusht-inputs']
    for group in (phases, plan('--only', 'benchmarks')):
        assert {'libero', 'maniskill', 'robocasa', 'simpler', 'robotwin', 'robodojo'} <= set(group)
        assert not {'isaaclab', 'isaacsim-6.2'}.intersection(group)
    assert plan('--only', 'isaaclab') == ['local', 'isaacsim-6.2', 'isaaclab']
    assert {'cpu', 'robosuite'} <= set(phases)
    for folder in ('.runtimes', '.venv', '.cache', '.models', '.local-data'):
        assert not (root / folder).exists()
    assert not list(root.rglob('__pycache__'))


def test_bootstrap_can_execute_each_registered_shell_installer(monkeypatch):
    calls = []
    monkeypatch.setattr(native_materials, 'run', lambda executable, *args: calls.append(executable))
    actions = native_materials.phase_actions()
    for phase in ('benchmark-assets', 'cpu', 'robosuite', 'isaacsim-6.2', 'isaaclab', 'maniskill',
                  'libero', 'simpler', 'robocasa', 'robotwin', 'pi05', 'oft', 'groot17', 'cosmos',
                  'octo', 'generation-libero', 'robocasa-reference'):
        actions[phase]()
    for program in calls:
        if program.suffix == '.sh':
            assert os.access(program, os.X_OK), program


@pytest.mark.parametrize('user_values', [{}, {'UV_HTTP_TIMEOUT': '200', 'UV_CONCURRENT_DOWNLOADS': '2'}])
def test_large_gpu_downloads_preserve_caller_limits(monkeypatch, user_values):
    monkeypatch.setattr(reproduce, 'installation_environment', lambda root: user_values.copy())
    monkeypatch.setattr(sys, 'argv', ['setup_local', '--only', 'robodojo', '--only', 'fixtures'])
    limits = []
    def run(cmd, *, cwd, env):
        limits.append((env.get('UV_HTTP_TIMEOUT'), env.get('UV_CONCURRENT_DOWNLOADS')))
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(subprocess, 'run', run)
    assert reproduce.main() == 0
    supplied = (user_values.get('UV_HTTP_TIMEOUT'), user_values.get('UV_CONCURRENT_DOWNLOADS'))
    assert limits == [supplied, supplied if user_values else ('120', '4'), supplied]


def test_only_cosmos_phase_receives_the_existing_login_path(tmp_path, monkeypatch):
    token = tmp_path / "huggingface/token"
    token.parent.mkdir()
    token.touch()
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.delenv("HF_TOKEN_PATH", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["setup_local", "--only", "cosmos"])
    monkeypatch.setattr(reproduce, "installation_environment", lambda root: {})
    calls = []
    def run(cmd, *, cwd, env):
        calls.append(env.get("HF_TOKEN_PATH"))
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(reproduce.subprocess, "run", run)
    assert reproduce.main() == 0 and calls == [None, None, str(token)]


def test_mesa_reuses_host_driver_and_verifies_new_install(monkeypatch):
    calls = []
    def probe():
        calls.append('probe')
        if len(calls) == 1:
            raise ValueError('missing vendor')
    monkeypatch.setattr(native_materials, 'driver_configuration', probe)
    monkeypatch.setattr(native_materials.platform, 'freedesktop_os_release', lambda: {'ID': 'ubuntu'})
    monkeypatch.setattr(native_materials.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(native_materials, 'run', lambda *args: calls.append(args))
    native_materials.mesa()
    assert calls[0] == calls[-1] == 'probe'
    assert calls[1] == ('/usr/bin/apt-get', 'update')
    assert calls[2][:2] == ('/usr/bin/apt-get', 'install') and 'libegl-mesa0' in calls[2]
    native_materials.mesa()
    assert calls[3:] == ['probe', 'probe']


def test_maniskill_installs_opencv_host_libraries_before_using_them(monkeypatch):
    installed = []
    loaded = []
    def load(library):
        loaded.append(library)
        if library == 'libgthread-2.0.so.0' and not installed:
            raise OSError(library)
    monkeypatch.setattr(native_materials.ctypes, 'CDLL', load)
    monkeypatch.setattr(native_materials.platform, 'freedesktop_os_release', lambda: {'ID': 'ubuntu'})
    monkeypatch.setattr(native_materials.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(native_materials, 'run', lambda *args: installed.append(args))
    native_materials.maniskill_host()
    native_materials.maniskill_host()
    assert installed == [('/usr/bin/apt-get', 'update'),
                         ('/usr/bin/apt-get', 'install', '-y', '--no-install-recommends', 'libgl1', 'libglib2.0-0')]
    assert loaded == ['libGL.so.1', 'libgthread-2.0.so.0'] * 3


@pytest.mark.parametrize('error', ['', 'error while loading shared libraries: libnss3.so', 'browser launch denied'])
def test_browser_installs_host_packages_only_for_missing_libraries(monkeypatch, error):
    monkeypatch.delenv('PLAYWRIGHT_CHROMIUM', raising=False)
    monkeypatch.setattr(native_materials.platform, 'freedesktop_os_release', lambda: {'ID': 'ubuntu'})
    commands = []
    def run(cmd, **kwargs):
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, int(bool(error)) if kwargs.get('capture_output') else 0, stderr=error)
    monkeypatch.setattr(native_materials.subprocess, 'run', run)
    if error == 'browser launch denied':
        with pytest.raises(RuntimeError, match=error):
            native_materials.browser()
    else:
        native_materials.browser()
    assert commands[0][-3:] == ['install', 'chromium', '--only-shell'] and commands[1][1] == '-e'
    if error.startswith('error while loading shared libraries'):
        assert commands[2][-2:] == ['install-deps', 'chromium-headless-shell'] and commands[3] == commands[1]
    else:
        assert len(commands) == 2


@pytest.mark.parametrize('code', [200, 206, 416])
def test_download_resumes_or_restarts_before_publishing(tmp_path, monkeypatch, code):
    content = b'official bytes'
    partial = tmp_path / '.model.partial'
    partial.write_bytes(content[:5])
    target = tmp_path / 'model'
    requests = []
    def open_response(request, timeout):
        requests.append(request.get_header('Range'))
        if code == 416 and len(requests) == 1:
            raise HTTPError(request.full_url, 416, 'Invalid range', {}, None)
        response = io.BytesIO(content[5:] if code == 206 else content)
        response.status = 206 if code == 206 else 200
        response.headers = {'Content-Range': 'bytes 5-13/14'} if code == 206 else {}
        return response
    monkeypatch.setattr(bootstrap_tools, 'urlopen', open_response)
    checksum = hashlib.sha256(content).hexdigest()
    assert bootstrap_tools.download('https://example.invalid/model', target, checksum).read_bytes() == content
    assert not partial.exists()
    assert bootstrap_tools.download('https://example.invalid/model', target, checksum, offline=True) == target
    assert requests == (['bytes=5-', None] if code == 416 else ['bytes=5-'])
    target.write_bytes(b'different')
    with pytest.raises(ValueError, match='Existing file differs'):
        bootstrap_tools.download('https://example.invalid/model', target, checksum)
    assert target.read_bytes() == b'different'


@pytest.mark.parametrize('declared_size', [None, 14])
def test_interrupted_archive_finishes_in_ranges(tmp_path, monkeypatch, declared_size):
    content = b'official bytes'
    target = tmp_path / 'archive'
    responses = [(200, {} if declared_size else {'Content-Length': '14'}, content[:5]),
                 (206, {'Content-Range': 'bytes 5-8/14'}, content[5:9]),
                 (206, {'Content-Range': 'bytes 9-13/14'}, content[9:])]
    ranges = []
    def fetch(request, timeout):
        assert not target.exists()
        ranges.append(request.get_header('Range'))
        status, headers, data = responses.pop(0)
        response = io.BytesIO(data)
        response.status, response.headers = status, headers
        return response
    monkeypatch.setattr(bootstrap_tools, 'urlopen', fetch)
    assert bootstrap_tools.download('https://example.invalid/archive', target,
        hashlib.sha256(content).hexdigest(), size=declared_size).read_bytes() == content
    assert ranges == [None, 'bytes=5-', 'bytes=9-']


def test_range_without_progress_keeps_partial_and_stops(tmp_path, monkeypatch):
    partial = tmp_path / '.archive.partial'
    partial.write_bytes(b'part')
    def fetch(request, timeout):
        assert request.get_header('Range') == 'bytes=4-'
        response = io.BytesIO()
        response.status, response.headers = 206, {'Content-Range': 'bytes 4-9/10'}
        return response
    monkeypatch.setattr(bootstrap_tools, 'urlopen', fetch)
    with pytest.raises(OSError, match='stopped at 4 of 10'):
        bootstrap_tools.download('https://example.invalid/archive', tmp_path / 'archive', '0' * 64, size=10)
    assert partial.read_bytes() == b'part' and not (tmp_path / 'archive').exists()


def test_mimicgen_uses_each_tasks_registered_archive_converter():
    from scripts.setup.prepare_mimicgen_task_inputs import TASKS
    from scripts.setup.robocasa_materials import converter
    from scripts.setup.trajectory_materials import robocasa_tasks
    rows = list(robocasa_tasks())
    assert {r['task_id'] for r in rows} | {'OpenDrawer', 'CloseDrawer', 'PickPlaceCounterToSink'} == set(TASKS)
    for task in rows:
        module = converter(task)
        assert callable(module.prepare_input) and callable(module.build_index)
        if task['task_id'] == 'TurnOnBlender':
            assert module.SOURCE_IDS['TurnOnBlender'] == task['source']['id']
