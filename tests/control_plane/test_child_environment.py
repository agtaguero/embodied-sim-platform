"""Child processes receive an allowlist of variables, never control-plane credentials."""
import ast
from pathlib import Path

from local_platform.native.environment import allowed_environment, inherited

ROOT = Path(__file__).resolve().parents[2]
# The operator-run external host passes its own adapter environment minus its
# key; a Pod worker snapshots the environment Kubernetes injected to restore it.
EXEMPT = {"local_platform/external_policy/host.py", "local_platform/cluster_execution/worker.py"}
CALLS = {"subprocess.run", "subprocess.Popen", "subprocess.check_output", "subprocess.check_call"}


def test_allowlist_keeps_runtime_variables_and_drops_credentials():
    base = {"PATH": "/bin", "HOME": "/home/u", "LC_ALL": "C", "CUDA_VISIBLE_DEVICES": "GPU-a",
            "SIM_PLATFORM_DATA": "/data", "HTTPS_PROXY": "http://proxy", "MUJOCO_GL": "egl",
            "SIM_PLATFORM_AUTH_TOKEN": "t", "SIM_PLATFORM_WORKER_TOKEN": "t", "HF_TOKEN": "t",
            "AWS_SECRET_ACCESS_KEY": "s", "OPENAI_API_KEY": "k", "DB_PASSWORD": "p", "GITHUB_TOKEN": "t",
            "UNRELATED": "x", "PYTHONHOME": "/elsewhere", "LD_PRELOAD": "/evil.so"}
    result = allowed_environment(base, TOKENIZERS_PARALLELISM="false", PYTHONPATH="/root")
    assert result == {"PATH": "/bin", "HOME": "/home/u", "LC_ALL": "C", "CUDA_VISIBLE_DEVICES": "GPU-a",
                      "SIM_PLATFORM_DATA": "/data", "HTTPS_PROXY": "http://proxy", "MUJOCO_GL": "egl",
                      "TOKENIZERS_PARALLELISM": "false", "PYTHONPATH": "/root"}
    assert not inherited("sim_platform_session_cookie") and not inherited("CUDA_AUTH_KEY")


def test_default_base_is_the_current_process(monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_EXAMPLE", "kept")
    monkeypatch.setenv("SIM_PLATFORM_EXAMPLE_TOKEN", "dropped")
    result = allowed_environment()
    assert result["SIM_PLATFORM_EXAMPLE"] == "kept" and "SIM_PLATFORM_EXAMPLE_TOKEN" not in result


def test_no_child_process_inherits_or_copies_the_whole_environment():
    offenders = []
    for path in sorted((ROOT / "local_platform").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if name in EXEMPT:
            continue
        for node in ast.walk(ast.parse(path.read_bytes())):
            text = ast.unparse(node) if isinstance(node, (ast.Call, ast.Dict)) else ""
            if isinstance(node, ast.Call) and ast.unparse(node.func) in CALLS:
                if not any(keyword.arg == "env" for keyword in node.keywords):
                    offenders.append((name, node.lineno, "inherits"))
            elif isinstance(node, ast.Call) and text.startswith(("dict(os.environ", "os.environ.copy(")):
                offenders.append((name, node.lineno, text[:40]))
            elif isinstance(node, ast.Dict) and any(key is None and ast.unparse(value) == "os.environ"
                                                    for key, value in zip(node.keys, node.values)):
                offenders.append((name, node.lineno, "{**os.environ}"))
    assert offenders == []
