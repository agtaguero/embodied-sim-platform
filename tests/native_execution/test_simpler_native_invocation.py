import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from local_platform.simpler_execution import native, worker


def test_official_streams_keep_native_range_and_policy_rng_separate():
    streams = native.official_invocations()
    assert len(streams) == 24
    for argv in streams:
        assert argv[argv.index("--obj-episode-range") + 1:][:2] == ["0", "24"]
        assert argv[argv.index("--octo-init-rng") + 1] in {"0", "2", "4"}
        assert "--seed" not in argv
    assert all(row[row.index("--env-name") + 1] == native.SINK_TASK for row in streams[-6:])
    full = native.invocation(native.SINK_TASK, "octo-base", 4)
    short = native.invocation(native.SINK_TASK, "octo-base", 4, episodes=1)
    difference = [i for i, (left, right) in enumerate(zip(full, short)) if left != right]
    assert difference == [full.index("--obj-episode-range") + 2]
    assert short[short.index("--max-episode-steps") + 1] == "120"
    with pytest.raises(ValueError, match="1..24"):
        native.invocation(native.SINK_TASK, "octo-base", 4, episodes=25)


@pytest.fixture
def native_modules(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    monkeypatch.chdir(tmp_path)  # Restore the process cwd after the native worker changes it.
    source = Path(worker.__file__).resolve().parents[2] / ".runtimes/sources/simpler-source"
    monkeypatch.setattr(worker, "verify_source", lambda *args: None)
    args = SimpleNamespace(ckpt_path="None", policy_model="octo-small")
    observed = []
    monkeypatch.setattr(worker, "os", SimpleNamespace(environ={"PATH": "/test-system"}, pathsep=":", chdir=lambda path: None))
    monkeypatch.setattr(worker, "native_tools", lambda *args: {"ffmpeg": {"command": str(tmp_path / "bin/ffmpeg")}})

    def parse():
        observed.append(tuple(sys.argv))
        return args

    parser = SimpleNamespace(__file__=str(source / "simpler_env/evaluation/argparse.py"), get_args=parse)
    evaluator = SimpleNamespace(__file__=str(source / "simpler_env/evaluation/maniskill2_evaluator.py"),
                                run_maniskill2_eval_single_episode=lambda *, obj_episode_id: obj_episode_id == 0)
    monkeypatch.setattr(worker.importlib, "import_module", lambda name: parser if name.endswith("argparse") else evaluator)
    connection = SimpleNamespace(close=lambda: observed.append("closed"))
    monkeypatch.setattr(worker, "Client", lambda *args: connection)
    # run() changes sys.path only inside the dedicated worker; restore it for this test process.
    monkeypatch.setattr(sys, "path", list(sys.path))
    return args, evaluator, observed, connection


def test_worker_uses_native_parser_evaluator_and_results(tmp_path, native_modules):
    args, evaluator, observed, connection = native_modules

    def evaluate(policy, parsed):
        assert policy.client is connection and parsed is args
        assert parsed.ckpt_path == "octo-small"
        return [evaluator.run_maniskill2_eval_single_episode(obj_episode_id=i) for i in range(2)]

    evaluator.maniskill2_evaluator = evaluate
    config = {"task": native.TABLE_TASKS[0], "checkpoint_id": "octo-small", "init_rng": 2, "episodes": 2}
    result = worker.run(config, "socket", "fixed", tmp_path)
    assert result["successes"] == [True, False] and result["native_average_success"] == .5
    assert result["execution_errors"] == 0
    receipts = [json.loads(line) for line in (tmp_path / "live-episodes.jsonl").read_text().splitlines()]
    assert [(row["episode_index"], row["success"]) for row in receipts] == [(0, True), (1, False)]
    assert json.loads((tmp_path / "native-result.json").read_text()) == result
    assert observed[-1] == "closed"
    assert list(observed[0]) == result["native_argv"]


@pytest.mark.parametrize("outcome", [RuntimeError("native reset failed"), [True]])
def test_worker_does_not_convert_exception_or_missing_cases_to_success(tmp_path, native_modules, outcome):
    _, evaluator, observed, _ = native_modules

    def evaluate(*args):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    evaluator.maniskill2_evaluator = evaluate
    config = {"task": native.TABLE_TASKS[0], "checkpoint_id": "octo-small", "init_rng": 0, "episodes": 2}
    with pytest.raises((RuntimeError, ValueError)):
        worker.run(config, "socket", "fixed", tmp_path)
    assert observed[-1] == "closed"
    assert not (tmp_path / "native-result.json").exists()
