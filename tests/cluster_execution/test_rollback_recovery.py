"""Offline interruption tests for the two durable transitions of a Helm rollback."""
from copy import deepcopy
from hashlib import sha256
import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts.dev import image_promotion as flow, release_inventory as inventory, release_site


@pytest.fixture
def rollback(tmp_path, monkeypatch):
    catalog = {role: {} for role in ("control", "web", "sim", "policy")}
    site = {"stateDirectory": str(tmp_path), "namespace": "lab", "release": "pilot", "timeout": "1m",
            "helm": ["helm"], "kubectl": ["kubectl"], "candidate": {"url": "candidate", "pull": "candidate"},
            "formal": {"url": "formal", "pull": "formal"}}
    case = SimpleNamespace(state=tmp_path / "releases.json", pending=tmp_path / "pending.json",
                           history={}, version=2, phase="deployed", fail_primary=False, fail_aux=False,
                           actions=[], readbacks=[], interrupt_primary=False)
    accepted = None
    for version in (1, 2):
        images = {k: f"old/{k}@sha256:" + sha256(f"{k}-{version}".encode()).hexdigest() for k in catalog}
        rev = f"r{version}"
        plan = {"revision": rev, "images": images}
        accepted = inventory.advance(accepted, plan, "r1" if accepted else "none", catalog)
        pins = {k: flow.pin("formal", k, d) for k, d in flow.records(accepted).items()}
        pair = {"id": "pair", "image": pins["sim"], "topology": {"policy_image": pins["policy"]}}
        values = {"images": {k: pins[k] for k in ("control", "web")}, "clusterConfigMap": "config",
                  "clusterConfiguration": {"profiles": [pair]}}
        case.history[version] = values
        inventory.write(tmp_path / f"bindings-{rev}.json", {})
        fingerprint = flow.bindings_digest(rev, flow.image_overlay(values))
        inventory.write(tmp_path / f"observed-{rev}.json",
                        {"revision": rev, "legacyBindings": {}, "imageBindingsDigest": fingerprint})
    inventory.write(case.state, accepted)
    tags = inventory.desired(accepted)

    def manifest(repo, ref):
        return (ref if ref.startswith("sha256:") else tags[repo][ref][1], None, b"{}")

    def read(command):
        if "status" in command:
            return {"version": case.version, "info": {"status": case.phase}}
        if "configmap" in command:
            case.readbacks.append(case.version)
            config = case.history[case.version]["clusterConfiguration"]
            return {"metadata": {"uid": "test"}, "data": {"cluster.json": json.dumps(config)}}
        assert "values" in command
        version = int(command[command.index("--revision") + 1]) if "--revision" in command else case.version
        return deepcopy(case.history[version])

    def primary(command, check):
        assert check and command[3:6] == ["rollback", "pilot", "1"]
        case.version += 1
        case.actions.append(("primary", case.version))
        case.history[case.version] = deepcopy(case.history[1])
        case.phase = "failed" if case.fail_primary else "deployed"
        if case.fail_primary:
            raise subprocess.CalledProcessError(1, command)
        if case.interrupt_primary:
            raise KeyboardInterrupt

    def auxiliary(site, directory, revision, before, after):
        case.actions.append(("auxiliary", revision))
        if case.fail_aux and revision == "r1":
            raise RuntimeError("auxiliary interrupted")

    def resume(expected="r2"):
        flow.operate(SimpleNamespace(command="rollback", expected=expected), catalog, site)

    registry = SimpleNamespace(manifest=manifest, closure=lambda repo, sha: [sha])
    monkeypatch.setattr(flow, "client", lambda _: registry)
    for module in (flow, release_site):
        monkeypatch.setattr(module, "command_json", read)
        monkeypatch.setattr(module, "verify_models", lambda *_: {"protectedModels": []})
    monkeypatch.setattr(release_site, "deployed_workload", lambda *_: ["ready"])
    monkeypatch.setattr(flow.release_workloads, "restore", auxiliary)
    monkeypatch.setattr(subprocess, "run", primary)
    case.resume = resume
    case.withdraw = lambda: flow.operate(SimpleNamespace(command="withdraw", revision="r3"), catalog, site)
    case.confirm = lambda: flow.operate(SimpleNamespace(command="confirm", revision="r2"), catalog, site)
    return case


@pytest.fixture
def interrupted_retry(rollback):
    case = rollback
    case.fail_primary = True
    with pytest.raises(subprocess.CalledProcessError):
        case.resume()
    case.fail_primary, case.fail_aux = False, True
    with pytest.raises(RuntimeError, match="auxiliary interrupted"):
        case.resume()
    assert (case.version, case.phase) == (3, "failed")
    assert inventory.read(case.state)["current"]["revision"] == "r2"
    assert inventory.read(case.pending)["current"]["revision"] == "r4"
    case.fail_aux = False
    case.actions.clear()
    return case


def test_retry_after_interruption_before_new_helm_revision(interrupted_retry):
    case = interrupted_retry
    case.resume()
    assert case.actions == [("auxiliary", "r1"), ("primary", 4)]
    assert case.readbacks == [4] and not case.pending.exists()
    assert inventory.read(case.state)["current"]["revision"] == "r4"


