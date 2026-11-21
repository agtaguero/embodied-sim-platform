"""Setup must not silently reuse home tools, Python installations or caches."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
INSTALLERS = {
    "setup_runtimes.sh": ["cpu"],
    "setup_libero.sh": [], "setup_simpler.sh": [], "setup_octo.sh": [], "setup_robocasa.sh": [],
    "setup_robotwin.sh": [], "setup_maniskill.sh": [], "setup_pi05.sh": [],
    "setup_oft.sh": [], "setup_oft_converter.sh": [], "setup_groot17.sh": [], "setup_isaaclab.sh": [],
    "setup_capture_mujoco.sh": [], "setup_benchmark_rpc.sh": [],
}


@pytest.mark.parametrize("cache_miss", [False, True])
def test_simpler_evaluation_only_uses_cache_before_network(tmp_path, cache_miss):
    root = workspace(tmp_path, "setup_simpler.sh")
    shutil.copyfile(ROOT / "scripts/setup/runtime_installation.py", root / "scripts/setup/runtime_installation.py")
    executable(root / ".venv/bin/python", '#!/bin/sh\nexec /usr/bin/python3 "$@"\n')
    executable(root / ".runtimes/envs/simpler/bin/python", "#!/bin/sh\nexit 91\n")
    # Exercise the actual tool binder without installing or borrowing a real encoder.
    import hashlib
    (root / "local_platform").mkdir()
    for name in ("native/runtime_tools.py", "runtime_paths.py"):
        (root / "local_platform" / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "local_platform" / name, root / "local_platform" / name)
    binary = executable(root / ".runtimes/envs/simpler/lib/encoder", "#!/bin/sh\nexit 0\n")
    spec = root / "config/runtime-specs/simpler/source.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({"native_tools": {"ffmpeg": {"path": "lib/encoder", "version": "fixture",
        "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}}}))
    recorder = '''#!/usr/bin/python3
import json, os, sys
with open(os.environ['CALL_LOG'], 'a') as stream:
    stream.write(json.dumps({'argv': sys.argv[1:], 'link_mode': os.environ['UV_LINK_MODE']}) + '\\n')
if '--dry-run' in sys.argv and os.environ['CACHE_MISS'] == '1':
    print('Would download 1 package', file=sys.stderr)
'''
    executable(root / ".runtimes/tools/bin/uv", recorder)
    env = environment(tmp_path)
    log = tmp_path / "calls.jsonl"
    env.update(CALL_LOG=str(log), CACHE_MISS=str(int(cache_miss)))
    subprocess.run(["bash", str(root / "scripts/setup/setup_simpler.sh"), "--evaluation-only"],
                   env=env, cwd=tmp_path, check=True, capture_output=True, timeout=10)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 2 and calls[0]["argv"][-2:] == ["--offline", "--dry-run"]
    assert ("--offline" in calls[1]["argv"]) is not cache_miss
    assert all(row["link_mode"] == "copy" for row in calls)
    assert all(str(root / ".runtimes/envs/simpler/bin/python") in row["argv"] for row in calls)
    assert all(any(arg.endswith("simpler/evaluation-requirements.lock") for arg in row["argv"]) for row in calls)
    assert (root / ".runtimes/envs/simpler/bin/ffmpeg").resolve() == binary


def workspace(tmp_path, script):
    root = tmp_path / "project with spaces"
    (root / "scripts/setup").mkdir(parents=True)
    (root / "scripts/lib").mkdir()
    (root / ".sim-platform-root").touch()
    for name in ("project_root.sh", "runtime_paths.sh"):
        shutil.copyfile(ROOT / "scripts/lib" / name, root / "scripts/lib" / name)
    shutil.copyfile(ROOT / "scripts/setup" / script, root / "scripts/setup" / script)
    if script == "setup_local.sh":
        shutil.copyfile(ROOT / "scripts/setup/bootstrap_tools.py", root / "scripts/setup/bootstrap_tools.py")
    if script == "setup_oft_converter.sh":
        shutil.copyfile(ROOT / "scripts/setup/runtime_installation.py", root / "scripts/setup/runtime_installation.py")
    return root


def executable(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    path.chmod(0o755)
    return path


def environment(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "PATH": "/usr/bin:/bin",
            "PYTHONPATH": str(home / "unrelated-project")}


@pytest.mark.parametrize("script,arguments", INSTALLERS.items())
def test_missing_project_uv_rejects_home_and_path_fallback(tmp_path, script, arguments):
    root = workspace(tmp_path, script)
    env = environment(tmp_path)
    unexpected = tmp_path / "unexpected-tool-use"
    poison = '#!/bin/sh\ntouch "$UNEXPECTED_TOOL_USE"\nexit 99\n'
    executable(Path(env["HOME"]) / ".local/bin/uv", poison)
    executable(tmp_path / "path-bin/uv", poison)
    env.update(PATH=str(tmp_path / "path-bin") + ":" + env["PATH"],
               UNEXPECTED_TOOL_USE=str(unexpected))
    result = subprocess.run(["bash", str(root / "scripts/setup" / script), *arguments],
                            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode != 0
    assert "Project uv is missing" in result.stderr
    assert ".runtimes/tools/bin/uv" in result.stderr
    assert not unexpected.exists()
    assert not (root / ".cache").exists()
    assert not (root / ".runtimes").exists()


def test_local_setup_uses_project_tools_and_cache_environment(tmp_path):
    root = workspace(tmp_path, "setup_local.sh")
    (root / "apps/web").mkdir(parents=True)
    env = environment(tmp_path)
    log = tmp_path / "calls.jsonl"
    recorder = '''#!/usr/bin/python3
import json,os,sys
keys = ['UV_CACHE_DIR','UV_PYTHON_INSTALL_DIR','UV_PYTHON_DOWNLOADS','UV_MANAGED_PYTHON','UV_LINK_MODE',
        'PIP_CACHE_DIR','npm_config_cache','HF_HUB_CACHE','HUGGINGFACE_HUB_CACHE','HF_XET_CACHE',
        'XDG_CACHE_HOME','MPLCONFIGDIR','TORCH_HOME','NUMBA_CACHE_DIR','CUDA_CACHE_PATH',
        'PYTHONPATH','PYTHONNOUSERSITE','OMNICLIENT_HUB_EXE','OMNICLIENT_HUB_MODE',
        'OMNICLIENT_HUB_CACHE_DIR','HUB__CACHE__PATH','HUB__LOGGING__PATH','HF_TOKEN_PATH']
with open(os.environ['CALL_LOG'],'a') as stream:
    stream.write(json.dumps({'argv':sys.argv,'env':{key:os.environ.get(key) for key in keys}})+'\\n')
'''
    executable(root / ".runtimes/tools/bin/uv", recorder)
    executable(root / ".runtimes/tools/node/bin/node", "#!/bin/sh\nexit 0\n")
    executable(root / ".runtimes/tools/node/bin/npm", recorder)
    token_path = str(tmp_path / "explicit-auth-file")
    env.update(CALL_LOG=str(log), HF_TOKEN_PATH=token_path)
    subprocess.run(["bash", str(root / "scripts/setup/setup_local.sh")], cwd=tmp_path,
                   env=env, text=True, capture_output=True, check=True, timeout=10)
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert [row["argv"][1] for row in rows] == ["--version", "venv", "pip", "ci", "run"]
    assert all(Path(row["argv"][0]).is_relative_to(root / ".runtimes/tools") for row in rows)
    for row in rows:
        values = row["env"]
        assert values["PYTHONPATH"] == str(root)
        assert values["PYTHONNOUSERSITE"] == "1"
        assert values["UV_PYTHON_DOWNLOADS"] == "automatic"
        assert values["UV_MANAGED_PYTHON"] == "true"
        assert values["UV_LINK_MODE"] == "copy"
        assert values["HF_HUB_CACHE"] is None
        assert values["UV_PYTHON_INSTALL_DIR"] == str(root / ".runtimes/python")
        assert values["OMNICLIENT_HUB_MODE"] == "exclusive"
        assert values["OMNICLIENT_HUB_EXE"] == str(root / ".runtimes/tools/ov-hub/target/release/hub")
        assert values["HUB__CACHE__PATH"] == values["OMNICLIENT_HUB_CACHE_DIR"]
        assert values["HUB__LOGGING__PATH"] == str(root / ".local-data/logs/ov/hub")
        assert values["HF_TOKEN_PATH"] == token_path
        assert values["NUMBA_CACHE_DIR"] is None  # Native runners select their existing cache.
        for key in ("UV_CACHE_DIR", "PIP_CACHE_DIR", "npm_config_cache",
                    "HUGGINGFACE_HUB_CACHE", "HF_XET_CACHE", "XDG_CACHE_HOME", "MPLCONFIGDIR",
                    "TORCH_HOME", "CUDA_CACHE_PATH", "HUB__CACHE__PATH"):
            assert Path(values[key]).is_relative_to(root / ".cache"), (key, values[key])
    assert not Path(token_path).exists()  # No credential is created or read by setup.
    assert not list(Path(env["HOME"]).iterdir())


def test_runtime_paths_preserve_explicit_cache_overrides(tmp_path):
    env = environment(tmp_path)
    env.update(UV_CACHE_DIR=str(tmp_path / "explicit-cache"),
               UV_PYTHON_INSTALL_DIR=str(tmp_path / "explicit-python"),
               HF_HUB_CACHE=str(tmp_path / "explicit-hub"), UV_PYTHON_DOWNLOADS="manual")
    result = subprocess.run(["bash", "-c", 'source "$1"; sim_platform_runtime_paths "$2"; env',
                             "paths-test", str(ROOT / "scripts/lib/runtime_paths.sh"), str(tmp_path / "project")],
                            env=env, text=True, capture_output=True, check=True, timeout=10)
    values = dict(line.split("=", 1) for line in result.stdout.splitlines())
    for key in ("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "HF_HUB_CACHE", "UV_PYTHON_DOWNLOADS"):
        assert values[key] == env[key]
    assert values["HUGGINGFACE_HUB_CACHE"] == env["HF_HUB_CACHE"]
    assert values["PATH"].endswith('/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin')
    assert str(Path(env["HOME"])) not in values["PATH"]


@pytest.mark.parametrize("mode,allowed", [(None, True), ("copy", True), ("clone", True),
                                         ("hardlink", False), ("symlink", False)])
def test_installation_link_mode_never_shares_environment_inodes(tmp_path, monkeypatch, mode, allowed):
    module = runpy.run_path(str(ROOT / "scripts/setup/setup_generation_maniskill.py"))
    env = environment(tmp_path)
    if mode is not None:
        env["UV_LINK_MODE"] = mode
    monkeypatch.setattr(os, "environ", env)
    if allowed:
        settings = module["installation_environment"](tmp_path / "project")
        assert settings["UV_LINK_MODE"] == (mode or "copy")
    else:
        with pytest.raises(RuntimeError, match="UV_LINK_MODE must be copy or clone"):
            module["installation_environment"](tmp_path / "project")
    assert not (tmp_path / "project").exists()


@pytest.mark.parametrize("explicit", [False, True])
def test_runtime_home_and_loader_do_not_inherit_other_environments(tmp_path, explicit):
    env = environment(tmp_path)
    root = tmp_path / "project"
    external = tmp_path / "other-environment/lib"
    external.mkdir(parents=True)
    env.update(PYTHONHOME=str(external), CONDA_PREFIX=str(external), VIRTUAL_ENV=str(external),
               LD_LIBRARY_PATH=str(external) + ":/usr/lib::relative",
               XDG_CONFIG_HOME=str(external), XDG_DATA_HOME=str(external))
    if explicit:
        env.update(SIM_PLATFORM_RUNTIME_HOME=str(tmp_path / "explicit-home"),
                   SIM_PLATFORM_LD_LIBRARY_PATH=str(external))
    result = subprocess.run(["bash", "-c",
                            'source "$1"; export LD_PRELOAD=/unrelated/library.so; sim_platform_runtime_environment "$2"; env',
                            "runtime-environment-test", str(ROOT / "scripts/lib/runtime_paths.sh"), str(root)],
                           env=env, text=True, capture_output=True, check=True, timeout=10)
    values = dict(line.split("=", 1) for line in result.stdout.splitlines())
    home = tmp_path / "explicit-home" if explicit else root / ".local-data/runtime-home"
    assert values["HOME"] == str(home)
    assert values["XDG_CONFIG_HOME"] == str(home / ".config")
    assert values["XDG_DATA_HOME"] == str(home / ".local/share")
    assert values["LD_LIBRARY_PATH"] == str(external if explicit else Path("/usr/lib").resolve())
    assert not {"PYTHONHOME", "CONDA_PREFIX", "VIRTUAL_ENV", "LD_PRELOAD"} & values.keys()


def test_generation_setup_uses_local_uv_and_rejects_missing_tool(tmp_path, monkeypatch):
    module = runpy.run_path(str(ROOT / "scripts/setup/setup_generation_maniskill.py"))
    env = environment(tmp_path)
    monkeypatch.setattr(os, "environ", env)
    root = tmp_path / "project"
    settings = module["installation_environment"](root)
    with pytest.raises(RuntimeError, match="Project uv is missing"):
        module["project_uv"](root, settings)
    local_uv = executable(root / ".runtimes/tools/bin/uv", "#!/bin/sh\nexit 0\n")
    assert module["project_uv"](root, settings) == str(local_uv)
    assert settings["PYTHONPATH"] == str(root)
    assert settings["PYTHONNOUSERSITE"] == "1"
    assert settings["UV_PYTHON_INSTALL_DIR"] == str(root / ".runtimes/python")
    assert settings["UV_CACHE_DIR"] == str(root / ".cache/uv")
    override = executable(tmp_path / "explicit-uv", "#!/bin/sh\nexit 0\n")
    assert module["project_uv"](root, dict(settings, UV_BIN=str(override))) == str(override)


def test_generation_setup_sanitizes_direct_entry_environment(tmp_path, monkeypatch):
    module = runpy.run_path(str(ROOT / "scripts/setup/setup_generation_maniskill.py"))
    env = environment(tmp_path)
    external = tmp_path / "other-environment/lib"
    external.mkdir(parents=True)
    startup = tmp_path / "unexpected-startup.sh"
    startup.write_text("exit 94\n")
    env.update(PYTHONHOME=str(external), CONDA_PREFIX=str(external), VIRTUAL_ENV=str(external),
               LD_LIBRARY_PATH=str(external) + ":/usr/lib::relative", LD_PRELOAD="/unrelated/library.so",
               BASH_ENV=str(startup), XDG_CONFIG_HOME=str(external), XDG_DATA_HOME=str(external),
               HF_TOKEN_PATH="explicit-auth-path\nwith-newline", PATH=str(external) + ":/usr/bin:/bin")
    monkeypatch.setattr(os, "environ", env)
    root = tmp_path / "project with spaces"
    settings = module["installation_environment"](root)
    home = root / ".local-data/runtime-home"
    assert settings["HOME"] == str(home)
    assert settings["XDG_CONFIG_HOME"] == str(home / ".config")
    assert settings["XDG_DATA_HOME"] == str(home / ".local/share")
    assert settings["LD_LIBRARY_PATH"] == str(Path("/usr/lib").resolve())
    assert not {"PYTHONHOME", "CONDA_PREFIX", "VIRTUAL_ENV", "LD_PRELOAD", "BASH_ENV"} & settings.keys()
    assert settings["PATH"] == (f"{root}/.runtimes/tools/bin:{root}/.runtimes/tools/node/bin:"
                                "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    assert settings["HF_TOKEN_PATH"] == env["HF_TOKEN_PATH"]
    assert settings["HUGGINGFACE_HUB_CACHE"] == str(root / ".cache/huggingface/hub")
    assert "HF_HUB_CACHE" not in settings
    assert not root.exists()


def test_generation_setup_reports_environment_helper_failure(tmp_path, monkeypatch):
    module = runpy.run_path(str(ROOT / "scripts/setup/setup_generation_maniskill.py"))
    prepare = module["installation_environment"]
    monkeypatch.setitem(prepare.__globals__, "__file__", str(tmp_path / "scripts/setup/missing.py"))
    with pytest.raises(RuntimeError, match=r"Unable to prepare installation environment.*exit 1"):
        prepare(tmp_path)


@pytest.mark.parametrize('offline_available,offline_only', [(True, False), (False, False), (False, True)])
def test_oft_converter_uses_independent_cpu_environment_and_offline_first(tmp_path, offline_available, offline_only):
    import sys
    root = workspace(tmp_path, 'setup_oft_converter.sh')
    specification = root / 'config/runtime-specs/policy-oft'
    specification.mkdir(parents=True)
    shutil.copyfile(ROOT / 'config/runtime-specs/policy-oft/converter-requirements.txt', specification / 'converter-requirements.txt')
    python_root = tmp_path / 'retained Python' if offline_available else root / '.runtimes/python'
    base = python_root / 'cpython-3.12.14-linux-x86_64-gnu/bin/python3.12'
    executable(base, '#!/bin/sh\nexec "' + sys.executable + '" "$@"\n')
    log = tmp_path / 'converter-calls.jsonl'
    recorder = '''#!/usr/bin/python3
import json,os,sys
from pathlib import Path
args=sys.argv[1:]
with open(os.environ['CALL_LOG'],'a') as stream: stream.write(json.dumps(args)+'\\n')
if args[0]=='venv':
    python=Path(args[-1])/'bin/python'; python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\\nexit 0\\n'); python.chmod(0o755)
if '--offline' in args and os.environ['OFFLINE_AVAILABLE']=='0':
    print('No solution found: torch needs to be downloaded from a registry',file=sys.stderr)
    sys.exit(1)
'''
    executable(root / '.runtimes/tools/bin/uv', recorder)
    env = environment(tmp_path)
    if offline_available:
        env['UV_PYTHON_INSTALL_DIR'] = str(python_root)
    env.update(CALL_LOG=str(log), OFFLINE_AVAILABLE=str(int(offline_available)),
               OFT_CONVERTER_OFFLINE_ONLY=str(int(offline_only)))
    result = subprocess.run(['bash', str(root / 'scripts/setup/setup_oft_converter.sh')],
                            env=env, text=True, capture_output=True, timeout=15)
    assert (result.returncode == 0) == (offline_available or not offline_only), result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert calls[0] == ['venv', '--python', str(base), str(root / '.runtimes/envs/oft-converter')]
    assert '--offline' in calls[1] and '--no-index' not in calls[1]
    assert '--dry-run' in calls[1]
    assert all('isaaclab' not in str(call) and 'policy-oft' not in call[call.index('--python') + 1]
               for call in calls[1:])
    if not offline_available and not offline_only:
        assert 'torch==2.7.1+cpu' in calls[2] and calls[2][-1] == 'https://download.pytorch.org/whl/cpu'
        assert 'safetensors==0.8.0' in calls[3] and calls[3][-1] == 'https://pypi.org/simple'
        assert 'numpy==1.26.4' in calls[3]
        assert not any('--extra-index-url' in call for call in calls)
    elif offline_available:
        assert len(calls) == 3 and '--offline' in calls[2] and '--dry-run' not in calls[2]
    else:
        assert len(calls) == 2


@pytest.mark.parametrize('error', ['Permission denied', 'No space left on device',
                                 'No solution found: conflicting requirements'])
def test_converter_offline_errors_never_trigger_network(tmp_path, error):
    import sys
    root = workspace(tmp_path, 'setup_oft_converter.sh')
    specification = root / 'config/runtime-specs/policy-oft'
    specification.mkdir(parents=True)
    shutil.copyfile(ROOT / 'config/runtime-specs/policy-oft/converter-requirements.txt', specification / 'converter-requirements.txt')
    base = root / '.runtimes/python/cpython-3.12.14-linux-x86_64-gnu/bin/python3.12'
    executable(base, '#!/bin/sh\nexec "' + sys.executable + '" "$@"\n')
    log = tmp_path / 'calls.jsonl'
    executable(root / '.runtimes/tools/bin/uv', '''#!/usr/bin/python3
import json,os,sys
from pathlib import Path
args=sys.argv[1:]
with open(os.environ['CALL_LOG'],'a') as f:f.write(json.dumps(args)+'\\n')
if args[0]=='venv':
    p=Path(args[-1])/'bin/python';p.parent.mkdir(parents=True);p.write_text('#!/bin/sh\\nexit 0\\n');p.chmod(0o755)
else:
    print(os.environ['OFFLINE_ERROR'],file=sys.stderr);sys.exit(1)
''')
    env = environment(tmp_path)
    env.update(CALL_LOG=str(log), OFFLINE_ERROR=error)
    result = subprocess.run(['bash', str(root / 'scripts/setup/setup_oft_converter.sh')],
                            env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0 and 'no online retry' in result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 2 and '--offline' in calls[1] and '--dry-run' in calls[1]


@pytest.mark.parametrize('error', ['Permission denied', 'No space left on device',
                                 'No solution found: conflicting requirements',
                                 'No solution found: there is no version of numpy==99'])
def test_offline_install_helper_rejects_non_cache_errors(monkeypatch, error):
    from scripts.setup import runtime_installation as installer
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, '', error)
    monkeypatch.setattr(installer.subprocess, 'run', run)
    with pytest.raises(subprocess.CalledProcessError):
        installer.install_from_cache(['uv', 'pip', 'install', 'numpy==1.26.4'])
    assert len(calls) == 1 and calls[0][-2:] == ['--offline', '--dry-run']


def test_cache_miss_is_distinct_from_failed_offline_install(monkeypatch):
    from scripts.setup import runtime_installation as installer
    command = ['uv', 'pip', 'install', 'numpy==1.26.4']
    calls = []
    missing = 'No solution found: numpy needs to be downloaded from a registry'
    def run_missing(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, '', missing)
    monkeypatch.setattr(installer.subprocess, 'run', run_missing)
    assert installer.install_from_cache(command) is False
    assert len(calls) == 1
    calls.clear()
    def run_install_failure(argv, **kwargs):
        calls.append(argv)
        if '--dry-run' in argv:
            return subprocess.CompletedProcess(argv, 0, '', '')
        raise subprocess.CalledProcessError(1, argv, stderr=missing)
    monkeypatch.setattr(installer.subprocess, 'run', run_install_failure)
    with pytest.raises(subprocess.CalledProcessError):
        installer.install_from_cache(command)
    assert len(calls) == 2 and all('--offline' in argv for argv in calls)


@pytest.mark.parametrize('output', ['stdout', 'stderr'])
@pytest.mark.parametrize('count,expected_calls', [(0, 2), (1, 1), (3, 1)])
def test_cached_metadata_does_not_imply_cached_wheels(monkeypatch, output, count, expected_calls):
    from scripts.setup import runtime_installation as installer
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        plan = f'Resolved 12 packages in 4ms\n\x1b[32mWould download {count} packages\x1b[0m\nWould install 4 packages\n'
        return subprocess.CompletedProcess(argv, 0, plan if output == 'stdout' else '',
                                           plan if output == 'stderr' else '')
    monkeypatch.setattr(installer.subprocess, 'run', run)
    assert installer.install_from_cache(['uv', 'pip', 'install', 'tensorboard==2.20.0']) is (count == 0)
    assert len(calls) == expected_calls
    assert calls[0][-2:] == ['--offline', '--dry-run']
