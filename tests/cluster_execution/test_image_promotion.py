"""Exercise candidate/production separation, exact copies, cutover and independent recovery."""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
from argparse import Namespace
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from scripts.dev import archive_release_images as archive
from scripts.dev import image_promotion as flow
from scripts.dev import release_inventory as inv
from scripts.dev.release_registry import INDEX, MANIFEST, Registry


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def test_complete_plan_rejects_unqualified_builds_new_variants_and_incomplete_roles():
    sha, new = digest(b"one"), digest(b"two")
    catalog = {"control": {}, "web": {}, "worker": {}}
    images = {k: "workstation/old@" + sha for k in ("control", "web", "worker", "worker/warm")}
    state = inv.advance(None, {"revision": "r2", "images": images}, "none", catalog)
    def proof(key, actual):
        assert (key, actual) == ("worker", new)
        return {"digest": actual, "role": key, "podUID": "worker-pod", "recipe": None}
    plan = {"revision": "r3", "images": {"control": sha, "web": sha, "worker": new}}
    result = flow.proposed(state, plan, "r2", catalog, proof)
    assert result["rollback"] == state["current"]
    assert result["current"]["images"]["worker"]["source"] == "sim-platform-build/worker@" + new
    for images in ({"control": sha}, {**plan["images"], "worker/warm": new}):
        with pytest.raises(ValueError):
            flow.proposed(state, dict(plan, images=images), "r2", catalog, proof)
    with pytest.raises(ValueError, match="Missing qualified"):
        flow.proposed(state, plan, "r2", catalog, lambda key, sha: dict(role=key, digest=sha))


def test_qualified_commit_survives_partial_promotion_and_digest_reuse():
    catalog = inv.read(inv.CATALOG)
    role = "control"
    path = catalog[role]["dockerfile"]
    first, second = digest(b"full"), digest(b"overlay")
    commit = "a" * 40

    def proof(key, sha):
        recipe = path + "#control" if sha == first else inv.LAYER + "#application"
        return {"role": key, "digest": sha, "podUID": "pod", "recipe": recipe,
                "receipt": {"source_commit": commit, "dockerfile": recipe.partition("#")[0]}}

    original = flow.proposed(None, {"revision": "r1", "images": {role: first}}, "none", catalog, proof)
    row = original["current"]["images"][role]
    assert row["source_commit"] == commit
    patched = flow.proposed(original, {"revision": "r2", "images": {role: second}}, "r1", catalog, proof)
    assert "source_commit" not in patched["current"]["images"][role]
    assert patched["rollback"] == original["current"]
    reused = flow.proposed(patched, {"revision": "r3", "images": {role: first}}, "r2", catalog, None)
    assert reused["current"]["images"][role] == row
    # Repeating a release without supplying metadata cannot erase a known commit.
    carried = inv.advance(reused, {"revision": "r4", "images": {role: row["source"]}}, "r3", catalog)
    assert carried["current"]["images"][role] == row
    for bad in ("1" * 40, "HEAD", None):
        changed = {"source": row["source"], "source_commit": bad}
        with pytest.raises(ValueError, match="source commit"):
            inv.advance(reused, {"revision": "r4", "images": {role: changed}}, "r3", catalog)
    for bad in (None, "HEAD", "0123", "F" * 40):
        initial = {"source": row["source"], "source_commit": bad, "recipe": row["recipe"]}
        with pytest.raises(ValueError, match="source commit"):
            inv.advance(None, {"revision": "r1", "images": {role: initial}}, "none", catalog)


def test_qualified_receipt_for_a_different_digest_cannot_seed_release(tmp_path):
    site = {"formal": {"url": "http://localhost:1", "pull": "formal"},
            "candidate": {"url": "http://localhost:2", "pull": "candidate"},
            "stateDirectory": str(tmp_path)}
    sha = digest(b"planned")
    other = digest(b"other")
    catalog = {"postgres": {"upstream": "example.invalid/db", "digest": other}}
    qualified = flow.proof_path(tmp_path, "postgres", sha)
    qualified.parent.mkdir(parents=True)
    inv.write(qualified, {"recipe": None, "role": "postgres", "digest": sha, "podUID": "pod",
                          "receipt": {"role": "postgres", "manifest_digest": other,
                                      "upstream": "example.invalid/db@" + other}})
    plan = tmp_path / "plan"
    inv.write(plan, {"revision": "r1", "images": {"postgres": sha}})
    with pytest.raises(ValueError, match="does not match"):
        flow.operate(Namespace(command="prepare", plan=plan, expected="none"), catalog, site)
    assert not (tmp_path / "pending.json").exists()


def test_only_the_original_consumer_can_keep_an_enrolled_legacy_ref():
    sha = digest(b"x")
    roles = ["control", "web", "worker"]
    state = inv.advance(None, {"revision": "r1", "images": {k: "old/" + k + "@" + sha for k in roles}},
                        "none", dict.fromkeys(roles, {}))
    site = {"formal": {"pull": "formal:443"}}
    refs = {k: flow.pin("formal:443", k, sha) for k in roles}
    profile = {"id": "gpu", "image": "legacy/old/worker@" + sha,
               "topology": {"policy_image": refs["worker"]}}
    values = {"images": {k: refs[k] for k in ("control", "web")}, "clusterConfiguration": {
        "profiles": [profile], "input_staging_images": {"gpu": refs["worker"]}}}
    allow = {"profile/gpu": {"key": "worker", "legacy": profile["image"], "canonical": refs["worker"]}}
    assert flow.check_values(site, state, values, allow) == allow
    profile["id"] = "new"
    with pytest.raises(ValueError, match="profile/new"):
        flow.check_values(site, state, values, allow)
    profile["image"] = refs["worker"]
    assert flow.check_values(site, state, values, allow) == {}
    profile["topology"] = "single"
    assert flow.check_values(site, state, values, allow) == {}
    values["clusterConfiguration"]["input_staging_images"]["gpu"] = "other.invalid/worker:latest"
    with pytest.raises(ValueError, match="staging/gpu"):
        flow.check_values(site, state, values, allow)


def test_reserved_formal_pin_can_be_qualified_without_rotating_either_slot(tmp_path, monkeypatch):
    from types import SimpleNamespace

    catalog = {"worker": {}}
    sha = digest(b"accepted")
    source = "old/warm@" + sha
    current = inv.advance(None, {"revision": "r2", "images": {"worker/warm": source}}, "none", catalog)
    state_file = tmp_path / "releases.json"
    journal = tmp_path / "pending.json"
    inv.write(state_file, current)
    plan = tmp_path / "plan"
    values = tmp_path / "values"
    inv.write(plan, {"revision": "r3", "images": {"worker": sha}})
    inv.write(values, {"images": {}, "clusterConfiguration": {"profiles": [
        {"id": "gpu", "image": "formal/sim-platform/worker@" + sha}]}})
    site = {"stateDirectory": str(tmp_path), "candidate": {"url": "http://localhost:1", "pull": "candidate"},
            "formal": {"url": "http://localhost:2", "pull": "formal"}}
    copies = []
    monkeypatch.setattr(Registry, "manifest", lambda self, repo, tag, *, missing: None)
    monkeypatch.setattr(Registry, "copy", lambda self, src, digest, dst, tag: copies.append((src, digest, dst, tag)))
    args = SimpleNamespace(command="reserve", plan=plan, values=values, expected="r2", revision="r3")
    flow.operate(args, catalog, site)
    flow.operate(args, catalog, site)
    assert set(copies) == {("sim-platform/worker", sha, "sim-platform/worker", "r3")}
    assert inv.read(journal)["qualificationOnly"] and inv.read(state_file) == current
    args.command = "confirm"
    with pytest.raises(ValueError, match="Prepare"):
        flow.operate(args, catalog, site)
    args.command = "prepare"
    def unqualified(*args):
        raise ValueError("Missing READY model")
    monkeypatch.setattr(flow, "verify_models", unqualified)
    with pytest.raises(ValueError, match="READY"):
        flow.operate(args, catalog, site)
    assert inv.read(journal)["qualificationOnly"] and inv.read(state_file) == current
    monkeypatch.setattr(flow, "verify_models", lambda *args: {})
    flow.operate(args, catalog, site)
    assert "qualificationOnly" not in inv.read(journal)
    assert inv.read(journal)["current"]["images"]["worker"]["source"] == source
    assert inv.read(state_file) == current


