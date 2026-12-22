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
    from scripts.dev import build_capability_image as build
    from .test_plan_image_updates import commit

    catalog = {role: {} for role in ("control", "web", "sim", "policy")}
    catalog["control"]["dockerfile"] = "Dockerfile.control"
    history = tmp_path / "control-history"
    history.mkdir()
    build.git(history, "init", "-q", "--template=")
    baseline = commit(history, **{"local_platform/persistence/migrations/001_start.sql": "SELECT 1;"})
    monkeypatch.setattr(inventory, "ROOT", history)
    site = {"stateDirectory": str(tmp_path), "namespace": "lab", "release": "pilot", "timeout": "1m",
            "helm": ["helm"], "kubectl": ["kubectl"], "candidate": {"url": "candidate", "pull": "candidate"},
            "formal": {"url": "formal", "pull": "formal"}}
    case = SimpleNamespace(state=tmp_path / "releases.json", pending=tmp_path / "pending.json",
                           history={}, version=2, phase="deployed", fail_primary=False, fail_aux=False,
                           actions=[], readbacks=[], interrupt_primary=False)
    accepted = None
    for version in (1, 2):
        images = {k: f"old/{k}@sha256:" + sha256(f"{k}-{version}".encode()).hexdigest() for k in catalog}
        images["control"] = dict(source=images["control"], recipe="Dockerfile.control", source_commit=baseline)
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

    run = subprocess.run

    def primary(command, *args, **kwargs):
        if command[0] == "git":
            return run(command, *args, **kwargs)
        assert kwargs["check"] and command[3:6] == ["rollback", "pilot", "1"]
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
    ready = {name: [name + "-ready"] for name in ("api", "orchestrator", "web")}
    monkeypatch.setattr(release_site, "_chart_workloads", lambda *_: (ready, {}))
    monkeypatch.setattr(flow.release_workloads, "restore", auxiliary)
    monkeypatch.setattr(subprocess, "run", primary)
    case.site = site
    case.catalog = catalog
    case.resume = resume
    case.withdraw = lambda: flow.operate(SimpleNamespace(command="withdraw", revision="r3"), catalog, site)
    case.confirm = lambda: flow.operate(SimpleNamespace(command="confirm", revision="r2"), catalog, site)
    return case


@pytest.mark.parametrize("change", [
    "migrations/002_next.sql", "identity_migrations/024_member.sql", "migrations/001_start.sql",
    "unavailable", "unrecorded",
])
def test_rollback_checks_database_compatibility_before_touching_the_site(rollback, monkeypatch, change):
    from .test_plan_image_updates import commit

    state = inventory.read(rollback.state)
    control = state["current"]["images"]["control"]
    if change == "unrecorded":
        del control["source_commit"]
    elif change == "unavailable":
        control["source_commit"] = "f" * 40
    else:
        control["source_commit"] = commit(inventory.ROOT, **{"local_platform/persistence/" + change: "SELECT 2;"})
    inventory.write(rollback.state, state)
    monkeypatch.setattr(flow, "command_json", lambda *_: pytest.fail("Schema check must precede Helm"))
    with pytest.raises(ValueError, match="PostgreSQL"):
        rollback.resume()
    assert not rollback.pending.exists() and not rollback.actions and inventory.read(rollback.state) == state


def test_old_release_can_still_restore_workers_when_the_control_digest_is_unchanged():
    from scripts.dev.plan_image_updates import check_control_rollback

    current = {"images": {"control": {"source": "site/control@sha256:" + "2" * 64}}}
    target = {"images": {"control": {"source": "archive/control@sha256:" + "2" * 64}}}
    check_control_rollback(None, current, target)
    current["images"]["control/aux"] = {"source": "site/control@sha256:" + "3" * 64}
    target["images"]["control/aux"] = target["images"]["control"]
    target["images"]["control"] = current["images"]["control/aux"]
    with pytest.raises(ValueError, match="Unverified PostgreSQL"):
        check_control_rollback(None, current, target)


def test_rollback_allows_control_code_change_with_same_database_inputs(rollback):
    from .test_plan_image_updates import commit

    state = inventory.read(rollback.state)
    control = state["current"]["images"]["control"]
    control["source_commit"] = commit(inventory.ROOT, **{"local_platform/app/view.py": "# display"})
    inventory.write(rollback.state, state)
    rollback.resume()
    assert inventory.read(rollback.state)["current"]["revision"] == "r3"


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


