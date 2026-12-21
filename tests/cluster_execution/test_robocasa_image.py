"""The simulation image cannot cover policy, replay, changed sources or unreviewed pip errors."""

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.kubernetes.images import native_robocasa as image
from scripts.dev import build_capability_image as build


def test_simulator_target_is_offline_and_separate_from_policy_and_replay():
    folder = build.ROOT / "config/kubernetes/images"
    catalog = json.loads((folder / "catalog.json").read_bytes())
    assert catalog["bench-robocasa"] == {
        "dockerfile": "config/kubernetes/images/Dockerfile.native", "target": "robocasa-bench",
        "materials": "config/runtime-specs/robocasa/evaluation-image-build.json",
    }
    for role in ["replay-robocasa", "policy-openpi-robocasa"]:
        assert catalog[role]["target"] != "robocasa-bench"
        assert catalog[role].get("materials") != catalog["bench-robocasa"]["materials"]
    native = (folder / "Dockerfile.native").read_text()
    target = native.split("FROM native-runtime AS robocasa-bench\n", 1)[1].split("\nFROM ", 1)[0]
    assert target.count("RUN ") == target.count("RUN --network=none ") == 2
    assert "--no-index --no-deps --no-build-isolation" in target
    assert target.index("USER 1000:1000") < target.index("config/kubernetes/images/native_robocasa.py")
    assert target.count("--editable ") == 2 and "COPY " not in target
    for directory, _ in image.EDITABLES.values():
        assert "--editable /app/.runtimes/sources/" + directory in target
    assert 'ENTRYPOINT ["python","-m","local_platform.cluster_pod"]' in target


def test_lock_names_versions_and_editable_sources_match_the_simulator(tmp_path):
    from scripts.dev.evaluation_sources import PROJECTS

    versions = image.required_versions(build.ROOT)
    assert len(versions) == 71 and versions["torch"] == "2.7.1+cpu"
    assert {"lerobot", "tianshou", "pip"}.isdisjoint(versions)
    for name, (folder, version) in image.EDITABLES.items():
        assert versions[name] == version and PROJECTS[folder] == (name, version)
    family = tmp_path / "config/runtime-specs/robocasa"
    inputs = family / "image-inputs"
    inputs.mkdir(parents=True)
    lock = inputs / "wheel.txt"
    lock.write_text("robosuite==1.5.2 --hash=sha256:" + "f" * 64 + "\n")
    proposal = inputs / "evaluation.json"
    runtime = {"lock": "image-inputs/wheel.txt", "lock_sha256": sha256(lock.read_bytes()).hexdigest()}
    proposal.write_text(json.dumps({"runtime": runtime}))
    with pytest.raises(ValueError, match="Duplicate"):
        image.required_versions(tmp_path)
    lock.write_text("")
    with pytest.raises(ValueError, match="lock changed"):
        image.required_versions(tmp_path)


@pytest.mark.parametrize("fault", ["", "empty", "other", "wrong-version", "resolved", "extra", "failure", "status"])
def test_pip_check_must_match_installed_profile_and_two_exact_unresolved_dependencies(fault):
    absent = [dict(package="robocasa", requirement=x, installed=None)
              for x in ("lerobot==0.3.3", "tianshou==0.4.10")]
    profile = dict(passed=True, failures=[], upstream_compatibility_exceptions=absent)
    lines = ["robocasa 1.0.1 requires tianshou, which is not installed.",
             "robocasa 1.0.1 requires lerobot, which is not installed."]
    if not fault:
        image.check_diagnostics(1, "\n".join(lines) + "\n", profile)
        return
    if fault == "empty":
        lines.clear()
    elif fault == "other":
        lines[0] = lines[0].replace("tianshou", "mujoco")
    elif fault == "wrong-version":
        absent[0]["requirement"] = "lerobot==0.4.4"
    elif fault == "resolved":
        absent[1]["installed"] = "0.4.10"
    elif fault == "extra":
        lines.append("Unexpected dependency")
    elif fault == "failure":
        profile["failures"].append({"package": "unresolved"})
    with pytest.raises(ValueError):
        image.check_diagnostics(0 if fault == "status" else 1, "\n".join(lines), profile)


@pytest.mark.parametrize("field", ["", "source", "suite", "controller", "drift"])
def test_controller_and_both_source_identities_survive_installation(field):
    pins = dict(files_sha256={"robocasa": "casa", "robosuite": "suite"}, controller_sha256="controller")
    identity = dict(source={"files_sha256": "bad" if field == "source" else "casa"},
                    robosuite_source={"files_sha256": "bad" if field == "suite" else "suite"},
                    controller_config_sha256="bad" if field == "controller" else "controller",
                    requirements_drift=["unexpected"] if field == "drift" else [])
    if field:
        with pytest.raises(ValueError, match="staged sources"):
            image.check_identity(pins, identity)
    else:
        image.check_identity(pins, identity)


def test_check_requires_the_unprivileged_platform_before_probing_an_interpreter(monkeypatch):
    monkeypatch.setattr(image.sys, "prefix", str(Path("/unrelated")))
    with pytest.raises(ValueError, match="platform interpreter"):
        image.platform({})


@pytest.mark.parametrize("fault", ["", "gym", "wrong-id", "late-horizon", "duplicate", "short", "function"])
def test_worker_compares_all_registered_tasks_to_the_frozen_protocol_without_constructing_envs(fault):
    from local_platform.evaluation_protocols import get_protocol
    from local_platform.runners.robocasa import catalog

    horizons = {row["native_id"]: row["max_episode_steps"] for row in catalog("robocasa")["tasks"]}
    rows = [dict(r) for r in get_protocol("robocasa-pretrain-default.v4")["configurations"]]
    gym = SimpleNamespace(spec=lambda key: SimpleNamespace(id=key if fault != "wrong-id" else "other"))
    evaluator = SimpleNamespace(gym=gym if fault != "gym" else object(), get_task_horizon=horizons.__getitem__,
                                eval_env=None if fault == "function" else lambda: pytest.fail("must not run"))
    if fault == "late-horizon":
        rows[-1]["max_steps"] += 1
    elif fault == "duplicate":
        rows[-1] = rows[0]
    elif fault == "short":
        rows.pop()
    if fault:
        with pytest.raises(ValueError):
            image.check_registry(gym, evaluator, {"configurations": rows})
    else:
        image.check_registry(gym, evaluator, {"configurations": rows})


@pytest.mark.parametrize("fault", ["", "no-extra", "wrong-version", "no-provider", "extra-dep", "no-backend"])
def test_real_controller_extra_must_resolve_in_installed_environment(fault):
    from email.message import Message

    suite = SimpleNamespace(requires=["qpsolvers>=4" if fault == "no-extra" else "qpsolvers[quadprog]>=4.3.1"])
    metadata = Message()
    if fault != "no-provider":
        metadata["Provides-Extra"] = "quadprog"
    deps = ["numpy>=1.15", 'quadprog>=0.1.11; extra == "quadprog"']
    if fault == "extra-dep":
        deps.append('other; extra == "quadprog"')
    if fault == "no-backend":
        deps.pop()
    solver = SimpleNamespace(version="4.7.1", metadata=metadata, requires=deps)
    if fault:
        with pytest.raises(ValueError, match="quadprog"):
            image.check_solver(suite, solver, "0.1" if fault == "wrong-version" else "0.1.14")
    else:
        image.check_solver(suite, solver, "0.1.14")