def test_external_workloads_share_a_chart_role_and_require_each_named_container(tmp_path, monkeypatch):
    from scripts.dev import release_workloads as workloads

    control, db = digest(b"control"), digest(b"postgres")
    site = {"formal": {"pull": "registry"}, "consumers": [["kubectl"]], "timeout": "1m"}
    etc = {"cluster": 0, "namespace": "identity", "kind": "StatefulSet", "name": "identity"}
    site["releaseWorkloads"] = [dict(etc, group="containers", container="sql", role="postgres"),
                                dict(etc, group="initContainers", container="config", role="control")]
    state = inv.advance(None, {"revision": "r2", "images": {"control": "old/control@" + control,
                                                             "postgres": "old/postgres@" + db}}, "none",
                        {"control": {}, "postgres": {}})
    c = "registry/sim-platform/control@" + control
    d = "registry/sim-platform/postgres@" + db
    key_sql, key_init = workloads.targets(site)
    values = {"images": {"control": c}, "clusterConfiguration": {"profiles": []},
              "releaseWorkloadImages": {key_sql: d, key_init: c}}
    assert flow.check_values(site, state, values) == {}
    with pytest.raises(ValueError, match="Auxiliary"):
        flow.check_values(site, state, {**values, "releaseWorkloadImages": {key_sql: d}})

    live = {key_sql: ["/spec/template/spec/containers/0", "old/sql@" + db, "Never"],
            key_init: ["/spec/template/spec/initContainers/0", "old/config@" + control, "Always"]}
    def read(site, identity, group):
        return ["kubectl"], {"uid": "pod-owner", "resourceVersion": "12"}, {k: live[k] for k in group}
    monkeypatch.setattr(workloads, "_read", read)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if "patch" in args:
            patch = json.loads(args[-1])
            assert patch[:2] == [{"op": "test", "path": "/metadata/uid", "value": "pod-owner"},
                                 {"op": "test", "path": "/metadata/resourceVersion", "value": "12"}]
            for change in patch[2:]:
                path, field = change["path"].rsplit("/", 1)
                key = next(k for k, row in live.items() if row[0] == path)
                index = {"image": 1, "imagePullPolicy": 2}[field]
                if change["op"] == "test":
                    assert live[key][index] == change["value"]
                else:
                    live[key][index] = change["value"]
    monkeypatch.setattr(workloads.subprocess, "run", run)
    after = values["releaseWorkloadImages"]
    before = workloads.snapshot(site, tmp_path, "r1", {}, after)
    workloads.apply(site, before, after)
    workloads.apply(site, before, after)
    assert len([args for args in calls if "patch" in args]) == 1
    assert live[key_sql][2] == "IfNotPresent" and live[key_init][2] == "Always"
    workloads.confirmed(site, tmp_path, "r2", after)
    assert workloads.snapshot(site, tmp_path, "r1", {}, after) == before
    workloads.restore(site, tmp_path, "r1", after, workloads.previous(tmp_path, "r1", after))
    assert {k: ref for k, (_, ref, _) in live.items()} == before and live[key_sql][2] == "Never"
    inv.write(tmp_path / "workloads-r1.json", before)
    assert workloads.snapshot(site, tmp_path, "r1", before, after) == before
    live[key_sql][1] = "unrelated/sql@" + digest(b"somebody else's rollout")
    with pytest.raises(ValueError, match="Concurrent change"):
        workloads.apply(site, before, after)
    assert len([args for args in calls if "patch" in args]) == 2


def test_auxiliary_helm_binds_worker_only_roles_and_rolls_the_original_revision(tmp_path, monkeypatch):
    from copy import deepcopy
    from scripts.dev import release_helm

    sha = digest(b"capture")
    roles = ("control", "web", "worker-mujoco")
    state = inv.advance(None, {"revision": "r2", "images": {r: "build/" + r + "@" + sha for r in roles}},
                        "none", {r: {} for r in roles})
    site = {"formal": {"pull": "formal"}, "timeout": "1m", "consumers": [["kubectl"]],
            "releaseHelm": [{"cluster": 0, "namespace": "lab", "release": "capture", "helm": ["helm"], "chart": "/chart"}]}
    key, = release_helm.targets(site)
    control = {r: flow.pin("formal", r, sha) for r in ("control", "web")}
    main = {"images": control, "clusterConfiguration": {"profiles": []}}
    worker = {"id": "portable", "image": flow.pin("formal", "worker-mujoco", sha)}
    new = {"images": control, "clusterConfiguration": {"profiles": [worker]}}
    selections = {key: new}
    assert flow.check_values(site, state, main | {"releaseHelmValues": selections}) == {}
    with pytest.raises(ValueError, match="cover every"):
        flow.check_values(site, state, main | {"releaseHelmValues": {}})
    wrong = deepcopy(new)
    wrong["images"]["control"] = control["web"]
    with pytest.raises(ValueError, match="images/control"):
        flow.check_values(site, state, main | {"releaseHelmValues": {key: wrong}})
    old = deepcopy(new)
    old["clusterConfiguration"]["profiles"][0]["image"] = "old/capture@" + sha
    history = {7: old | {"secrets": {"apiDatabase": "original-enrollment", "optional": None}, "replicas": {"api": 1, "web": 1}}}
    current = [7]
    monkeypatch.setattr(release_helm, "read", lambda target, revision=None: (
        revision or current[0], deepcopy(history[revision or current[0]])))
    overrides = {}
    def submitted(cmd):
        assert cmd[cmd.index("get") + 1] == "values" and "--all" not in cmd
        return json.dumps(overrides[int(cmd[cmd.index("--revision") + 1])]).encode()
    monkeypatch.setattr(release_helm.subprocess, "check_output", submitted)
    calls = []
    def run(cmd, **kwargs):
        calls.append(cmd)
        if "upgrade" in cmd:
            values = json.loads(kwargs["input"])
            assert values["secrets"] == history[7]["secrets"] and values["releaseImageBindings"] == flow.image_bindings(new)
            overrides[current[0] + 1] = deepcopy(values)
            del values["secrets"]["optional"]
            values["generationPublicationReadClaim"] = ""
            values["replicas"]["newComponent"] = 0
        else:
            version = int(cmd[cmd.index("rollback") + 2])
            values = deepcopy(history[version])
            overrides[current[0] + 1] = deepcopy(overrides.get(version, {}))
        current[0] += 1
        history[current[0]] = values
    monkeypatch.setattr(release_helm.subprocess, "run", run)
    release_helm.snapshot(site, tmp_path, "r1", {}, selections)
    before = release_helm.enrolled(tmp_path, "r1", selections)
    release_helm.apply(site, before, selections, flow.image_bindings)
    release_helm.apply(site, before, selections, flow.image_bindings)
    assert len(calls) == 1
    accepted_new = {key: release_helm.record(site["releaseHelm"][0])}
    history[current[0]]["replicas"]["api"] = 3
    with pytest.raises(ValueError, match="settings changed independently"):
        release_helm.restore(site, before, selections, flow.image_bindings)
    history[current[0]]["replicas"]["api"] = 1
    release_helm.restore(site, before, selections, flow.image_bindings)
    assert len(calls) == 2 and history[current[0]] == history[7]
    release_helm.restore(site, accepted_new, {key: old}, flow.image_bindings, attempted_records=before)
    assert history[current[0]] == history[8]
    release_helm.apply(site, accepted_new, {key: old}, flow.image_bindings, restore=before)
    history[current[0]]["replicas"]["api"] = 2
    with pytest.raises(ValueError, match="settings changed independently"):
        release_helm.apply(site, before, selections, flow.image_bindings)
    assert len(calls) == 4


def test_bootstrap_reads_each_accepted_slots_original_auxiliary_revision_offline(tmp_path, monkeypatch, capsys):
    from copy import deepcopy
    from scripts.dev import manage_release_images, release_helm

    sha = digest(b"site")
    formal = flow.pin("formal", "control", sha)
    target = {"cluster": 0, "namespace": "workbench", "release": "site", "helm": ["helm"],
              "chart": "/chart", "bootstrap": True, "suspended": True}
    site = {"releaseHelm": [target], "consumers": [["kubectl"]]}
    key, = release_helm.targets(site)
    old = {"images": {"control": "old/control@" + sha}, "clusterConfiguration": {"profiles": []},
           "secrets": {"access": "original-account"}, "replicas": {"api": 0, "orchestrator": 0, "web": 1}}
    new = dict(old, images={"control": formal})
    new["releaseImageBindings"] = flow.image_bindings(new)
    history = {17: old, 19: new}
    live = [17]
    monkeypatch.setattr(release_helm, "read", lambda _, revision=None: (
        revision or live[0], deepcopy(history[revision or live[0]])))
    def manifest(cmd):
        assert cmd[:-1] == ["helm", "-n", "workbench", "get", "manifest", "site", "--revision"]
        return ("# Helm revision " + cmd[-1] + "\n").encode()
    monkeypatch.setattr(release_helm.subprocess, "check_output", manifest)
    for revision, helm_revision in (("r2", 17), ("r3", 19)):
        live[0] = helm_revision
        release_helm.snapshot(site, tmp_path, revision, {}, {key: {}})
    monkeypatch.setattr(release_helm, "read", lambda *args: pytest.fail("offline export contacted Helm"))
    monkeypatch.setattr(release_helm.subprocess, "check_output", lambda *args: pytest.fail("offline export executed Helm"))
    source = "local/control@" + sha
    state = inv.advance(None, {"revision": "r2", "images": {"control": source}}, "none", {"control": {}})
    state = inv.advance(state, {"revision": "r3", "images": {"control": source}}, "r2", {"control": {}})
    path = tmp_path / "releases.json"
    inv.write(path, state)
    def output(slot, kind):
        monkeypatch.setattr(manage_release_images.sys, "argv", ["release", "bootstrap", str(path),
                            "--consumer", key, "--slot", slot, "--format", kind])
        manage_release_images.main()
        return capsys.readouterr().out
    assert json.loads(output("current", "values")) == new
    assert output("current", "manifest") == "# Helm revision 19\n"
    assert json.loads(output("rollback", "values")) == old
    assert json.loads(output("rollback", "bindings")) == flow.image_bindings(old)
    current = inv.read(tmp_path / "helm-r3.json")
    # Revision numbers can differ between the primary and the auxiliary release.
    # Both accepted slots here use the same digest, so digest checks alone cannot detect a swap.
    inv.write(tmp_path / "helm-r3.json", inv.read(tmp_path / "helm-r2.json"))
    with pytest.raises(ValueError, match="another enrollment"):
        release_helm.bootstrap(tmp_path, state["current"], key)
    current[key]["recovery"]["manifest"] = "# different\n"
    inv.write(tmp_path / "helm-r3.json", current)
    with pytest.raises(ValueError, match="differ from"):
        release_helm.bootstrap(tmp_path, state["current"], key)


