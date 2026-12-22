import json
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.robodojo.action_evidence import CAMERAS, FIELDS, installed_extensions, observed_episode


def test_paired_kit_extension_folder_survives_self_restart_without_duplication(tmp_path):
    arguments = ["action_evidence.py", "--kit_args", "--enable isaacsim.sensors.camera", "--headless"]
    for _ in range(2):
        installed_extensions(arguments, tmp_path)
    assert arguments == ["action_evidence.py", "--kit_args",
                         f"--enable isaacsim.sensors.camera --ext-folder {tmp_path}", "--headless"]


def test_pair_starts_kit_with_private_writable_storage_and_no_crash_reporter(tmp_path, monkeypatch):
    import sys
    from local_platform.robodojo import action_evidence as entry

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("SIM_PLATFORM_ROBODOJO_ACTION_EVIDENCE", str(tmp_path / "first.json"))
    for name in ("OMNICLIENT_HUB_CACHE_DIR", "HUB__CACHE__PATH", "HUB__LOGGING__PATH"):
        monkeypatch.setenv(name, "")
    monkeypatch.delenv("OMNI_KIT_ACCEPT_EULA", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", ["action_evidence.py", "--kit_args", "--enable camera"])
    monkeypatch.setattr(entry.sysconfig, "get_path", lambda _: str(tmp_path))
    extensions = tmp_path / "isaacsim/kit/data/Kit/Isaac-Sim/5.1/exts/3"
    extensions.mkdir(parents=True)
    defaults = {"enable_crashreporter": True, "extra_args": ["--existing"], "active_gpu": 2}
    app = SimpleNamespace(DEFAULT_LAUNCHER_CONFIG=defaults)
    monkeypatch.setitem(sys.modules, "isaacsim", SimpleNamespace(SimulationApp=app))
    monkeypatch.setitem(sys.modules, "isaaclab.app", SimpleNamespace(AppLauncher=type("Launcher", (), {})))
    monkeypatch.setitem(sys.modules, "XPolicyLab.policy.Pi_05.deploy", SimpleNamespace(eval_one_episode_batch=None))
    calls = []

    def launch(module, **kwargs):
        calls.append(module)
        assert not entry.os.environ.get("OMNI_KIT_ACCEPT_EULA")
        config = app.DEFAULT_LAUNCHER_CONFIG
        assert not config["enable_crashreporter"] and config["active_gpu"] == 2
        private = tmp_path / "cache/ov/kit"
        assert config["extra_args"][:3] == ["--existing", "--portable-root", str(private)]
        assert (private / "cache").is_dir() and (private / "data").is_dir()
        assert "--/app/extensions/registryEnabled=false" in config["extra_args"]
        assert sys.argv[2] == f"--enable camera --ext-folder {extensions}"

    monkeypatch.setattr(entry.runpy, "run_module", launch)
    entry.main()
    assert calls == ["src.eval_client.main"]
    assert defaults == {"enable_crashreporter": True, "extra_args": ["--existing"], "active_gpu": 2}


def test_first_policy_response_matches_the_native_action_after_the_step(tmp_path):
    action = {field: np.arange(size, dtype=np.float32) + i for i, (field, size) in enumerate(FIELDS)}
    observed = {"state": action, "vision": {name: {"color": np.zeros((20, 24, 3), np.uint8)} for name in CAMERAS}}
    env = SimpleNamespace(take_action_cnt=[0])
    env.take_action_batch = lambda *_: env.take_action_cnt.__setitem__(0, 1)
    client = SimpleNamespace(call=lambda func_name, **kw: [[action] * 50] if func_name == "get_action_batch" else None)
    path = tmp_path / "first-action.json"

    def evaluate(TASK_ENV, model_client):
        model_client.call("update_obs_batch", obs=[observed])
        actions = model_client.call("get_action_batch", obs=[0])
        assert not path.exists()
        TASK_ENV.take_action_batch([actions[0][0]], [0])

    observed_episode(evaluate, env, client, path)
    receipt = json.loads(path.read_bytes())
    assert receipt["chunk_shape"] == [50, 14] and receipt["applied_step"] == 1
    assert receipt["applied"] == receipt["predicted_first"] == receipt["state"]
    assert set(receipt["cameras"]) == set(CAMERAS)

    path.unlink()
    client.call = lambda func_name, **kw: [[action] * 49] if func_name == "get_action_batch" else None
    with pytest.raises(ValueError, match="action horizon"):
        observed_episode(evaluate, env, client, path)
    assert not path.exists()