@pytest.fixture
def applied_rollback(rollback):
    case = rollback
    case.interrupt_primary = True
    with pytest.raises(KeyboardInterrupt):
        case.resume()
    assert (case.version, case.phase) == (3, "deployed")
    case.actions.clear()
    return case


@pytest.mark.parametrize("fault", ["untracked", "unmarked", "different-values"])
def test_deployed_revision_needs_a_rollback_target_and_exact_values(applied_rollback, fault):
    case = applied_rollback
    if fault == "untracked":
        case.pending.unlink()
    elif fault == "unmarked":
        journal = inventory.read(case.pending)
        del journal["rollbackTarget"], journal["rollbackBindingsDigest"]
        inventory.write(case.pending, journal)
    else:
        case.history[3]["replicas"] = {"web": 5}
    before = inventory.read(case.state)
    pending = inventory.read(case.pending) if case.pending.exists() else None
    with pytest.raises(ValueError):
        case.resume()
    assert not case.actions and inventory.read(case.state) == before
    assert (inventory.read(case.pending) if case.pending.exists() else None) == pending


def test_legacy_rollback_with_explicit_target_and_equal_values_can_finish(applied_rollback):
    case = applied_rollback
    journal = inventory.read(case.pending)
    del journal["rollbackBindingsDigest"]
    inventory.write(case.pending, journal)
    case.resume()
    assert case.actions == [("auxiliary", "r1")] and case.readbacks == [3]
    assert inventory.read(case.state)["current"]["revision"] == "r3" and not case.pending.exists()


def test_retry_readback_after_helm_already_applied(interrupted_retry):
    case = interrupted_retry
    case.interrupt_primary = True
    with pytest.raises(KeyboardInterrupt):
        case.resume()
    assert (case.version, case.phase) == (4, "deployed")
    case.actions.clear()
    case.history[4]["replicas"] = {"web": 5}
    with pytest.raises(ValueError, match="journaled target"):
        case.resume()
    assert not case.actions and case.pending.exists()
    del case.history[4]["replicas"]
    case.resume()
    assert case.actions == [("auxiliary", "r1")] and case.readbacks == [4]
    assert inventory.read(case.state)["current"]["revision"] == "r4" and not case.pending.exists()


@pytest.mark.parametrize("fault", ["deployed", "pending-rollback", "earlier", "values", "missing",
                                   "nonadjacent", "digest", "status-change"])
def test_retry_only_from_the_exact_failed_revision(interrupted_retry, monkeypatch, fault):
    case = interrupted_retry
    journal = inventory.read(case.pending)
    if fault in {"deployed", "pending-rollback"}:
        case.phase = fault
    elif fault == "earlier":
        case.version, case.phase = 2, "deployed"
    elif fault == "values":
        case.history[3]["replicas"] = {"web": 5}
    elif fault == "missing":
        journal.pop("rollbackRetryFrom")
    elif fault == "nonadjacent":
        journal["rollbackRetryFrom"] = "r5"
    elif fault == "digest":
        journal["rollbackBindingsDigest"] = "wrong"
    elif fault == "status-change":
        monkeypatch.setattr(flow, "verify_models", lambda *_: setattr(case, "phase", "deployed"))
    inventory.write(case.pending, journal)
    state = inventory.read(case.state)
    with pytest.raises(ValueError):
        case.resume()
    assert not case.actions and inventory.read(case.state) == state and inventory.read(case.pending) == journal


def interrupt_commit(case, monkeypatch):
    write = inventory.write

    def interrupt(path, data):
        write(path, data)
        if path == case.state:
            raise KeyboardInterrupt

    with monkeypatch.context() as fault:
        fault.setattr(inventory, "write", interrupt)
        with pytest.raises(KeyboardInterrupt):
            case.resume()
    assert inventory.read(case.state)["current"]["revision"] == f"r{case.version}" and case.pending.is_file()
    case.actions.clear()
    case.readbacks.clear()


@pytest.mark.parametrize("failures", [0, 2])
def test_committed_rollback_retry_only_finishes_the_journal(rollback, monkeypatch, failures):
    case = rollback
    case.fail_primary = True
    for _ in range(failures):
        with pytest.raises(subprocess.CalledProcessError):
            case.resume()
    case.fail_primary = False
    interrupt_commit(case, monkeypatch)
    before = inventory.read(case.state)
    case.resume()
    assert not case.actions and case.readbacks == [3 + failures]
    assert not case.pending.exists() and inventory.read(case.state) == before
    assert before["rollback"]["revision"] == "r2"


@pytest.mark.parametrize("fault", ["caller", "target", "journal", "observation", "profile", "pending-rollback", "later",
                                   "readback", "bindings", "replicas", "settings-journal", "settings-readback"])