def test_primary_bootstrap_restores_the_selected_release_offline(tmp_path, monkeypatch, capsys):
    from scripts.dev import manage_release_images, release_helm

    source = "local/control@" + digest(b"control")
    site = {"helm": ["helm"], "namespace": "production", "release": "platform"}
    state = None
    records = {}
    for number in (7, 8):
        revision = f"r{number}"
        expected = "none" if state is None else state["current"]["revision"]
        state = inv.advance(state, {"revision": revision, "images": {"control": source}}, expected, {"control": {}})
        values = {"images": {"control": source}, "clusterConfiguration": {"profiles": []},
                  "secrets": {"database": "existing-db"}, "replicas": {"web": number}}
        manifest = f"# accepted primary manifest {number}\n"
        def get_manifest(cmd):
            assert cmd == ["helm", "-n", "production", "get", "manifest", "platform", "--revision", str(number)]
            return manifest.encode()
        monkeypatch.setattr(release_helm.subprocess, "check_output", get_manifest)
        row = release_helm.describe(number, values)
        row["recovery"] = release_helm.recovery_inputs(site, number, values)
        records[revision] = {"revision": revision, "primaryHelm": row}
        inv.write(tmp_path / f"observed-{revision}.json", records[revision])
    ledger = tmp_path / "releases.json"
    inv.write(ledger, state)
    monkeypatch.setattr(release_helm.subprocess, "check_output", lambda *a: pytest.fail("offline export called Helm"))
    for slot, number in (("current", 8), ("rollback", 7)):
        monkeypatch.setattr(manage_release_images.sys, "argv", [
            "release", "bootstrap", str(ledger), "--consumer", "primary", "--slot", slot, "--format", "manifest"])
        manage_release_images.main()
        assert capsys.readouterr().out == f"# accepted primary manifest {number}\n"
        restored, _ = release_helm.bootstrap(tmp_path, state[slot], "primary")
        assert restored["replicas"] == {"web": number} and restored["secrets"] == {"database": "existing-db"}
    path = tmp_path / "observed-r7.json"
    inv.write(path, records["r8"])
    with pytest.raises(ValueError, match="another release"):
        release_helm.bootstrap(tmp_path, state["rollback"], "primary")
    records["r7"]["primaryHelm"]["recovery"]["settingsValues"]["replicas"]["web"] = 42
    inv.write(path, records["r7"])
    with pytest.raises(ValueError, match="Recovery inputs differ"):
        release_helm.bootstrap(tmp_path, state["rollback"], "primary")
    inv.write(path, {"revision": "r7"})
    with pytest.raises(ValueError, match="No Helm recovery snapshot"):
        release_helm.bootstrap(tmp_path, state["rollback"], "primary")


def test_workload_bootstrap_uses_only_containers_accepted_in_the_selected_slot(tmp_path, monkeypatch, capsys):
    from scripts.dev import manage_release_images, release_workloads

    workload = "0/identity/StatefulSet/gateway"
    gateway = workload + "/containers/gateway"
    receiver = workload + "/initContainers/receiver"
    target = {"cluster": 0, "namespace": "identity", "kind": "StatefulSet", "name": "gateway", "role": "control"}
    site = {"stateDirectory": str(tmp_path), "formal": {"pull": "formal"}, "consumers": [["kubectl"]],
            "releaseWorkloads": [dict(target, group="containers", container="gateway"),
                                 dict(target, group="initContainers", container="receiver")]}
    config = tmp_path / "site.json"
    inv.write(config, site)
    sha1, sha2 = digest(b"prior"), digest(b"current")
    def plan(revision, sha):
        return {"revision": revision, "images": {"control": "sim-platform-build/control@" + sha}}
    catalog = inv.read(inv.CATALOG)
    old = inv.advance(None, plan("r2", sha1), "none", catalog)
    ledger = inv.advance(old, plan("r3", sha2), "r2", catalog)
    inv.write(tmp_path / "releases.json", ledger)
    def pin(sha):
        return flow.pin("formal", "control", sha)
    # Preparing another enrollment can append its previous template to the older snapshot.
    # Only the gateway had been observed in the older accepted release.
    inv.write(tmp_path / "observed-r2.json", {"revision": "r2", "readyPods": {gateway: ["pod-1"]}})
    inv.write(tmp_path / "workloads-r2.json", {gateway: pin(sha1), receiver: {"image": pin(sha1)}})
    inv.write(tmp_path / "observed-r3.json", {"revision": "r3", "readyPods": {gateway: ["pod-2"], receiver: ["pod-2"]}})
    inv.write(tmp_path / "workloads-r3.json", {gateway: {"image": pin(sha2)}, receiver: {"image": pin(sha2)}})
    for slot, expected in (("current", {gateway: pin(sha2), receiver: pin(sha2)}), ("rollback", {gateway: pin(sha1)})):
        monkeypatch.setattr("sys.argv", ["release", "workload-bindings", "--site", str(config), "--slot", slot, workload])
        manage_release_images.main()
        assert json.loads(capsys.readouterr().out) == expected

    inv.write(tmp_path / "workloads-r3.json", {gateway: {"image": pin(sha1)}, receiver: {"image": pin(sha2)}})
    with pytest.raises(ValueError, match="differs from its accepted role"):
        release_workloads.bootstrap(site, tmp_path, ledger["current"], workload)
    with pytest.raises(ValueError, match="No accepted workload"):
        release_workloads.bootstrap(site, tmp_path, ledger["current"], workload + "-other")


def test_historical_release_does_not_require_later_consumers(monkeypatch):
    from scripts.dev import release_helm, release_site, release_workloads

    sha = digest(b"release")
    base = {"cluster": 0, "namespace": "lab", "kind": "StatefulSet", "group": "containers",
            "container": "object", "role": "seaweedfs"}
    app = {"cluster": 0, "namespace": "lab", "helm": ["helm"], "chart": "/chart"}
    site = {"consumers": [["kubectl"]], "formal": {"pull": "formal"},
            "releaseWorkloads": [dict(base, name=name) for name in ("first-store", "second-store")],
            "releaseHelm": [dict(app, release=name) for name in ("first-app", "second-app")]}
    old_work, added_work = release_workloads.targets(site)
    old_app, added_app = release_helm.targets(site)
    state = inv.advance(None, {"revision": "r1", "images": {role: "old/" + role + "@" + sha
                        for role in ("web", "control", "seaweedfs")}}, "none",
                        {role: {} for role in ("web", "control", "seaweedfs")})
    primary = {"images": {role: flow.pin("formal", role, sha) for role in ("control", "web")},
               "clusterConfiguration": {"profiles": []}}
    obj = flow.pin("formal", "seaweedfs", sha)
    historical = dict(primary, releaseWorkloadImages={old_work: obj}, releaseHelmValues={old_app: primary})
    complete = dict(primary, releaseWorkloadImages={old_work: obj, added_work: obj},
                    releaseHelmValues={old_app: primary, added_app: primary})
    assert flow.check_values(site, state, complete) == {}
    with pytest.raises(ValueError, match="Auxiliary"):
        flow.check_values(site, state, historical)
    recorded = release_site.site_for_revision(site, historical)
    assert flow.check_values(recorded, state, historical) == {}
    assert set(release_workloads.targets(recorded)) == {old_work}
    assert set(release_helm.targets(recorded)) == {old_app}
    with pytest.raises(ValueError, match="unregistered releaseWorkloads"):
        release_site.site_for_revision(site, dict(historical, releaseWorkloadImages={"other": obj}))
    with pytest.raises(ValueError, match="unregistered releaseHelm"):
        release_site.site_for_revision(site, dict(historical, releaseHelmValues={"other": primary}))
    contacted = []
    monkeypatch.setattr(release_helm, "read", lambda target: (1, primary))
    monkeypatch.setattr(release_site, "auxiliary_models", lambda site, target, selected, live:
                        contacted.append(target["release"]))
    release_site.check_auxiliary_models(site, historical["releaseHelmValues"])
    assert contacted == ["first-app"]


def test_suspended_auxiliary_helm_keeps_model_admission_closed(monkeypatch):
    from scripts.dev import release_site

    config = {"profiles": [{"id": "offline", "image": "registry/worker@" + digest(b"w")}]}
    live = {"replicas": {"api": 0, "orchestrator": 0, "web": 1}, "clusterConfiguration": config, "clusterConfigMap": "frozen"}
    target = {"cluster": 0, "namespace": "lab", "release": "inactive", "suspended": True}
    monkeypatch.setattr(release_site, "command_json", lambda _: {"metadata": {"uid": "map"}, "data": {"cluster.json": json.dumps(config)}})
    result = release_site.auxiliary_models({"consumers": [["kubectl"]]}, target, live, live)
    assert result == ({"suspended": True}, "map")
    live["replicas"]["api"] = 1
    with pytest.raises(ValueError, match="Suspended model service"):
        release_site.auxiliary_models({"consumers": [["kubectl"]]}, target, live, live)


def prepared_journal(directory, proposal, values):
    overlay = flow.image_overlay(values)
    revision = proposal["current"]["revision"]
    fingerprint = flow.bindings_digest(revision, overlay)
    journal = {**proposal, "preparedBindingsDigest": fingerprint}
    inv.write(directory / "pending.json", journal)
    inv.write(directory / "prepared-image-values.json", overlay)
    return journal


