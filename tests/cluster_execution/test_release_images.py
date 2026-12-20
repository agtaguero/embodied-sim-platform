"""Exercise accepted-release rotation, immutable names and exact-digest expiry."""

from types import SimpleNamespace

import pytest

from scripts.dev import build_capability_image as build
from scripts.dev import release_inventory as release


CAT = release.read(release.CATALOG)
A, B, C = ["sha256:" + c * 64 for c in "abc"]


def test_project_dockerfiles_and_declared_targets_are_reachable():
    recipes = {row["dockerfile"] for row in CAT.values() if "dockerfile" in row}
    actual = {path.relative_to(release.ROOT).as_posix()
              for path in (release.ROOT / "config/kubernetes").rglob("Dockerfile*") if path.is_file()}
    assert actual == recipes | {release.LAYER}
    for role, row in CAT.items():
        if "target" in row and "archive" not in row:
            lines = (release.ROOT / row["dockerfile"]).read_text().splitlines()
            assert any(line.startswith("FROM ") and line.endswith(" AS " + row["target"]) for line in lines), role


def accepted(revision, **images):
    return {"revision": revision, "images": {k: "workstation/candidate@" + v for k, v in images.items()}}


def test_release_rotation_reuses_immutable_tags_and_only_keeps_last_accepted_release():
    first = release.advance(None, accepted("r1", web=A, control=C), "none", CAT)
    second = release.advance(first, accepted("r5", web=B, control=C), "r1", CAT)
    third = release.advance(second, accepted("r7", web=C, control=C), "r5", CAT)
    assert third["rollback"] == second["current"]
    assert third["current"]["images"]["control"]["tag"] == "r1"
    assert set(release.desired(third)["sim-platform/web"]) == {"r5", "r7"}
    assert release.advance(third, accepted("r7", web=C, control=C), "r5", CAT) == third
    for spec, expected in [(accepted("r7", web=A), "r7"), (accepted("r8", web=A), "r1"),
                           (accepted("r3", web=A), "r7"), (accepted("r8", unknown=A), "r7")]:
        with pytest.raises(ValueError):
            release.advance(third, spec, expected, CAT)


def test_robotwin_installation_recipe_is_scoped_to_the_simulator():
    recipe = release.LAYER + "#robotwin-installation"
    source = {"source": "workstation/robotwin@" + A, "recipe": recipe}
    state = release.advance(None, {"revision": "r1", "images": {"bench-robotwin/easy-hard": source}}, "none", CAT)
    assert state["current"]["images"]["bench-robotwin/easy-hard"]["recipe"] == recipe
    with pytest.raises(ValueError, match="Unknown Dockerfile"):
        release.advance(None, {"revision": "r1", "images": {"control": source}}, "none", CAT)


def test_catalog_points_at_real_stages_and_materials():
    import re

    design = (release.ROOT / "docs/design/scheduling-deployment-audit.md").read_text()
    assert set(re.findall(r"^\| \d\d \| `([\w-]+)`", design, re.M)) == set(CAT)
    assert sum("upstream" in item for item in CAT.values()) == 3
    for item in CAT.values():
        if "dockerfile" in item:
            source = (release.ROOT / item["dockerfile"]).read_text()
            if target := item.get("target"):
                assert re.search(r"^FROM .+ AS " + re.escape(target) + "$", source, re.M | re.I)
            if materials := item.get("materials"):
                assert (release.ROOT / materials).is_file()
    state = release.read(release.ROOT / "config/kubernetes/images/workstation-release.json")
    release.validate(state, CAT)


def test_builder_assigns_distinct_data_export_and_native_roles():
    for target, role, other in [("cpu-data", "worker-data", "worker-lerobot-export"),
                                ("cpu-export", "worker-lerobot-export", "worker-data")]:
        args = SimpleNamespace(capability=target, role=None)
        assert build.release_role(args, {}) == role
        assert CAT[role]["target"] == target
        args.role = other
        with pytest.raises(ValueError, match="does not use"):
            build.release_role(args, {})
        args.capability = "native"
        with pytest.raises(ValueError, match="native image role"):
            build.release_role(args, {"runtimes": [{"name": "custom"}]})
    args.capability, args.role = "native", None
    assert build.release_role(args, {"runtimes": [{"name": "capture-mujoco"}]}) == "worker-mujoco"