@pytest.mark.parametrize("status", ["READY", "VALIDATING"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_rollback_rechecks_models_registered_since_preflight(rollback, monkeypatch, status, interrupted):
    from scripts.dev.check_release_model_bindings import check

    case = rollback
    initial = case.state.read_bytes()

    def config(raw):
        profile, = raw["profiles"]
        worker = SimpleNamespace(id=profile["id"], image=profile["image"], sha256=flow.plan_image_release.fingerprint(profile))
        return SimpleNamespace(profiles={worker.id: worker}, routes={})

    old = config(case.history[2]["clusterConfiguration"]).profiles["pair"]
    late = [("b" * 16, status, old.id, old.sha256, old.image)]

    def verify(site, values, before=None):
        # The API Pod is already running the rolled-back profile at readback.
        assert case.version == 3
        target = config(values["clusterConfiguration"])
        source = config(before) if before is not None else target
        return {"protectedModels": check(source, target, late)}

    monkeypatch.setattr(release_site, "verify_models", verify)
    if interrupted:
        case.interrupt_primary = True
        with pytest.raises(KeyboardInterrupt):
            case.resume()
    with pytest.raises(ValueError, match="still depends"):
        case.resume()
    assert case.pending.is_file() and case.state.read_bytes() == initial
    assert not case.state.with_name("observed-r3.json").exists()
    late.clear()
    case.resume()
    assert case.actions.count(("primary", 3)) == 1
    assert not case.pending.exists() and inventory.read(case.state)["current"]["revision"] == "r3"


@pytest.mark.parametrize("legacy", [True, False])
def test_rollback_checks_the_recorded_source_before_moving_consumers(rollback, legacy):
    case = rollback
    path = case.state.with_name("observed-r2.json")
    if not legacy:
        settings = flow.plan_image_release.fingerprint(case.history[2])
        inventory.write(path, dict(inventory.read(path), helmValuesSha256=settings))
    case.history[2]["clusterConfiguration"]["profiles"][0]["image"] = "different"
    with pytest.raises(ValueError, match="source image bindings" if legacy else "Helm settings differ"):
        case.resume()
    assert not case.actions and not case.pending.exists()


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
    saved = inventory.read(case.state.with_name("observed-r3.json"))
    assert not {"appliedChart", "rollbackChartReview", "deliveryQualifications"}.intersection(saved)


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


def interrupt_commit(case, monkeypatch, operation=None):
    write = inventory.write

    def interrupt(path, data):
        write(path, data)
        if path == case.state:
            raise KeyboardInterrupt

    with monkeypatch.context() as fault:
        fault.setattr(inventory, "write", interrupt)
        with pytest.raises(KeyboardInterrupt):
            (operation or case.resume)()
    assert inventory.read(case.state)["current"]["revision"] == f"r{case.version}" and case.pending.is_file()
    case.actions.clear()
    case.readbacks.clear()


@pytest.mark.parametrize("recover_committed", [False, True])
def test_only_retry_cleanup_after_confirmed_rollback(rollback, tmp_path, monkeypatch, recover_committed):
    case = rollback
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    site_file = tmp_path / "site.json"
    inventory.write(site_file, case.site)
    if recover_committed:
        interrupt_commit(case, monkeypatch)
    original = flow.operate
    attempts = []

    def operate(args, *rest, **kwargs):
        if args.command != "sweep":
            return original(args, *rest, **kwargs)
        assert not case.pending.exists()
        attempts.append(inventory.read(case.state))
        if len(attempts) == 1:
            raise ValueError("private registry location")

    monkeypatch.setattr(flow, "operate", operate)
    with pytest.raises(flow.PostCommitCleanupError) as failure:
        flow.run(SimpleNamespace(command="rollback", site=site_file, expected="r2"), case.catalog)
    assert failure.value.report == {
        "operation": "rollback", "revision": "r3", "confirmed": True, "cleanup": "incomplete", "retry": "sweep",
    }
    assert "private registry" not in str(failure.value)
    marker = tmp_path / flow.site_delivery.MARKER
    pause = marker.read_bytes()
    assert attempts[0]["current"]["revision"] == "r3" and attempts[0]["rollback"]["revision"] == "r2"
    assert case.version == 3 and not case.pending.exists()
    actions = list(case.actions)
    flow.run(SimpleNamespace(command="sweep", site=site_file), case.catalog)
    assert attempts[0] == attempts[1] == inventory.read(case.state)
    assert case.actions == actions and case.version == 3 and marker.read_bytes() == pause


def test_unconfirmed_rollback_still_raises_the_original_failure(rollback, tmp_path, monkeypatch):
    case = rollback
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    site_file = tmp_path / "site.json"
    inventory.write(site_file, case.site)
    case.fail_primary = True
    with pytest.raises(subprocess.CalledProcessError):
        flow.run(SimpleNamespace(command="rollback", site=site_file, expected="r2"), case.catalog)
    assert case.pending.is_file() and inventory.read(case.state)["current"]["revision"] == "r2"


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
        monkeypatch.setattr(release_site, "_chart_workloads", unavailable)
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

    def drift(command, *args, **kwargs):
        result = primary(command, *args, **kwargs)
        if command[0] == "helm":
            case.history[3]["replicas"] = {"web": 5}
        return result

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


@pytest.fixture
def chart_rollback(rollback, monkeypatch, tmp_path):
    """Both image baselines use chart A. Revision 1 was independently confirmed with chart B."""
    from scripts.dev import build_capability_image as build, image_handoff, release_chart, site_chart
    from .test_plan_image_updates import commit

    case = rollback
    repo = tmp_path / "source"
    repo.mkdir()
    build.git(repo, "init", "-q", "--template=", "--initial-branch=main")
    path = release_chart.CHART + "/values.yaml"
    old = commit(repo, **{path: "replicas: 1\n", release_chart.CHART + "/Chart.yaml": "name: test\n",
                         release_chart.CHART + "/templates/job.yaml": "kind: Job\n"})
    source = commit(repo, **{path: "replicas: 2\n"})
    head = commit(repo, **{path: "replicas: 1\n"})
    monkeypatch.setattr(inventory, "ROOT", repo)
    state = inventory.read(case.state)
    for release in state.values():
        for role, image in release["images"].items():
            image.update(recipe="Dockerfile." + role, source_commit=old)
            case.catalog[role].update(dockerfile=image["recipe"])
    inventory.validate(state, case.catalog)
    inventory.write(case.state, state)
    original = tmp_path / "observed-r1.json"
    saved = inventory.read(original)
    saved.update(configMapUID="old", readyPods={key: ["original"] for key in ("api", "web", "orchestrator")},
                 helmValuesSha256=release_site.settings_digest(case.history[1]))
    saved["appliedChart"] = site_chart.receipt(repo, tmp_path, state["rollback"], saved, source,
                                              release_chart.identity(repo, source, {}))
    inventory.write(original, saved)

    def unchanged(root, selected, *args, state, **kwargs):
        # No changes to the image trees in the two identical values revisions.
        bases = {image["source_commit"] for image in state["current"]["images"].values()}
        assert bases == {old} and not build.git(root, "diff", old, selected)
        return dict(source_commit=selected, release_revision=state["current"]["revision"], inputs_sha256="1" * 64,
                    catalog_chain=[], catalog_sha256="2" * 64, roles={k: dict(action="unchanged") for k in case.catalog},
                    built=False, deployed=False, package_payloads_checked=False, deployment_paths=[], blocked=[])

    monkeypatch.setattr(image_handoff.offline, "check", unchanged)

    def review():
        state, checksum = flow.site_delivery.accepted_ledger(case.state)
        paused = tmp_path / flow.site_delivery.MARKER
        flow.site_delivery.resume(repo, tmp_path, case.catalog, revision=state["current"]["revision"],
                                  state_hash=checksum, commit=head, paused_hash=sha256(paused.read_bytes()).hexdigest())
        return image_handoff.review(repo, head, case.state, None, None, {})

    case.origin, case.source, case.review = original, source, review
    return case


def standalone_confirmation(path, release):
    record = inventory.read(path)
    record.pop("appliedChart")
    digest = flow.records({"current": release})["web"]
    job = dict(manifest=digest, jobUID="original-job", pods={"original-pod": digest},
               commandSha256="1" * 64, stageSha256="2" * 64, proofSha256="3" * 64, sealedSha256="4" * 64)
    summary = dict(revision=release["revision"], planSha256="5" * 64, roles={"web": job})
    inventory.write(path, dict(record, deliveryPlanSha256=summary["planSha256"], deliveryQualifications=summary))
    return summary


@pytest.mark.parametrize("failure", [None, "lost-reply", "ledger"])
def test_rollback_keeps_standalone_qualification_without_certifying_a_chart(chart_rollback, monkeypatch, failure):
    case = chart_rollback
    job = standalone_confirmation(case.origin, inventory.read(case.state)["rollback"])
    original = case.origin.read_bytes()
    if failure == "lost-reply":
        case.interrupt_primary = True
        with pytest.raises(KeyboardInterrupt):
            case.resume()
    elif failure == "ledger":
        interrupt_commit(case, monkeypatch)
    if failure:
        assert inventory.read(case.pending)["rollbackChartReadbackSha256"] == sha256(original).hexdigest()
    case.resume()
    assert case.origin.read_bytes() == original and not case.pending.exists()
    saved = inventory.read(case.state.with_name("observed-r3.json"))
    assert saved["deliveryQualifications"] == job and saved["rollbackChartReview"] == "r1"
    assert "appliedChart" not in saved and "deliveryPlanSha256" not in saved
    event = case.review()
    assert "applied_chart" not in event and event["decision"] == "deployment-review"


@pytest.mark.parametrize("fault", ["target", "journal", "missing", "replaced", "review"])
def test_rollback_journal_retained_for_changed_standalone_qualification(chart_rollback, monkeypatch, fault):
    case = chart_rollback
    standalone_confirmation(case.origin, inventory.read(case.state)["rollback"])
    if fault == "target":
        case.interrupt_primary = True
        with pytest.raises(KeyboardInterrupt):
            case.resume()
        case.actions.clear()
        path = case.origin
    else:
        interrupt_commit(case, monkeypatch)
        path = case.state.with_name("observed-r3.json")
    record = inventory.read(path)
    if fault == "journal":
        path = case.pending
        record = inventory.read(path)
        record.pop("rollbackChartReadbackSha256")
    elif fault == "missing":
        record.pop("deliveryQualifications")
    elif fault == "review":
        record.pop("rollbackChartReview")
    else:
        record["deliveryQualifications"]["roles"]["web"]["jobUID"] = "another-valid-job"
    inventory.write(path, record)
    previous = case.pending.read_bytes(), case.state.read_bytes()
    with pytest.raises(ValueError, match="chart|qualification"):
        case.resume()
    assert not case.actions and (case.pending.read_bytes(), case.state.read_bytes()) == previous


@pytest.mark.parametrize("when", ["before", "during"])
def test_withdrawing_a_failed_rollback_keeps_its_target_pinned(chart_rollback, monkeypatch, when):
    case = chart_rollback
    standalone_confirmation(case.origin, inventory.read(case.state)["rollback"])
    case.fail_aux = True
    with pytest.raises(RuntimeError, match="auxiliary interrupted"):
        case.resume()
    case.actions.clear()
    prior = inventory.read(case.origin)
    changed = deepcopy(prior)
    changed["deliveryQualifications"]["roles"]["web"]["proofSha256"] = "0" * 64
    original = flow.live_readback

    def change_target(*args, **kwargs):
        result = original(*args, **kwargs)
        inventory.write(case.origin, changed)
        return result

    with monkeypatch.context() as patch:
        if when == "during":
            patch.setattr(flow, "live_readback", change_target)
        else:
            inventory.write(case.origin, changed)
        with pytest.raises(ValueError, match="chart|qualification"):
            case.withdraw()
    assert case.pending.exists() and (when == "during" or not case.actions)
    inventory.write(case.origin, prior)
    case.withdraw()
    assert not case.pending.exists() and inventory.read(case.state)["current"]["revision"] == "r2"


@pytest.fixture
def chart_withdrawal(chart_rollback):
    """A separate upgrade failed. Helm restored the accepted values, possibly as r4."""
    case = chart_rollback
    state = inventory.read(case.state)
    case.accepted = case.state.with_name("observed-r2.json")
    current = inventory.read(case.accepted)
    current.update(configMapUID="second", readyPods={key: ["second"] for key in ("api", "web", "orchestrator")},
                   helmValuesSha256=release_site.settings_digest(case.history[2]))
    digest = flow.release_chart.identity(inventory.ROOT, case.source, {})
    current["appliedChart"] = flow.site_chart.receipt(inventory.ROOT, case.state.parent, state["current"],
                                                     current, case.source, digest)
    inventory.write(case.accepted, current)
    inventory.write(case.pending, {"rollback": state["current"], "current": dict(state["rollback"], revision="r3")})
    case.version = 4
    case.history[4] = deepcopy(case.history[2])
    return case


def test_withdrawal_preserves_standalone_qualification_on_the_new_revision(chart_withdrawal):
    case = chart_withdrawal
    job = standalone_confirmation(case.accepted, inventory.read(case.state)["current"])
    previous = case.accepted.read_bytes()
    case.withdraw()
    saved = inventory.read(case.state.with_name("observed-r4.json"))
    assert case.accepted.read_bytes() == previous and not case.pending.exists()
    assert saved["deliveryQualifications"] == job and saved["rollbackChartReview"] == "r2"
    assert "appliedChart" not in saved and "deliveryPlanSha256" not in saved


@pytest.mark.parametrize("fault", ["missing", "replaced", "invented", "chart", "predecessor"])
def test_committed_withdrawal_rechecks_the_original_evidence_before_cleanup(chart_withdrawal, monkeypatch, fault):
    case = chart_withdrawal
    original = inventory.read(case.accepted)
    job = standalone_confirmation(case.accepted, inventory.read(case.state)["current"])
    if fault in {"invented", "chart"}:
        inventory.write(case.accepted, original)
    interrupt_commit(case, monkeypatch, case.withdraw)
    path = case.state.with_name("observed-r4.json")
    saved = inventory.read(path)
    changed = deepcopy(saved)
    journal = inventory.read(case.pending)
    if fault == "predecessor":
        inventory.write(case.pending, dict(journal, rollback=None))
        del changed["deliveryQualifications"]
    elif fault == "missing":
        del changed["deliveryQualifications"]
    elif fault == "replaced":
        changed["deliveryQualifications"]["roles"]["web"]["jobUID"] = "unrelated-job"
    elif fault == "invented":
        changed["deliveryQualifications"] = job
    else:
        del changed["rollbackChartReview"]
        changed["appliedChart"] = flow.site_chart.receipt(
            inventory.ROOT, case.state.parent, inventory.read(case.state)["current"], changed,
            case.source, original["appliedChart"]["chart_sha256"])
    inventory.write(path, changed)
    before = case.state.read_bytes(), case.pending.read_bytes()
    with pytest.raises(ValueError, match="qualification|chart|original accepted"):
        case.withdraw()
    assert (case.state.read_bytes(), case.pending.read_bytes()) == before
    inventory.write(case.pending, journal)
    inventory.write(path, saved)
    case.withdraw()
    assert not case.pending.exists() and inventory.read(path) == saved and not case.actions


@pytest.mark.parametrize("proven", [True, False])
def test_withdrawal_under_new_revision_preserves_chart_review(chart_withdrawal, proven):
    case = chart_withdrawal
    if not proven:
        prior = inventory.read(case.accepted)
        prior.pop("appliedChart")
        inventory.write(case.accepted, dict(prior, rollbackChartReview="r1"))
    before = case.accepted.read_bytes()
    rollback = inventory.read(case.state)["rollback"]
    case.withdraw()
    assert not case.pending.exists() and case.accepted.read_bytes() == before
    assert inventory.read(case.state)["rollback"] == rollback
    saved = inventory.read(case.state.with_name("observed-r4.json"))
    assert "appliedChart" not in saved
    event = case.review()
    assert event["decision"] == "deployment-review" and event["deployment_paths"] == [flow.release_chart.CHART]
    assert "applied_chart" not in event and saved["rollbackChartReview"] == "r2"


def test_same_revision_withdrawal_keeps_exact_chart_readback(chart_withdrawal):
    case = chart_withdrawal
    case.version = 2
    before = case.accepted.read_bytes()
    case.withdraw()
    assert not case.pending.exists() and case.accepted.read_bytes() == before
    assert case.review()["applied_chart"]["source_commit"] == case.source


@pytest.mark.parametrize("when", ["before", "during"])
def test_withdrawal_stops_if_accepted_chart_changes(chart_withdrawal, monkeypatch, when):
    case = chart_withdrawal
    before = case.state.read_bytes()
    if when == "during":
        read = flow.live_readback

        def altered(*args, **kwargs):
            result = read(*args, **kwargs)
            data = inventory.read(case.accepted)
            data.pop("appliedChart")
            inventory.write(case.accepted, data)
            return result

        monkeypatch.setattr(flow, "live_readback", altered)
    else:
        inventory.write(case.accepted, dict(inventory.read(case.accepted), configMapUID="changed"))
    with pytest.raises(ValueError, match="chart"):
        case.withdraw()
    assert case.pending.exists() and case.state.read_bytes() == before
    assert not case.state.with_name("observed-r4.json").exists()


@pytest.mark.parametrize("failure", [None, "failed-helm", "lost-reply", "ledger"])
def test_chart_only_change_never_becomes_noop_after_rollback(chart_rollback, failure, monkeypatch):
    case = chart_rollback
    original = case.origin.read_bytes()
    if failure == "failed-helm":
        case.fail_primary = True
        with pytest.raises(subprocess.CalledProcessError):
            case.resume()
        case.fail_primary = False
    if failure == "lost-reply":
        case.interrupt_primary = True
        with pytest.raises(KeyboardInterrupt):
            case.resume()
        case.interrupt_primary = False
    if failure == "ledger":
        interrupt_commit(case, monkeypatch)
    case.resume()
    assert case.origin.read_bytes() == original and not case.pending.exists()
    event = case.review()
    assert event["decision"] == "deployment-review" and not event["rebuild"]
    current = inventory.read(case.state)["current"]
    saved = inventory.read(case.state.with_name("observed-" + current["revision"] + ".json"))
    if failure == "lost-reply":
        assert "applied_chart" not in event and "appliedChart" not in saved
        assert saved["rollbackChartReview"] == "r1"
        assert event["deployment_paths"] == [flow.release_chart.CHART]
    else:
        assert event["applied_chart"]["source_commit"] == case.source
        assert event["deployment_paths"] == [flow.release_chart.CHART + "/values.yaml"]
        proof = saved.pop("appliedChart")
        assert proof["readback_sha256"] == flow.plan_image_release.fingerprint(saved)
        assert proof["release_sha256"] == flow.plan_image_release.fingerprint(current)
        assert proof["readback_sha256"] != json.loads(original)["appliedChart"]["readback_sha256"]


@pytest.mark.parametrize("when", ["before", "during", "retry", "committed"])
def test_changed_rollback_chart_proof_keeps_the_recovery_point(chart_rollback, monkeypatch, when):
    case = chart_rollback

    def changed(path):
        record = inventory.read(path)
        record["configMapUID"] = "unexpected"
        inventory.write(path, record)

    if when == "during":
        original = flow.live_readback

        def read(*args, **kwargs):
            result = original(*args, **kwargs)
            changed(case.origin)
            return result

        monkeypatch.setattr(flow, "live_readback", read)
    elif when == "committed":
        interrupt_commit(case, monkeypatch)
        changed(case.state.with_name("observed-r3.json"))
    elif when == "retry":
        case.interrupt_primary = True
        with pytest.raises(KeyboardInterrupt):
            case.resume()
        record = inventory.read(case.origin)
        record.pop("appliedChart")
        inventory.write(case.origin, record)
        case.actions.clear()
    else:
        changed(case.origin)
    before = case.state.read_bytes()
    with pytest.raises(ValueError, match="chart"):
        case.resume()
    assert case.state.read_bytes() == before
    assert case.pending.exists() is (when != "before")
    if when != "during":
        assert not case.actions


@pytest.mark.parametrize("fault", ["pending", "ambiguous", "same-version", "moved-site"])
def test_rollback_cannot_invent_a_chart_for_an_unproven_target(chart_rollback, fault):
    case = chart_rollback
    if fault == "pending":
        case.fail_primary = True
        with pytest.raises(subprocess.CalledProcessError):
            case.resume()
        case.fail_primary = False
        journal = inventory.read(case.pending)
        journal["rollbackChartReadbackSha256"] = "0" * 64
        inventory.write(case.pending, journal)
        case.actions.clear()
    else:
        record = inventory.read(case.origin)
        if fault == "moved-site":
            record["appliedChart"]["site_sha256"] = "0" * 64
        else:
            record["rollbackChartReview"] = "r1"
            if fault == "same-version":
                record.pop("appliedChart")
        inventory.write(case.origin, record)
    state = case.state.read_bytes()
    with pytest.raises(ValueError, match="chart"):
        case.resume()
    assert not case.actions and case.state.read_bytes() == state