def test_prepare_and_confirm_bind_each_profile_across_retries(tmp_path, monkeypatch):
    from copy import deepcopy

    cat = {"worker-a": {}, "worker-b": {}}
    images = {role: "old/" + role + "@" + digest(role.encode()) for role in cat}
    first = inv.advance(None, {"revision": "r1", "images": images}, "none", cat)
    current = inv.advance(first, {"revision": "r2", "images": images}, "r1", cat)
    plan, values = tmp_path / "plan", tmp_path / "values"
    inv.write(tmp_path / "releases.json", current)
    inv.write(plan, {"revision": "r3", "images": flow.records(current)})
    profiles = [{"id": "worker-" + key, "image": flow.pin("formal", role, sha)}
                for key, (role, sha) in zip(("1", "2"), flow.records(current).items())]
    before = {"images": {}, "clusterConfiguration": {"profiles": profiles}}
    after = deepcopy(before)
    a, b = after["clusterConfiguration"]["profiles"]
    a["image"], b["image"] = b["image"], a["image"]
    old_pin = flow.bindings_digest("r3", flow.image_overlay(before))
    new_pin = flow.bindings_digest("r3", flow.image_overlay(after))
    assert old_pin != new_pin
    assert old_pin == flow.bindings_digest("r3", flow.image_overlay(
        {"images": {}, "clusterConfiguration": {"profiles": profiles[::-1]}}))
    assert old_pin != flow.bindings_digest("r4", flow.image_overlay(before))

    site = {"stateDirectory": str(tmp_path), "candidate": {"url": "http://localhost:1", "pull": "candidate"},
            "formal": {"url": "http://localhost:2", "pull": "formal"}}
    for item in (before, after):
        assert flow.check_values(site, current, item) == {}
    copies = []
    monkeypatch.setattr(flow, "verify_models", lambda *args: {})
    monkeypatch.setattr(Registry, "manifest", lambda self, repo, tag, *, missing: None)
    monkeypatch.setattr(Registry, "copy", lambda self, *args: copies.append(args))
    live = {"readyPods": {}, "legacyBindings": {}, "imageBindingsDigest": new_pin}
    monkeypatch.setattr(flow, "live_readback", lambda *args, **kwargs: live)
    args = Namespace(command="prepare", revision="r3", expected="r2", plan=plan, values=values)
    inv.write(values, before)
    flow.operate(args, cat, site)
    saved = inv.read(tmp_path / "pending.json")
    assert saved["preparedBindingsDigest"] == old_pin
    assert len(copies) == 2
    inv.write(values, after)
    with pytest.raises(ValueError, match="Different image bindings"):
        flow.operate(args, cat, site)
    assert len(copies) == 2
    assert inv.read(tmp_path / "pending.json") == saved

    args.command = "confirm"
    with pytest.raises(ValueError, match="Deployed image bindings"):
        flow.operate(args, cat, site)
    prepared = tmp_path / "prepared-image-values.json"
    inv.write(prepared, flow.image_overlay(after))
    with pytest.raises(ValueError, match="changed"):
        flow.operate(args, cat, site)
    prepared.unlink()
    with pytest.raises(ValueError, match="Missing prepared"):
        flow.operate(args, cat, site)
    assert inv.read(tmp_path / "pending.json") == saved
    assert inv.read(tmp_path / "releases.json") == current
    assert not (tmp_path / "last-promoted.json").exists()
    assert not (tmp_path / "observed-r3.json").exists()
    args.command = "prepare"
    inv.write(values, before)
    flow.operate(args, cat, site)
    live["imageBindingsDigest"] = old_pin
    args.command = "confirm"
    flow.operate(args, cat, site)
    assert inv.read(tmp_path / "observed-r3.json")["imageBindingsDigest"] == old_pin
    state = inv.read(tmp_path / "releases.json")
    assert state["current"]["revision"] == "r3" and state["rollback"] == current["current"]
    inv.validate(state, cat)
    with pytest.raises(ValueError, match="previously observed"):
        flow.operate(args, cat, site, requested_bindings=new_pin)
    live["imageBindingsDigest"] = new_pin
    with pytest.raises(ValueError, match="previously observed"):
        flow.operate(args, cat, site)
    assert inv.read(tmp_path / "releases.json") == state


def test_binding_fingerprint_includes_managed_consumers_but_not_primary_secrets():
    base = {"images": {}, "clusterConfiguration": {"profiles": []}}
    worker = {"id": "render", "image": "formal/sim-platform/gpu@" + digest(b"worker")}
    side = {"images": {}, "clusterConfiguration": {"profiles": [worker]}}
    external = {"0/lab/Deployment/data/containers/file": worker["image"]}
    values = {**base, "releaseHelmValues": {"0/lab/batch": side}, "releaseWorkloadImages": external}
    expected = flow.bindings_digest("r3", flow.image_overlay(values))
    assert expected == flow.bindings_digest("r3", flow.image_overlay({**values, "secrets": {"auth": "rotated"}}))
    for field in ("releaseHelmValues", "releaseWorkloadImages"):
        assert expected != flow.bindings_digest("r3", flow.image_overlay({**values, field: {}}))
    worker["id"] = "other"
    assert expected != flow.bindings_digest("r3", flow.image_overlay(values))


@pytest.mark.parametrize("command", ["enroll", "prepare", "promote", "confirm", "withdraw", "rollback", "sweep"])
def test_release_requires_manifest_reader_before_site_changes(command, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "yaml", None)
    monkeypatch.setattr(flow.site_promotion, "select", lambda *_: pytest.fail("site was consulted"))
    with pytest.raises(ValueError, match="PyYAML"):
        flow.run(Namespace(command=command), {})


def _rollout_fixture(values, digests):
    """Mimic the chart controllers, including a second non-controller sidecar."""
    from copy import deepcopy

    deployments, pods, owners = {}, {}, {}
    for component, count in values["replicas"].items():
        web = component == "web"
        role = "web" if web else "control"
        key = "checksum/web-config" if web else "checksum/cluster-config"
        annotation = {key: ("a" if web else "b") * 64}
        volume, config_map, path = (("proxy", "pilot-web-proxy", "/etc/sim-platform/web") if web
                                    else ("config", values["clusterConfigMap"], "/etc/sim-platform"))
        container = {"name": component, "image": values["images"][role],
                     "volumeMounts": [{"name": volume, "mountPath": path, "readOnly": True}]}
        if not web:
            container["env"] = [{"name": "SIM_PLATFORM_CLUSTER_CONFIG", "value": path + "/cluster.json"}]
        spec = {"containers": [container, {"name": "sidecar", "image": values["images"][role]}],
                "volumes": [{"name": volume, "configMap": {"name": config_map}}]}
        template = {"metadata": {"annotations": annotation}, "spec": spec}
        deployments[component] = {
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": "pilot-" + component, "uid": component, "generation": 3},
            "spec": {"replicas": count, "selector": {"matchLabels": {"role": component}}, "template": template},
            "status": {"observedGeneration": 3, "readyReplicas": count, "updatedReplicas": count}}
        owner = component + "-rs"
        owners[component] = {"metadata": {"uid": owner, "ownerReferences": [{"uid": component, "controller": True}]}}
        pods[component] = [{
            "metadata": {"uid": component + "-" + str(i), "ownerReferences": [{"uid": owner, "controller": True}],
                         "annotations": dict(annotation)},
            "spec": deepcopy(spec),
            "status": {"phase": "Running", "containerStatuses": [
                {"name": name, "ready": True, "imageID": "docker-pullable://formal@" + digests[role]}
                for name in (component, "sidecar")]}} for i in range(count)]
    return deployments, owners, pods


def test_confirm_checks_real_readback_even_if_helm_and_configmap_agree(tmp_path, monkeypatch):
    from copy import deepcopy
    from scripts.dev import release_site

    roles = ("web", "control", "sim", "policy")
    catalog = {role: {} for role in roles}
    images = {r: "old/" + r + "@" + digest(r.encode()) for r in roles}
    current = inv.advance(None, {"revision": "r1", "images": images}, "none", catalog)
    target = inv.advance(current, {"revision": "r2", "images": images}, "r1", catalog)
    expected = flow.records(target)
    pins = {key: flow.pin("formal", key, sha) for key, sha in expected.items()}
    site = {"stateDirectory": str(tmp_path), "candidate": {"url": "http://localhost:1", "pull": "candidate"},
            "formal": {"url": "http://localhost:2", "pull": "formal"}, "helm": ["helm"],
            "kubectl": ["kubectl"], "namespace": "test", "release": "pilot"}
    profile = {"id": "pair", "image": pins["sim"], "topology": {"policy_image": pins["policy"]}}
    values = {"images": {k: pins[k] for k in ("control", "web")}, "clusterConfigMap": "cluster",
              "clusterConfiguration": {"profiles": [profile]}}
    values["replicas"] = {"api": 1, "web": 1, "orchestrator": 2}
    deployments, owners, pods = _rollout_fixture(values, expected)
    proxy_data = {"api.location": "proxy_pass http://pilot-api"}
    rendered = "\n---\n".join(json.dumps(doc) for doc in [
        *deployments.values(), {"kind": "ConfigMap", "metadata": {"name": "pilot-web-proxy"}, "data": proxy_data}])
    inv.write(tmp_path / "releases.json", current)
    journal = prepared_journal(tmp_path, target, values)
    live = deepcopy(values)
    live_pair = live["clusterConfiguration"]["profiles"][0]
    live_pair.update(image=pins["policy"], topology={"policy_image": pins["sim"]})

    def response(command):
        if "status" in command:
            return {"version": 2, "info": {"status": "deployed"}}
        if "deployment" in command:
            return deployments[command[command.index("deployment") + 1].removeprefix("pilot-")]
        if "-l" in command:
            component = command[command.index("-l") + 1].removeprefix("role=")
            return {"items": pods[component] if "pods" in command else [owners[component]]}
        if "configmap" in command:
            if "pilot-web-proxy" in command:
                return {"data": proxy_data}
            return {"metadata": {"uid": "uid"}, "data": {"cluster.json": json.dumps(live["clusterConfiguration"])}}
        assert "values" in command
        return {**live, **flow.image_overlay(live)}

    monkeypatch.setattr(release_site, "command_json", response)
    monkeypatch.setattr(release_site, "verify_models", lambda *_: {"protectedModels": []})
    def recovery(target, version, observed):
        assert target["release"] == "pilot" and version == 2
        return {"manifest": rendered}

    monkeypatch.setattr(release_site.release_helm, "recovery_inputs", recovery)
    monkeypatch.setattr(Registry, "manifest", lambda _, repo, tag: (expected[repo.split("/")[1]], None, b"{}"))
    monkeypatch.setattr(Registry, "closure", lambda _, repo, sha: [sha])
    args = Namespace(command="confirm", revision="r2")
    with pytest.raises(ValueError, match="Deployed image bindings"):
        flow.operate(args, catalog, site)
    assert inv.read(tmp_path / "pending.json") == journal
    assert inv.read(tmp_path / "releases.json") == current
    live = values
    # A worker-only release preserves the controller image. An old, otherwise
    # ready controller would continue to assign the previous worker digest.
    for fault in ("old-pod", "stale-template", "wrong-mount", "masked-config", "wrong-variable",
                  "wrong-container", "short-rollout", "old-web", "old-api"):
        deployments, owners, pods = _rollout_fixture(values, expected)
        template = deployments["orchestrator"]["spec"]["template"]
        pod = pods["orchestrator"][0]
        container = pod["spec"]["containers"][0]
        if fault == "old-pod":
            pod["metadata"]["annotations"]["checksum/cluster-config"] = "c" * 64
        elif fault == "stale-template":
            template["metadata"]["annotations"]["checksum/cluster-config"] = "d" * 64
            for item in pods["orchestrator"]:
                item["metadata"]["annotations"] = template["metadata"]["annotations"]
        elif fault == "wrong-mount":
            pod["spec"]["volumes"][0]["configMap"]["name"] = "old-config"
        elif fault == "masked-config":
            container["volumeMounts"][0]["subPath"] = "wrong"
        elif fault == "wrong-variable":
            container["env"][0]["value"] = "/tmp/old.json"
        elif fault == "wrong-container":
            template["spec"]["containers"][0]["image"] = pins["web"]
            container["image"] = pins["web"]
        elif fault == "short-rollout":
            deployments["orchestrator"]["spec"]["replicas"] = 1
            deployments["orchestrator"]["status"].update(readyReplicas=1, updatedReplicas=1)
            pods["orchestrator"].pop()
        elif fault == "old-web":
            pods["web"][0]["metadata"]["annotations"] = {}
        else:
            pods["api"][0]["metadata"]["annotations"] = {}
        with pytest.raises(ValueError, match="configuration|Rollout incomplete|intended digest|Ready Pods"):
            flow.operate(args, catalog, site)
        assert inv.read(tmp_path / "pending.json") == journal
        assert inv.read(tmp_path / "releases.json") == current

    deployments, owners, pods = _rollout_fixture(values, expected)
    flow.operate(args, catalog, site)
    assert inv.read(tmp_path / "releases.json") == target