class RegistryFixture:
    def __init__(self):
        self.tags_by_name = {"r1": A, "r2": B, "manual": C}
        self.children = {}
        self.removed = []

    def tags(self, repo):
        return set(self.tags_by_name) if repo == "sim-platform/web" else set()

    def manifest(self, repo, name, missing=False):
        if name in self.tags_by_name:
            return self.tags_by_name[name], None, None
        if name in self.tags_by_name.values():
            return name, None, None
        assert missing
        return None

    def closure(self, repo, digest):
        return {digest, *self.children.get(digest, [])}

    def retirement_order(self, repo, digest):
        return [*self.children.get(digest, []), digest]

    def copy(self, source, digest, dest, tag):
        self.tags_by_name[tag] = digest

    def retire(self, repo, digest):
        self.removed.append(digest)
        self.tags_by_name = {k: v for k, v in self.tags_by_name.items() if v != digest}


def test_retire_by_digest_preserves_other_tags_indexes_and_exact_workload_references():
    reg = RegistryFixture()
    repo = "sim-platform/web"
    desired = {"r2": ("workstation/web", B)}
    assert release.expired(reg, repo, desired, set()) == {A: ["r1"]}
    assert not release.expired(reg, repo, desired, {(repo, A)})
    reg.children[C] = [A]
    assert not release.expired(reg, repo, desired, set())
    reg.children.clear()
    reg.tags_by_name["held"] = A
    assert not release.expired(reg, repo, desired, set())
    with pytest.raises(ValueError, match="collision"):
        release.expired(reg, repo, {"r1": ("workstation/web", B)}, set())


def test_sync_verifies_all_new_versions_before_removing_an_old_one(monkeypatch, tmp_path):
    reg = RegistryFixture()
    state = release.advance(None, accepted("r3", web=C), "none", CAT)
    path = tmp_path / "release.json"
    path.write_text("previous release")
    monkeypatch.setattr(reg, "copy", lambda *args: (_ for _ in ()).throw(ValueError("blob unavailable")))
    with pytest.raises(ValueError, match="blob unavailable"):
        release.sync(reg, state, CAT, set(), True, accepted_path=path)
    assert reg.removed == []
    assert path.read_text() == "previous release"


def test_legacy_retirement_rechecks_consumers_new_aliases_and_index_children():
    class LegacyRegistry(RegistryFixture):
        def tags(self, repo):
            return set(self.tags_by_name)

    reg = LegacyRegistry()
    repo = "workstation/candidate"
    inventory = {repo + "@" + A: ["r1"], repo + "@" + B: ["r2"]}
    state = release.advance(None, accepted("r3", web=C), "none", CAT)
    reg.children[C] = [A]
    release.retire_legacy(reg, inventory, state, {(repo, B)}, True)
    assert reg.removed == []
    reg.tags_by_name["other-consumer"] = B
    release.retire_legacy(reg, inventory, state, set(), True)
    assert reg.removed == []
    del reg.tags_by_name["other-consumer"]
    release.retire_legacy(reg, inventory, state, set(), True)
    assert reg.removed == [B]


def test_only_active_work_and_mounted_profiles_hold_private_images():
    from scripts.dev.collect_image_references import workload_inputs

    containers = [{"image": "old"}]
    def item(kind, spec, status=None):
        return {"kind": kind, "metadata": {"namespace": "site"}, "spec": spec, "status": status or {}}
    template = {"containers": [{"image": "api"}], "initContainers": [{"image": "stage"}],
                "volumes": [{"projected": {"sources": [{"configMap": {"name": "worker-profiles"}}]}}]}
    found = workload_inputs([
        item("Pod", {"containers": containers}, {"phase": "Succeeded"}),
        item("ReplicaSet", {"replicas": 0, "template": {"spec": {"containers": containers}}}),
        item("Job", {"template": {"spec": {"containers": containers}}},
             {"conditions": [{"type": "Complete", "status": "True"}]}),
        item("Deployment", {"replicas": 0, "template": {"spec": template}}),
        item("CronJob", {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"image": "future"}]}}}}}),
    ])
    assert found == ({"api", "stage", "future"}, {("site", "worker-profiles")})


