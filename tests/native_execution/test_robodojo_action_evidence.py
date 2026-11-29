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