def test_failed_online_confirmation_keeps_both_slots_and_pending_journal(tmp_path, monkeypatch):
    from types import SimpleNamespace

    sha = digest(b"layer")
    cat = {"web": {}}
    first = inv.advance(None, {"revision": "r1", "images": {"web": "old/web@" + sha}}, "none", cat)
    second = inv.advance(first, {"revision": "r2", "images": {"web": "old/web@" + sha}}, "r1", cat)
    proposed = inv.advance(second, {"revision": "r3", "images": {"web": "old/web@" + sha}}, "r2", cat)
    site = {"stateDirectory": str(tmp_path), "candidate": {"url": "http://localhost:1", "pull": "candidate"},
            "formal": {"url": "http://localhost:2", "pull": "formal"}}
    inv.write(tmp_path / "releases.json", second)
    values = {"images": {"web": flow.pin("formal", "web", sha)}, "clusterConfiguration": {"profiles": []}}
    journal = prepared_journal(tmp_path, proposed, values)
    def unavailable(*args, **kwargs):
        raise ValueError("Pods not ready")
    monkeypatch.setattr(flow, "live_readback", unavailable)
    args = SimpleNamespace(command="confirm", revision="r3")
    with pytest.raises(ValueError, match="not ready"):
        flow.operate(args, cat, site)
    assert inv.read(tmp_path / "releases.json") == second
    assert inv.read(tmp_path / "pending.json") == journal
    monkeypatch.setattr(flow, "live_readback", lambda *args, **kwargs: {"readyPods": {"web": ["uid"]},
        "legacyBindings": {}, "imageBindingsDigest": journal["preparedBindingsDigest"]})
    flow.operate(args, cat, site)
    assert inv.read(tmp_path / "releases.json") == proposed
    assert not (tmp_path / "pending.json").exists()