def test_host_uses_manifest_for_release_and_preserves_running_and_unmanaged_tags(monkeypatch):
    import json
    from scripts.dev import release_host

    state = release.advance(None, accepted("r2", web=B), "none", CAT)
    images = [("local/workstation/web", "candidate", B, "config-b"),
              ("local/sim-platform/web", "r1", A, "config-a"),
              ("local/sim-platform/web", "manual", C, "config-c")]
    changes = []

    def docker(*args):
        if args[:2] == ("image", "ls"):
            return "\n".join(json.dumps(dict(Repository=repo, Tag=tag, Digest=digest, ID=config))
                             for repo, tag, digest, config in images)
        if args[:2] == ("ps", "-aq"):
            return "container"
        if args[:2] == ("container", "inspect"):
            return "config-a\tlocal/sim-platform/web:r1"
        if args[:2] == ("image", "inspect"):
            return "config-b"
        changes.append(args)
        return ""
    monkeypatch.setattr(release_host, "docker", docker)
    release_host.sync_host(state, "local", [], set(), True, CAT, release.RELEASE_TAG, None)
    assert changes == [("image", "tag", "config-b", "local/sim-platform/web:r2")]


def test_active_formal_pod_allows_retiring_only_its_completed_candidate_alias(monkeypatch):
    import json
    from scripts.dev import release_host

    state = release.advance(None, accepted("r2", web=B), "none", CAT)
    candidate = "sim-platform-build/web:build-example"
    receipt = {"role": "web", "local_tag": candidate, "local_id": "config", "manifest_digest": B}
    rows = [{"Repository": repo, "Tag": tag, "Digest": B, "ID": "config"}
            for repo, tag in [("local/sim-platform/web", "r2"), candidate.split(":"),
                              ("build-reader/sim-platform-build/web", "build-example")]]
    running = ["host-container"]
    removed = []
    def docker(*args):
        if args[:2] == ("image", "ls"):
            return "\n".join(json.dumps(row) for row in rows)
        if args[:2] == ("ps", "-aq"):
            return "\n".join(running)
        if args[:2] == ("container", "inspect"):
            return "config\t" + candidate
        if args[:2] == ("image", "inspect"):
            return "config"
        assert args[:3] == ("image", "rm", "--no-prune")
        removed.append(args[-1])
        return ""
    monkeypatch.setattr(release_host, "docker", docker)
    def reconcile(candidate_holds):
        return release_host.sync_host(state, "local", [receipt], {B}, True, CAT, release.RELEASE_TAG, None,
                                      candidate_holds=candidate_holds, candidate_authorities=("build-reader", "build-writer"))
    assert reconcile(set()) == {candidate}
    running.clear()
    assert reconcile({B}) == {candidate}
    assert not removed
    assert reconcile(set()) == set()
    assert removed == ["build-reader/" + candidate, candidate]


@pytest.mark.parametrize(("selected", "formal_digest", "formal_id", "held", "removed"), [
    (["local/sim-platform/web@" + B, "local/sim-platform/web:r2"], B, "config", False, True),
    (["local/sim-platform/web:r2@" + B], B, "config", False, True),
    (["local/sim-platform/web@" + B, "sim-platform-build/web:build-example"], B, "config", False, False),
    (["local/another-name@" + B], B, "config", False, False),
    (["local/sim-platform/web@" + B], A, "config", False, False),
    (["local/sim-platform/web@" + B], B, "other-config", False, False),
    (["local/sim-platform/web@" + B], B, "config", True, False),
])
def test_host_candidate_cleanup_requires_verified_formal_consumers(
        monkeypatch, selected, formal_digest, formal_id, held, removed):
    import json
    from scripts.dev import release_host

    state = release.advance(None, accepted("r2", web=B), "none", CAT)
    candidate = "sim-platform-build/web:build-example"
    canonical = "local/sim-platform/web:r2"
    receipt = {"role": "web", "local_tag": candidate, "local_id": "config", "manifest_digest": B}
    reg = RegistryFixture()
    reg.tags_by_name["r2"] = formal_digest
    removed_tags = []

    def docker(*args):
        if args[:2] == ("image", "ls"):
            return "\n".join(json.dumps(dict(Repository=name.rsplit(":", 1)[0], Tag=name.rsplit(":", 1)[1],
                                              Digest=B, ID="config")) for name in (candidate, canonical))
        if args[:2] == ("ps", "-aq"):
            return "\n".join(f"container-{i}" for i in range(len(selected)))
        if args[:2] == ("container", "inspect"):
            return "\n".join("config\t" + ref for ref in selected)
        if args[:2] == ("image", "inspect"):
            return formal_id if args[-1] == canonical else "config"
        assert args[:3] == ("image", "rm", "--no-prune")
        removed_tags.append(args[-1])
        return ""

    monkeypatch.setattr(release_host, "docker", docker)
    deferred = release_host.sync_host(state, "local", [receipt], {B}, True, CAT, release.RELEASE_TAG, reg,
                                      candidate_holds={B} if held else set())
    assert removed_tags == ([candidate] if removed else [])
    assert deferred == (set() if removed else {candidate})