def test_committed_rollback_stays_protected_on_conflict(rollback, monkeypatch, fault):
    case = rollback
    interrupt_commit(case, monkeypatch)
    journal = inventory.read(case.pending)
    if fault == "target":
        journal["rollbackTarget"] = "r2"
    elif fault == "journal":
        journal["rollbackBindingsDigest"] = "wrong"
    elif fault == "replicas":
        case.history[3]["replicas"] = {"web": 5}
    elif fault == "settings-journal":
        journal["rollbackValuesSha256"] = "0" * 64
    elif fault == "settings-readback":
        path = case.state.parent / "observed-r3.json"
        inventory.write(path, dict(inventory.read(path), helmValuesSha256="0" * 64))
    elif fault == "observation":
        inventory.write(case.state.parent / "observed-r3.json", inventory.read(case.state.parent / "observed-r1.json"))
    elif fault == "bindings":
        inventory.write(case.state.parent / "bindings-r3.json", {"unexpected": {}})
    elif fault == "readback":
        def unavailable(*args):
            raise ValueError("not ready")
        monkeypatch.setattr(release_site, "deployed_workload", unavailable)
    elif fault == "profile":
        pair = case.history[3]["clusterConfiguration"]["profiles"][0]
        pair["image"], pair["topology"]["policy_image"] = pair["topology"]["policy_image"], pair["image"]
    elif fault == "pending-rollback":
        case.phase = fault
    elif fault == "later":
        case.version = 4
        case.history[4] = deepcopy(case.history[3])
    inventory.write(case.pending, journal)
    before = inventory.read(case.state)
    with pytest.raises(ValueError):
        case.resume("r3" if fault == "caller" else "r2")
    assert not case.actions and inventory.read(case.state) == before and inventory.read(case.pending) == journal


@pytest.mark.parametrize("key", ["deliveryValuesSha256", "helmValuesSha256"])
def test_confirm_and_withdraw_check_accepted_settings_before_recovery(rollback, key):
    case = rollback
    path = case.state.parent / "observed-r2.json"
    digest = flow.plan_image_release.fingerprint(case.history[2])
    inventory.write(path, {**inventory.read(path), key: digest})
    case.history[2]["replicas"] = {"web": 5}
    with pytest.raises(ValueError, match="settings"):
        case.confirm()
    del case.history[2]["replicas"]
    case.confirm()
    case.fail_aux = True
    with pytest.raises(RuntimeError, match="auxiliary interrupted"):
        case.resume()
    case.fail_aux = False
    case.actions.clear()
    case.history[2]["replicas"] = {"web": 5}
    with pytest.raises(ValueError, match="settings"):
        case.withdraw()
    assert not case.actions and case.pending.is_file()
    del case.history[2]["replicas"]
    case.withdraw()
    assert not case.pending.is_file() and inventory.read(case.state)["current"]["revision"] == "r2"


@pytest.mark.parametrize("key", ["deliveryValuesSha256", "helmValuesSha256"])
def test_before_rollback_compare_complete_accepted_target(rollback, key):
    case = rollback
    path = case.state.parent / "observed-r1.json"
    digest = flow.plan_image_release.fingerprint(case.history[1])
    inventory.write(path, {**inventory.read(path), key: digest})
    case.history[1]["replicas"] = {"web": 5}
    with pytest.raises(ValueError, match="settings"):
        case.resume()
    assert not case.actions and not case.pending.exists()
    assert inventory.read(case.state)["current"]["revision"] == "r2"


def test_first_readback_rejects_drift_and_preserves_the_exact_goal(rollback, monkeypatch):
    case = rollback
    primary = subprocess.run

    def drift(*args, **kwargs):
        primary(*args, **kwargs)
        case.history[3]["replicas"] = {"web": 5}

    monkeypatch.setattr(subprocess, "run", drift)
    with pytest.raises(ValueError, match="settings"):
        case.resume()
    assert inventory.read(case.state)["current"]["revision"] == "r2"
    pending = inventory.read(case.pending)
    digest = flow.plan_image_release.fingerprint(case.history[1])
    assert pending["rollbackValuesSha256"] == digest
    assert not (case.state.parent / "observed-r3.json").exists()
    case.actions.clear()
    # Legacy observation with no complete fingerprint. Both copies now drift together.
    case.history[1] = deepcopy(case.history[3])
    with pytest.raises(ValueError, match="settings"):
        case.resume()
    assert not case.actions and inventory.read(case.pending) == pending
    for revision in (1, 3):
        del case.history[revision]["replicas"]
    case.resume()
    assert inventory.read(case.state.parent / "observed-r3.json")["helmValuesSha256"] == digest
    assert not case.pending.exists() and case.actions == [("auxiliary", "r1")]


def test_previously_committed_legacy_journal_checks_target_when_completing(rollback, monkeypatch):
    case = rollback
    interrupt_commit(case, monkeypatch)
    for path, key in [(case.pending, "rollbackValuesSha256"),
                      (case.state.parent / "observed-r3.json", "helmValuesSha256")]:
        data = inventory.read(path)
        data.pop(key, None)
        inventory.write(path, data)
    case.history[3]["replicas"] = {"web": 5}
    with pytest.raises(ValueError, match="settings"):
        case.resume()
    assert not case.actions and case.pending.exists()
    del case.history[3]["replicas"]
    case.resume()
    assert not case.pending.exists() and not case.actions
