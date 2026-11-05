"""The regression ledger must not convert partial/duplicated cases into scores."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


spec = importlib.util.spec_from_file_location("pi05_official_regression", Path(__file__).parents[1] / "scripts/validation/run_pi05_libero_official.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def cases(suite="libero_10"):
    return [{"suite": suite, "task_index": task, "episode_index": episode,
             "init_state_index": episode, "warmup_steps": 10,
             "max_steps": runner.SUITES[suite][0], "success": episode < 40, "errors": []}
            for task in range(10) for episode in range(50)]


def test_complete_suite_retains_fixed_500_denominator_and_percentage_points():
    result = runner.summarize(cases(), "libero_10", complete=True)
    assert result["completed"] == result["expected"] == 500
    assert result["successes"] == 400
    assert result["success_rate_percent"] == 80
    assert result["difference_percentage_points"] == pytest.approx(-12.4)
    assert result["comparable"]
    assert all(task["completed"] == 50 and task["successes"] == 40 for task in result["tasks"])


def test_partial_progress_is_not_a_comparable_final_score():
    result = runner.summarize(cases()[:40], "libero_10")
    assert result["success_rate_percent"] == 100
    assert result["expected"] == 500
    assert result["difference_percentage_points"] is None
    assert not result["complete"] and not result["comparable"]
    with pytest.raises(ValueError, match="all 500"):
        runner.summarize(cases()[:-1], "libero_10", complete=True)


@pytest.mark.parametrize("mutation", ["duplicate", "outside", "wrong_suite", "wrong_state", "warmup", "horizon", "nonboolean"])
def test_invalid_case_accounting_is_rejected(mutation):
    rows = cases()
    if mutation == "duplicate":
        rows[-1] = rows[0].copy()
    elif mutation == "outside":
        rows[0]["episode_index"] = 50
    else:
        key, value = {"wrong_suite": ("suite", "libero_goal"), "wrong_state": ("init_state_index", 1),
                      "warmup": ("warmup_steps", 5), "horizon": ("max_steps", 600),
                      "nonboolean": ("success", 1)}[mutation]
        rows[0][key] = value
    with pytest.raises(ValueError):
        runner.summarize(rows, "libero_10", complete=True)


def test_execution_errors_are_not_dropped_or_advertised_as_comparable():
    rows = cases()
    rows[-1]["errors"] = ["Caught exception: transport disconnected"]
    result = runner.summarize(rows, "libero_10", complete=True)
    assert result["completed"] == 500 and result["successes"] == 400
    assert result["execution_errors"] == 1
    assert not result["comparable"]


def test_four_suites_are_independently_scored():
    for suite in runner.SUITES:
        result = runner.summarize(cases(suite), suite, complete=True)
        assert result["expected"] == result["completed"] == 500
        assert result["official_reference_percent"] == runner.SUITES[suite][1]


@pytest.mark.parametrize("race_at", ["term", "kill"])
def test_child_exit_during_signal_does_not_interrupt_cleanup(monkeypatch, race_at):
    class Child:
        pid = 999999
        waits = 0

        def poll(self):
            return None

        def wait(self, timeout):
            self.waits += 1
            if race_at == "kill" and self.waits == 1:
                raise runner.subprocess.TimeoutExpired("owned child", timeout)
            return 0

    def exited(_pid, signum):
        if race_at == "term" or signum == runner.signal.SIGKILL:
            raise ProcessLookupError()

    monkeypatch.setattr(runner.os, "killpg", exited)
    child = Child()
    runner.terminate(child)
    assert child.waits == (1 if race_at == "term" else 2)


def test_detached_campaign_owns_new_session_and_keeps_all_evaluation_arguments(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(runner.sys, "argv", ["runner.py", "--detach", "--output", str(tmp_path / "campaign"),
                                           "--platform-root", "/fixed/root", "--weights-report", "/fixed/weights.json"])
    monkeypatch.setattr(runner.subprocess, "Popen", lambda command, **kwargs: calls.append((command, kwargs)) or SimpleNamespace(pid=123))
    runner.launch_detached(SimpleNamespace(output=tmp_path / "campaign"))
    command, options = calls[0]
    assert command[3:] == ["--output", str(tmp_path / "campaign"), "--platform-root", "/fixed/root", "--weights-report", "/fixed/weights.json"]
    assert options["start_new_session"] is True and options["stdin"] == runner.subprocess.DEVNULL
    assert Path(options["stdout"].name) == tmp_path / "campaign/launcher.log"


def test_detached_campaign_refuses_existing_results(tmp_path, monkeypatch):
    (tmp_path / "campaign.json").write_text('{"status":"complete"}')
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("Must not launch over completed evidence"))
    with pytest.raises(ValueError, match="new campaign"):
        runner.launch_detached(SimpleNamespace(output=tmp_path))