def test_distribution_release_rotation_with_shared_child_and_readback(tmp_path):
    import hashlib
    import json
    import os
    import shutil
    import socket
    import subprocess
    import time
    from urllib.parse import urlsplit
    from scripts.dev.release_registry import INDEX, MANIFEST, Registry

    binary = os.environ.get("DISTRIBUTION_BIN") or shutil.which("docker-registry")
    if not binary:
        pytest.skip("Distribution integration requires docker-registry or DISTRIBUTION_BIN")
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    endpoint = f"127.0.0.1:{port}"
    config = tmp_path / "registry.json"
    config.write_text(json.dumps({"version": "0.1", "storage": {"filesystem": {"rootdirectory": str(tmp_path / "store")},
                                                                 "delete": {"enabled": True}}, "http": {"addr": endpoint}}))
    proc = subprocess.Popen([binary, "serve", str(config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    reg = Registry("http://" + endpoint)
    repo = "workstation/candidate"

    def digest(content):
        return "sha256:" + hashlib.sha256(content).hexdigest()
    def publish(tag):
        raw = json.dumps({"architecture": "amd64", "os": "linux", "version": tag}).encode()
        sha = digest(raw)
        _, headers, _ = reg.request("POST", f"/v2/{repo}/blobs/uploads/", b"")
        where = urlsplit(headers["Location"])
        reg.request("PUT", where.path + "?" + where.query + "&digest=" + sha, raw, "application/octet-stream")
        manifest = json.dumps({"schemaVersion": 2, "mediaType": MANIFEST[0], "layers": [],
                               "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                                          "digest": sha, "size": len(raw)}}).encode()
        reg.request("PUT", f"/v2/{repo}/manifests/{tag}", manifest, MANIFEST[0])
        return digest(manifest), len(manifest)
    try:
        for _ in range(60):
            try:
                reg.request("GET", "/v2/")
                break
            except OSError:
                if proc.poll() is not None:
                    pytest.fail("Disposable registry exited")
                time.sleep(.05)
        a, _ = publish("one")
        b, size = publish("two")
        idx = json.dumps({"schemaVersion": 2, "mediaType": INDEX[0],
                          "manifests": [{"mediaType": MANIFEST[0], "digest": b, "size": size,
                                         "platform": {"os": "linux", "architecture": "amd64"}}]}).encode()
        reg.request("PUT", f"/v2/{repo}/manifests/three", idx, INDEX[0])
        cat = {"web": CAT["web"]}
        state = None
        for before, rev, sha in [("none", "r1", a), ("r1", "r2", b), ("r2", "r3", digest(idx))]:
            state = release.advance(state, accepted(rev, web=sha), before, cat)
            path = tmp_path / "accepted.json"
            release.sync(reg, state, cat, set(), True, accepted_path=path)
            assert release.read(path) == state
        release.sync(reg, state, cat, set(), True)
        target = "sim-platform/web"
        assert reg.tags(target) == {"r2", "r3"}
        assert reg.manifest(target, a, missing=True) is None
        assert reg.closure(target, "r3") == {b, digest(idx)}
        assert reg.manifest(repo, a)[0] == a
        for rev in ("r4", "r5"):
            newer, _ = publish(rev)
            state = release.advance(state, accepted(rev, web=newer), state["current"]["revision"], cat)
            release.sync(reg, state, cat, set(), True)
        assert reg.tags(target) == {"r4", "r5"}
        assert reg.manifest(target, b, missing=True) is None

        staging = "sim-platform-build/web"
        ready = "build-20261202-gabcdefabcdef-0123456789ab"
        pending = "check-smoke-20261202-gabcdefabcdef-9876543210ab"
        reg.copy(repo, a, staging, ready)
        reg.copy(repo, b, staging, pending)
        state = release.advance(state, {"revision": "r6", "images": {"web": staging + "@" + a}}, "r5", cat)
        release.sync(reg, state, cat, {(staging, a)}, True)
        assert reg.tags(staging) == {ready, pending}
        release.sync(reg, state, cat, set(), True)
        assert reg.tags(staging) == {pending}
        assert reg.manifest(target, "r6")[0] == a
        receipt = {"local_tag": staging + ":" + pending, "manifest_digest": b}
        release.sync(reg, state, cat, set(), True, receipts=[receipt])
        assert not reg.tags(staging)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