@pytest.fixture
def server(tmp_path):
    binary = os.environ.get("DISTRIBUTION_BIN") or shutil.which("docker-registry")
    if not binary:
        pytest.skip("Set DISTRIBUTION_BIN to exercise independent Distribution stores")
    children = []
    def start(store):
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        endpoint = f"127.0.0.1:{port}"
        config = tmp_path / f"registry-{port}.json"
        config.write_text(json.dumps({"version": "0.1", "http": {"addr": endpoint},
                                     "storage": {"filesystem": {"rootdirectory": str(store)}, "delete": {"enabled": True}}}))
        proc = subprocess.Popen([binary, "serve", str(config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        children.append(proc)
        registry = Registry("http://" + endpoint)
        for _ in range(80):
            try:
                registry.request("GET", "/v2/")
                return registry
            except OSError:
                if proc.poll() is not None:
                    pytest.fail("Disposable registry exited")
                time.sleep(.05)
        pytest.fail("Registry did not start")
    yield start
    for proc in children:
        proc.terminate()
        proc.wait(timeout=10)


def test_two_store_copy_and_restore_after_source_removal(tmp_path, server):
    candidate, formal = server(tmp_path / "candidate"), server(tmp_path / "formal")
    source, target = "sim-platform-build/web", "sim-platform/web"
    config = b'{"architecture":"amd64","os":"linux"}'
    _, headers, _ = candidate.request("POST", f"/v2/{source}/blobs/uploads/", b"")
    where = urlsplit(headers["Location"])
    candidate.request("PUT", where.path + "?" + where.query + "&digest=" + digest(config), config, "application/octet-stream")
    raw = json.dumps({"schemaVersion": 2, "mediaType": MANIFEST[0], "layers": [], "config": {
        "mediaType": "application/vnd.oci.image.config.v1+json", "digest": digest(config), "size": len(config)}}).encode()
    candidate.request("PUT", f"/v2/{source}/manifests/{digest(raw)}", raw, MANIFEST[0])
    index = json.dumps({"schemaVersion": 2, "mediaType": INDEX[0], "manifests": [
        {"mediaType": MANIFEST[0], "digest": digest(raw), "size": len(raw)}]}).encode()
    candidate.request("PUT", f"/v2/{source}/manifests/candidate", index, INDEX[0])
    formal.copy(source, digest(index), target, "r3", origin=candidate)
    formal.copy(source, digest(index), target, "r3", origin=candidate)
    assert formal.tags(source) == set() and candidate.tags(target) == set()
    assert formal.closure(target, "r3") == {digest(index), digest(raw)}
    pool, inventory = tmp_path / "backup", tmp_path / "point.json"
    receipt = archive.capture(tmp_path / "formal", pool, inventory)
    assert receipt["blobs"] == 3
    candidate.retire(source, digest(index))
    formal.retire(target, digest(index))
    recovery = tmp_path / "restored"
    archive.restore(pool, inventory, recovery, [target + "@" + digest(index)])
    restored = server(recovery)
    assert restored.manifest(target, "r3")[2] == index
    assert restored.request("GET", f"/v2/{target}/blobs/{digest(config)}")[2] == config
    archive.blob_path(pool / "blobs", digest(config)).write_bytes(b"broken")
    with pytest.raises(ValueError, match="Corrupt"):
        archive.restore(pool, inventory, tmp_path / "broken")
    assert not (tmp_path / "broken").exists()


def test_stage_archived_receiver_preserves_its_manifest_and_source(tmp_path, server, monkeypatch):
    original, candidate = server(tmp_path / "historical"), server(tmp_path / "candidate")
    recipe = inv.read(inv.CATALOG)["oidc-recovery"].copy()
    if fixture := os.environ.get("SIM_PLATFORM_TEST_ARCHIVE_RECIPE"):
        # The isolated checkout has no parent commits. The outer runner reads just this
        # blob at the original revision. Production receipt checks still hash its bytes.
        def archived(commit, path):
            assert (commit, path) == (recipe["recipeRevision"], recipe["dockerfile"])
            return Path(fixture).read_bytes()

        monkeypatch.setattr(flow, "committed_file", archived)
    repo = recipe["archive"]
    config = json.dumps({"config": {"Labels": {"org.opencontainers.image.revision": recipe["sourceRevision"]}}}).encode()
    _, headers, _ = original.request("POST", f"/v2/{repo}/blobs/uploads/", b"")
    upload = urlsplit(headers["Location"])
    original.request("PUT", upload.path + "?" + upload.query + "&digest=" + digest(config), config, "application/octet-stream")
    manifest = json.dumps({"schemaVersion": 2, "mediaType": MANIFEST[0],
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                                      "digest": digest(config), "size": len(config)}, "layers": []}).encode()
    original.request("PUT", f"/v2/{repo}/manifests/original", manifest, MANIFEST[0])
    recipe["digest"] = digest(manifest)
    catalog = {"oidc-recovery": recipe}
    site = {"candidate": {"url": candidate.url, "pull": "candidate"}}
    receipt = {"role": "oidc-recovery", "archive": repo + "@" + digest(manifest), "manifest_digest": digest(manifest)}
    with pytest.raises(ValueError, match="registered Dockerfile"):
        flow.check_receipt(receipt, {"oidc-recovery": {**recipe, "dockerfileSha256": "0" * 64}})
    with pytest.raises(ValueError, match="restored loopback"):
        flow.stage(site, receipt, catalog)
    with pytest.raises(ValueError, match="recorded build revision"):
        flow.stage(site, receipt, {"oidc-recovery": {**recipe, "sourceRevision": "0" * 40}}, archive_registry=original.url)
    ref = flow.stage(site, receipt, catalog, archive_registry=original.url)
    assert ref == flow.stage(site, receipt, catalog)
    assert candidate.manifest("sim-platform-build/oidc-recovery", flow.candidate_tag(receipt))[2] == manifest
    with pytest.raises(ValueError, match="Unregistered archived source"):
        flow.check_receipt({**receipt, "local_tag": "another/build:test"}, catalog)


def test_models_bound_to_old_paths_require_a_qualified_replacement_profile():
    from types import SimpleNamespace
    from scripts.dev.check_release_model_bindings import check

    def profile(sha, image):
        return SimpleNamespace(sha256=sha, image=image, handlers=["service.model_qualification"])
    old = profile("old-hash", "legacy/repo@" + digest(b"x"))
    new = profile("new-hash", "formal/repo@" + digest(b"x"))
    start = SimpleNamespace(profiles={"gpu": old}, routes={"evaluation": "gpu"})
    end = SimpleNamespace(profiles={"gpu": new}, routes={"evaluation": "gpu"})
    bound = [("saved-model", "READY", "gpu", old.sha256, old.image)]
    with pytest.raises(ValueError, match="saved-model"):
        check(start, end, bound)
    end = SimpleNamespace(profiles={"gpu": old, "gpu-new": new}, routes={"evaluation": "gpu-new"})
    with pytest.raises(ValueError, match="READY model"):
        check(start, end, bound)
    bound.append(("new-model", "READY", "gpu-new", new.sha256, new.image))
    assert check(start, end, bound) == 1


def test_registered_id_switches_to_verified_release_and_back_to_its_original_proof():
    from types import SimpleNamespace
    from scripts.dev.check_release_model_bindings import check

    old, new = (SimpleNamespace(id="gpu", sha256=h, image=ref, handlers=["service.model_qualification"])
                for h, ref in (("old", "legacy/repo@" + digest(b"x")), ("qualified", "formal/role@" + digest(b"x"))))
    start = SimpleNamespace(profiles={"gpu": old}, routes={"evaluation": "gpu"})
    end = SimpleNamespace(profiles={"gpu": new}, routes={"evaluation": "gpu"},
                          release_model_qualifications={"saved": {"profile_id": "gpu"}})
    rows = [("saved", "READY", "gpu", old.sha256, old.image)]
    with pytest.raises(ValueError, match="sealed qualification"):
        check(start, end, rows)
    assert check(start, end, rows, {"saved": (new.id, new.sha256, new.image)}) == 1
    assert check(end, start, rows) == 1


def test_upstream_import_requires_the_catalog_digest():
    catalog = inv.read(inv.CATALOG)
    role = "postgres"
    recipe = catalog[role]
    sha = recipe["digest"]
    upstream = recipe["upstream"]
    assert flow.check_receipt({"role": role, "manifest_digest": sha, "upstream": upstream + "@" + sha}, catalog) == (role, sha, None)
    wrong = digest(b"another upstream release")
    with pytest.raises(ValueError, match="Unregistered upstream"):
        flow.check_receipt({"role": role, "manifest_digest": wrong, "upstream": upstream + "@" + wrong}, catalog)


def test_planned_stage_checks_revision_and_exact_digest_before_transfer(tmp_path, monkeypatch):
    sha = digest(b"scheduled")
    receipt, plan = tmp_path / "receipt.json", tmp_path / "plan.json"
    inv.write(receipt, {"role": "web", "manifest_digest": sha})
    inv.write(tmp_path / "releases.json", {"current": {"revision": "r42"}})
    site = {"stateDirectory": str(tmp_path), "candidate": {"url": "http://c", "pull": "c"},
            "formal": {"url": "http://f", "pull": "f"}}
    monkeypatch.setattr(flow, "stage", lambda *a, **kw: pytest.fail("invalid plan reached the registry"))
    for revision, images in (("latest", {"web": sha}), ("r42", {"web": sha}), ("r41", {"web": sha}),
                             ("r43", {"other": sha}), ("r43", {"web": digest(b"different")})):
        inv.write(plan, {"revision": revision, "images": images})
        with pytest.raises(ValueError):
            flow.operate(Namespace(command="stage", receipt=receipt, for_plan=plan), {}, site)


def test_future_candidates_survive_post_promotion_sweep_until_used_or_abandoned(tmp_path, server, monkeypatch):
    candidate, formal = server(tmp_path / "builds"), server(tmp_path / "releases")
    ledger, state = tmp_path / "ledger", tmp_path / "state"
    state.mkdir()
    site = {"formal": {"url": formal.url, "pull": "formal"}, "candidate": {"url": candidate.url, "pull": "candidate"},
            "stateDirectory": str(state), "candidateDirectory": str(ledger), "candidateRetentionDays": 7,
            "consumers": [["kubectl"]], "helm": ["helm"], "namespace": "test", "release": "app"}
    site_file = tmp_path / "site.json"
    inv.write(site_file, site)
    catalog, shas = {}, {}
    live = []
    monkeypatch.setattr(flow, "collect", lambda *args: live)
    monkeypatch.setattr(flow, "frozen_task_holds", lambda *args: set())
    monkeypatch.setattr(flow, "live_readback", lambda *args, **kwargs: {
        "legacyBindings": {}, "imageBindingsDigest": journal["preparedBindingsDigest"]})
    host_holds = []
    def sync(*args, candidate_holds, **kwargs):
        host_holds.append(candidate_holds)
        return set()
    monkeypatch.setattr(flow, "sync_host", sync)
    def run(command, **args):
        flow.run(Namespace(command=command, site=site_file, **({"in_use": None, "completed_build": []} | args)), catalog)

    def staged(role):
        return ledger / role / (shas[role][7:] + ".json")

    def assert_present(role, present):
        repo = "sim-platform-build/" + role
        assert (candidate.manifest(repo, shas[role], missing=True) is not None) == present
        assert staged(role).exists() == present
        assert flow.proof_path(state, role, shas[role]).exists() == present

    for role in ("control", "worker", "web", "cancelled", "unplanned", "superseded"):
        repo = "sim-platform-build/" + role
        config = json.dumps({"architecture": "amd64", "os": "linux", "config": {"Labels": {"role": role}}}).encode()
        _, headers, _ = candidate.request("POST", f"/v2/{repo}/blobs/uploads/", b"")
        upload = urlsplit(headers["Location"])
        candidate.request("PUT", upload.path + "?" + upload.query + "&digest=" + digest(config), config, "application/octet-stream")
        manifest = json.dumps({"schemaVersion": 2, "mediaType": MANIFEST[0], "layers": [], "config": {
            "mediaType": "application/vnd.oci.image.config.v1+json", "digest": digest(config), "size": len(config)}}).encode()
        sha = shas[role] = digest(manifest)
        catalog[role] = {"upstream": "example.invalid/" + role, "digest": sha}
        receipt = {"role": role, "upstream": catalog[role]["upstream"] + "@" + sha, "manifest_digest": sha}
        candidate.request("PUT", f"/v2/{repo}/manifests/{flow.candidate_tag(receipt)}", manifest, MANIFEST[0])
        inv.write(tmp_path / role, receipt)
        run("stage", receipt=tmp_path / role)
        proof = flow.proof_path(state, role, sha)
        proof.parent.mkdir(parents=True)
        inv.write(proof, {"role": role, "digest": sha})
        if role != "superseded":
            inv.write(staged(role), {"receipt": receipt, "staged": time.time() - 8 * 86400})

    control = {"control": "sim-platform-build/control@" + shas["control"]}
    formal.copy("sim-platform-build/control", shas["control"], "sim-platform/control", "r42", origin=candidate)
    r42 = inv.advance(None, {"revision": "r42", "images": control}, "none", catalog)
    r43 = inv.advance(r42, {"revision": "r43", "images": control}, "r42", catalog)
    inv.write(state / "releases.json", r42)
    selected = {"images": {"control": flow.pin("formal", "control", shas["control"])},
                "clusterConfiguration": {"profiles": []}}
    journal = prepared_journal(state, r43, selected)
    for role, rev in (("worker", "r44"), ("superseded", "r44"), ("web", "r45"), ("cancelled", "r45")):
        plan = tmp_path / "future-plan"
        inv.write(plan, {"revision": rev, "images": {role: shas[role]}})
        previous = inv.read(staged(role))
        for extra in ({"for_plan": plan}, {"for_plan": plan}, {}):
            run("stage", receipt=tmp_path / role, **extra)
            assert inv.read(staged(role)) == {**previous, "plannedRevision": rev}

    run("sweep")
    assert_present("unplanned", True)
    run("discard", completed_build=[tmp_path / "control"])
    assert_present("control", True)  # Still required by the pending release.
    run("confirm", revision="r43")
    plan, values = tmp_path / "accepted-plan", tmp_path / "values"
    inv.write(plan, {"revision": "r43", "images": {"control": shas["control"]}})
    inv.write(values, selected)
    run("promote", plan=plan, values=values, expected="r42", completed_build=[tmp_path / "worker"])
    assert_present("unplanned", False)
    assert_present("control", False)
    for role in ("worker", "web", "cancelled", "superseded"):
        assert_present(role, True)
    assert host_holds[-1] == {shas[r] for r in ("worker", "web", "cancelled", "superseded")}
    live.append("sim-platform-build/cancelled@" + shas["cancelled"])
    run("discard", completed_build=[tmp_path / "cancelled"])
    assert_present("cancelled", True)
    live.clear()
    run("discard", completed_build=[tmp_path / "cancelled"])
    assert_present("cancelled", False)

    formal.copy("sim-platform-build/worker", shas["worker"], "sim-platform/worker", "r44", origin=candidate)
    accepted = control | {"worker": "sim-platform-build/worker@" + shas["worker"]}
    selected["clusterConfiguration"]["profiles"].append(
        {"id": "worker", "image": flow.pin("formal", "worker", shas["worker"])})
    journal = prepared_journal(state, inv.advance(r43, {"revision": "r44", "images": accepted}, "r43", catalog), selected)
    run("confirm", revision="r44")
    run("sweep")
    assert_present("worker", False)
    assert_present("superseded", False)  # The target passed even though the candidate was less than seven days old.
    assert_present("web", True)
    assert formal.manifest("sim-platform/worker", "r44")[0] == shas["worker"]
    assert formal.tags("sim-platform/control") == {"r42"} and not formal.tags("sim-platform/web")


def test_unregistered_candidates_get_a_grace_period_and_active_holds(tmp_path):
    repo = "workstation/stray"
    sha = digest(b"stray build")
    class Stray:
        def repositories(self):
            return {repo}
        def tags(self, name):
            return {"manual"} if self.alive else set()
        def manifest(self, name, ref, missing=False):
            return (sha, None, None) if self.alive else None
        def closure(self, name, ref):
            return {sha}
        def retirement_order(self, name, ref):
            return [sha]
        def retire(self, name, ref):
            assert (name, ref) == (repo, sha)
            self.alive = False
    reg = Stray()
    reg.alive = True
    flow.sweep_unregistered(reg, tmp_path, set(), cutoff=1, now=10)
    flow.sweep_unregistered(reg, tmp_path, {(repo, sha)}, cutoff=11, now=20)
    assert reg.alive
    flow.sweep_unregistered(reg, tmp_path, set(), cutoff=12, now=21)
    assert not reg.alive
    assert inv.read(tmp_path / "unregistered.json") == {}


def test_compaction_waits_for_prepared_release_or_recent_upload(tmp_path):
    from scripts.dev.release_gc import compact

    directory = tmp_path / "state"
    directory.mkdir()
    (directory / "releases.json").write_text("{}")
    (directory / "pending.json").touch()
    compact({}, directory, {"formal": object()})
    (directory / "pending.json").unlink()
    store = tmp_path / "store"
    upload = store / "docker/registry/v2/repositories/sim-platform/web/_uploads/build/data"
    upload.parent.mkdir(parents=True)
    upload.touch()
    reg = Registry("http://localhost:5000")
    config = {"http": {"addr": "localhost:5000"}, "storage": {"filesystem": {"rootdirectory": str(store)}}}
    (tmp_path / "registry-formal-writer.json").write_text(json.dumps(config))
    compact({"registryConfigDirectory": str(tmp_path)}, directory, {"formal": reg})
    assert not (directory / "last-gc-formal").exists()


def test_helm_recovery_preserves_the_two_accepted_releases(tmp_path, monkeypatch):
    from types import SimpleNamespace

    cat = {"web": {}}
    def plan(revision, version):
        return {"revision": revision, "images": {"web": "old/web@" + digest(version)}}
    one = inv.advance(None, plan("r1", b"one"), "none", cat)
    two = inv.advance(one, plan("r2", b"two"), "r1", cat)
    pending = inv.advance(two, plan("r3", b"three"), "r2", cat)
    site = {"stateDirectory": str(tmp_path), "helm": ["helm"], "namespace": "work", "release": "project", "timeout": "1m",
            "candidate": {"url": "http://localhost:1", "pull": "candidate"}, "formal": {"url": "http://localhost:2", "pull": "formal"}}
    inv.write(tmp_path / "releases.json", two)
    inv.write(tmp_path / "pending.json", pending)
    inv.write(tmp_path / "bindings-r1.json", {})
    current_rev = [4]
    saved = {k: {"images": {"web": v}, "clusterConfiguration": {"profiles": []}}
             for k, v in (("1", "first"), ("2", "second"), ("4", "unexpected"))}
    def helm(command):
        if "status" in command:
            return {"version": current_rev[0], "info": {"status": "deployed"}}
        return saved[command[command.index("--revision") + 1]]
    monkeypatch.setattr(flow, "command_json", helm)
    def readback(site, state, *args, values_fingerprint=None, rollback_baseline=None):
        revision = state["current"]["revision"]
        config = saved[revision[1:]]
        if revision == "r5":
            assert rollback_baseline == saved["4"]["clusterConfiguration"]
        if values_fingerprint is not None:
            assert values_fingerprint == flow.plan_image_release.fingerprint(config)
        return {"legacyBindings": {}, "imageBindingsDigest": flow.bindings_digest(revision, flow.image_overlay(config))}
    monkeypatch.setattr(flow, "live_readback", readback)
    withdraw = SimpleNamespace(command="withdraw", revision="r3")
    with pytest.raises(ValueError, match="last accepted Helm values"):
        flow.operate(withdraw, cat, site)
    assert inv.read(tmp_path / "releases.json") == two and (tmp_path / "pending.json").exists()
    saved["4"] = saved["2"]
    flow.operate(withdraw, cat, site)
    recovered = inv.read(tmp_path / "releases.json")
    assert recovered == {"current": {**two["current"], "revision": "r4"}, "rollback": one["current"]}
    assert not (tmp_path / "pending.json").exists()
    monkeypatch.setattr(flow, "check_values", lambda *a: {})
    monkeypatch.setattr(flow, "verify_models", lambda *a: {})
    tags = inv.desired(recovered)
    monkeypatch.setattr(Registry, "manifest", lambda self, repo, tag: (tags[repo][tag][1], None, None))
    def interrupted(command, check):
        raise KeyboardInterrupt
    monkeypatch.setattr(subprocess, "run", interrupted)
    with pytest.raises(KeyboardInterrupt):
        flow.operate(SimpleNamespace(command="rollback", expected="r4"), cat, site)
    assert inv.read(tmp_path / "pending.json")["rollbackTarget"] == "r1"
    assert inv.read(tmp_path / "delivery.json")["action"] == "rollback"
    saved["1"]["images"]["web"] = "changed"
    with pytest.raises(ValueError, match="Rollback image bindings"):
        flow.operate(SimpleNamespace(command="rollback", expected="r4"), cat, site)
    saved["1"]["images"]["web"] = "first"
    flow.operate(SimpleNamespace(command="withdraw", revision="r5"), cat, site)
    assert inv.read(tmp_path / "delivery.json")["action"] == "withdraw"
    assert inv.read(tmp_path / "releases.json") == recovered and not (tmp_path / "pending.json").exists()
    def rollback(command, check):
        assert "rollback" in command and command[command.index("rollback") + 2] == "1"
        current_rev[0] = 5
        saved["5"] = saved["1"]
    monkeypatch.setattr(subprocess, "run", rollback)
    monkeypatch.setattr(flow, "live_readback", lambda *a, **kw: {"imageBindingsDigest": "changed"})
    with pytest.raises(ValueError, match="Rollback did not restore"):
        flow.operate(SimpleNamespace(command="rollback", expected="r4"), cat, site)
    assert inv.read(tmp_path / "releases.json") == recovered
    assert inv.read(tmp_path / "pending.json")["rollbackTarget"] == "r1"
    monkeypatch.setattr(flow, "live_readback", readback)
    flow.operate(SimpleNamespace(command="rollback", expected="r4"), cat, site)
    assert inv.read(tmp_path / "releases.json") == {"current": {**one["current"], "revision": "r5"}, "rollback": recovered["current"]}
    assert inv.read(tmp_path / "delivery.json")["action"] == "rollback"


def test_compose_service_snapshots_and_restores_the_host_recovery_image(tmp_path, monkeypatch):
    from scripts.dev import release_compose, release_workloads

    file = tmp_path / "compose.yaml"
    file.write_text("single registered service")
    env = tmp_path / ".env"
    old = "old.example/relay@" + digest(b"previous")
    new = "kube.example/sim-platform/web@" + digest(b"current")
    local = new.replace("kube.example", "localhost:15450")
    env.write_text("SIM_PLATFORM_RELEASE_IMAGE=" + old + "\n")
    env.chmod(0o640)
    target = dict(kind="ComposeService", role="web", service="relay", project="owners",
                  name="owners-relay", file=str(file), fileSha256=digest(file.read_bytes())[7:])
    site = {"consumers": [], "formal": {"pull": "kube.example", "dockerPull": "localhost:15450"},
            "releaseWorkloads": [target]}
    actual = {"image": old, "ready": True}
    transitions = []

    def compose(settings, image, args):
        assert settings == target
        if args[:2] == ["config", "--hash"]:
            return "relay " + digest(image.encode())[7:]
        if args[0] == "config":
            return json.dumps({"services": {"relay": {"image": image, "container_name": "owners-relay"}}})
        assert args[:2] == ["up", "--detach"] and "--wait" in args
        actual.update(image=image, ready=True)
        transitions.append(image)
        return ""

    def container(_):
        if not actual["image"]:
            return None
        return dict(id="container-id", image_id=digest(actual["image"].encode()), **actual,
                    recipe=digest(actual["image"].encode())[7:])

    monkeypatch.setattr(release_compose, "_compose", compose)
    monkeypatch.setattr(release_compose, "_container", container)
    monkeypatch.setattr(release_compose.subprocess, "check_output", lambda args, **kw: digest(args[-1].encode()))
    key, = release_workloads.targets(site)
    after = {key: new}
    before = release_workloads.snapshot(site, tmp_path, "r3", {}, after)
    assert before == {key: old}
    release_workloads.apply(site, before, after)
    release_workloads.confirmed(site, tmp_path, "r4", after)
    assert env.stat().st_mode & 0o777 == 0o640
    assert env.read_text().split("=")[1].strip() == local
    assert release_workloads.previous(tmp_path, "r4", after) == after
    release_workloads.apply(site, before, after)
    release_workloads.restore(site, tmp_path, "r3", after, before)
    assert env.read_text().split("=")[1].strip() == old
    assert transitions == [local, old]
    actual.update(image=None, ready=False)
    assert release_compose.start(site, target) == (old, "container-id")
    assert transitions == [local, old, old]
    actual.update(image=local, ready=True)
    with pytest.raises(ValueError, match="Concurrent"):
        release_compose.start(site, target)
    assert transitions == [local, old, old]
    actual["image"] = "elsewhere/owner@" + digest(b"unrelated")
    with pytest.raises(ValueError, match="Concurrent"):
        release_workloads.apply(site, before, after)
    actual.update(image=old, ready=True)
    prior_files = set(tmp_path.iterdir())
    with monkeypatch.context() as fail:
        def full_disk(fd):
            raise OSError("disk full")
        fail.setattr(release_compose.os, "fsync", full_disk)
        with pytest.raises(OSError, match="disk full"):
            release_workloads.apply(site, before, after)
    assert set(tmp_path.iterdir()) == prior_files and env.read_text().split("=")[1].strip() == old
    assert transitions == [local, old, old]
    with monkeypatch.context() as unprivileged:
        import errno
        from types import SimpleNamespace
        inode = env.stat()
        unprivileged.setattr(release_compose.os, "fstat", lambda fd: SimpleNamespace(st_uid=inode.st_uid + 1, st_gid=inode.st_gid))
        def cannot_chown(fd, uid, gid):
            assert (uid, gid) == (inode.st_uid, -1)
            raise PermissionError(errno.EPERM, "another owner")
        unprivileged.setattr(release_compose.os, "fchown", cannot_chown)
        release_workloads.apply(site, before, after)
    assert transitions[-1] == local and env.stat().st_mode & 0o777 == 0o640
    file.write_text("changed network")
    with pytest.raises(ValueError, match="definition changed"):
        release_compose.current(site, target)


def test_supervisor_stops_only_the_container_owned_by_its_invocation(tmp_path, monkeypatch):
    import fcntl
    from scripts.dev import release_compose as compose

    file = tmp_path / "compose.yaml"
    file.write_text("enrolled database")
    image = "local.example/postgres@" + digest(b"database")
    (tmp_path / ".env").write_text("SIM_PLATFORM_RELEASE_IMAGE=" + image + "\n")
    target = dict(file=str(file), fileSha256=digest(file.read_bytes())[7:], project="site", service="db", name="site-db")
    receipt = tmp_path / "supervisor.json"
    running = ["original"]
    stopped = []
    checked = []
    monkeypatch.setattr(compose, "_roll", lambda *args: (image, running[0]))
    monkeypatch.setattr(compose, "_container", lambda target: {"id": running[0]})

    def docker(args, **kwargs):
        if args[:2] == ["docker", "wait"]:
            with (tmp_path / ".release-compose.lock").open("r") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert args[-1] == running[0] == checked[-1] == json.loads(receipt.read_bytes())["id"]
        else:
            assert args[:4] == ["docker", "stop", "--time", "35"]
            stopped.append(args[-1])

    monkeypatch.setattr(compose.subprocess, "run", docker)
    monkeypatch.setenv("INVOCATION_ID", "old-unit")
    assert compose.watch({}, target, receipt, verify=checked.append) == 1
    running[0] = "released"
    compose.stop_watched(target, receipt)
    assert not stopped and not receipt.exists()
    monkeypatch.setenv("INVOCATION_ID", "new-unit")
    assert compose.watch({}, target, receipt, verify=checked.append) == 1
    monkeypatch.setenv("INVOCATION_ID", "old-unit")
    compose.stop_watched(target, receipt)
    assert not stopped and receipt.exists()
    monkeypatch.setenv("INVOCATION_ID", "new-unit")
    compose.stop_watched(target, receipt)
    assert stopped == ["released"] and not receipt.exists()


def test_preparing_a_suspended_container_checks_actual_desired_replicas(monkeypatch):
    from scripts.dev import release_workloads

    target = dict(cluster=0, namespace="closed", kind="Deployment", name="login", group="containers",
                  container="gateway", role="control", suspended=True)
    site = dict(consumers=[["kubectl"]], releaseWorkloads=[target])
    key, = release_workloads.targets(site)
    spec = dict(replicas=0, template={"spec": {"containers": [
        {"name": "gateway", "image": "original@" + digest(b"original"), "imagePullPolicy": "Never"}]}})
    monkeypatch.setattr(release_workloads.subprocess, "check_output",
                        lambda *_: json.dumps({"metadata": {"uid": "old"}, "spec": spec}).encode())
    group = {key: target}
    assert release_workloads._read(site, (0, "closed", "Deployment", "login"), group)[2][key][2] == "Never"
    spec["replicas"] = 1
    with pytest.raises(ValueError, match="active state"):
        release_workloads._read(site, (0, "closed", "Deployment", "login"), group)


@pytest.mark.parametrize("phase,number,compensate", [("deployed", 12, True), ("failed", 13, True),
                                                      ("deployed", 13, False), ("pending-rollback", 13, False),
                                                      ("deployed", 14, True)])
def test_primary_client_interrupt_checks_committed_revision(monkeypatch, phase, number, compensate):
    steps = []
    def stop(*args, **kwargs):
        raise KeyboardInterrupt
    def primary(cmd):
        if "status" in cmd:
            return {"version": number, "info": {"status": phase}}
        return {"old": True}
    monkeypatch.setattr(flow.subprocess, "run", stop)
    monkeypatch.setattr(flow, "command_json", primary)
    with pytest.raises(KeyboardInterrupt):
        flow.transition(["helm"], "primary", 12, 13, lambda: steps.append("deploy"),
                        [("aux", lambda: steps.append("restore"))], ["helm", "upgrade", "--atomic"])
    assert steps == (["deploy", "restore"] if compensate else ["deploy"])


def test_partial_auxiliary_roll_attempts_every_recovery(monkeypatch):
    from scripts.dev import release_helm

    steps = []
    def failed_roll():
        raise KeyError("invalid response")
    def rollback(site, previous, desired, bindings, *, restore):
        key, = desired
        steps.append(key)
        if key == "first":
            raise OSError("independent release unavailable")
    monkeypatch.setattr(release_helm, "apply", rollback)
    rows = {key: {"values": {}} for key in ("first", "second")}
    def recover_helm():
        release_helm.restore({}, rows, dict.fromkeys(rows, {}), None)
    with pytest.raises(OSError, match="independent release") as error:
        flow.transition(["helm"], "primary", 2, 3, failed_roll,
                        [("Helm", recover_helm), ("workloads", lambda: steps.append("workloads"))], [])
    assert isinstance(error.value.__context__, KeyError)
    assert steps == ["first", "second", "workloads"]


def test_only_previously_enrolled_preloaded_container_can_pass_readback(monkeypatch):
    from scripts.dev import release_site

    sha = digest(b"runtime")
    ref = "formal/sim-platform/receiver@" + sha
    container = {"name": "receiver", "image": ref, "imagePullPolicy": "Never"}
    workload = {"metadata": {"uid": "owner", "generation": 1},
                "spec": {"replicas": 1, "selector": {"matchLabels": {"role": "receiver"}},
                         "template": {"spec": {"containers": [container]}}},
                "status": {"observedGeneration": 1, "updatedReplicas": 1, "readyReplicas": 1}}
    pod = {"metadata": {"uid": "pod", "ownerReferences": [{"controller": True, "uid": "owner"}]},
           "spec": {"containers": [container]},
           "status": {"containerStatuses": [{"name": "receiver", "ready": True, "imageID": ref}]}}
    monkeypatch.setattr(release_site, "command_json", lambda args: {"items": [pod]} if "pods" in args else workload)
    args = (["kubectl"], "StatefulSet", "test", ref, {sha})
    with pytest.raises(ValueError, match="cannot pull"):
        release_site.deployed_workload(*args, container="receiver")
    assert release_site.deployed_workload(*args, container="receiver", allow_preloaded=True) == ["pod"]
    pod["status"]["containerStatuses"][0]["imageID"] = "formal/wrong@" + digest(b"other")
    with pytest.raises(ValueError, match="proposed digest"):
        release_site.deployed_workload(*args, container="receiver", allow_preloaded=True)


def test_restaging_a_retired_candidate_starts_a_fresh_hold(tmp_path, monkeypatch):
    from types import SimpleNamespace

    sha = digest(b"restaged build")
    receipt = {"role": "worker", "manifest_digest": sha}
    source = tmp_path / "receipt.json"
    inv.write(source, receipt)
    candidate = tmp_path / "worker" / (sha[7:] + ".json")
    candidate.parent.mkdir()
    inv.write(candidate, {"retireLocal": True, "staged": 1, "plannedRevision": "r8", "receipt": receipt})
    monkeypatch.setattr(flow, "stage", lambda *args, **kwargs: sha)
    flow.stage_record({"candidateDirectory": str(tmp_path)}, SimpleNamespace(receipt=source), {})
    renewed = inv.read(candidate)
    assert renewed["receipt"] == receipt and renewed["staged"] > 1
    assert "retireLocal" not in renewed and "plannedRevision" not in renewed


def test_interrupted_non_atomic_rollback_preserves_consumers(monkeypatch):
    steps = []
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(flow.subprocess, "run", interrupted)
    monkeypatch.setattr(flow, "command_json", lambda cmd: {"version": 13, "info": {"status": "failed"}})
    with pytest.raises(KeyboardInterrupt):
        flow.transition(["helm"], "primary", 12, 13, lambda: steps.append("deploy"),
                        [("aux", lambda: steps.append("restore"))], ["helm", "rollback", "--wait"])
    assert steps == ["deploy"]
