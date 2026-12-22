"""A staged project build owns its receipt until the retention cycle has finished."""

from argparse import Namespace
from hashlib import sha256
import json
import subprocess
from unittest.mock import Mock

import pytest

from scripts.dev import image_promotion as flow, release_host, release_inventory as inv
from .test_release_images import RegistryFixture


SHA = "sha256:" + "d" * 64
LOCAL = {"role": "web", "schema": "sim-platform-local-image.v1", "local_id": "sha256:" + "a" * 64,
         "local_tag": "sim-platform-build/web:build-20261201-g111111111111-123456789abc"}
DOCKERFILE = b"FROM scratch\n"
CATALOG = {"web": {"dockerfile": "recipe"}}
FIRST = dict(LOCAL, schema="sim-platform-image-receipt.v1", manifest_digest=SHA, source_commit="1" * 40,
             dockerfile="recipe", dockerfile_sha256=sha256(DOCKERFILE).hexdigest())
OTHER = dict(FIRST, local_tag=FIRST["local_tag"][:-12] + "2" * 12)


@pytest.fixture
def site(tmp_path, monkeypatch):
    candidate = tmp_path / "candidates"
    location = {"candidateDirectory": str(candidate), "stateDirectory": str(tmp_path / "state"),
                "formal": {"url": "https://formal.invalid", "pull": "formal.invalid"},
                "candidate": {"url": "https://candidate.invalid", "pull": "candidate.invalid"}}
    inv.write(tmp_path / "site.json", location)
    entry = candidate / "web" / (SHA[7:] + ".json")
    entry.parent.mkdir(parents=True)
    inv.write(entry, {"staged": 1, "receipt": FIRST, "plannedRevision": "r5"})
    inv.write(tmp_path / "receipt", FIRST)
    inv.write(tmp_path / "other", OTHER)
    inv.write(tmp_path / "local", LOCAL)

    def committed(commit, path):
        assert (commit, path) == ("1" * 40, "recipe")
        return DOCKERFILE

    monkeypatch.setattr(flow, "committed_file", committed)
    monkeypatch.setattr(flow, "client", lambda *_: pytest.fail("reached registry"))
    return Namespace(path=tmp_path / "site.json", site=location, entry=entry)


@pytest.mark.parametrize("check", ["check-trial", "check-trial-cold", "check-trial-warm"])
def test_completed_checks_require_matching_build_proof_even_for_retirement(site, tmp_path, check):
    receipt = dict(FIRST, local_tag=FIRST["local_tag"].replace(":build-", ":" + check + "-"))
    path = tmp_path / "receipt"
    inv.write(path, receipt)
    inv.write(site.entry, {"receipt": receipt})
    with pytest.raises(ValueError, match="cache check"):
        flow.check_receipt(receipt, CATALOG)
    assert flow._completed_builds(site.site, [path], CATALOG) == [receipt]
    inv.write(path, dict(receipt, dockerfile_sha256="f" * 64))
    with pytest.raises(ValueError, match="committed Dockerfile"):
        flow._completed_builds(site.site, [path], CATALOG)


@pytest.mark.parametrize("command", ["promote", "rollback", "sweep", "discard"])
def test_invalid_completion_cannot_start_an_operation(tmp_path, site, monkeypatch, command):
    monkeypatch.setattr(flow, "operate", lambda *a, **kw: pytest.fail("reached site operation"))
    args = Namespace(command=command, site=site.path, completed_build=[tmp_path / "local"])
    with pytest.raises(ValueError, match="local configuration ID"):
        flow.run(args, CATALOG)


@pytest.mark.parametrize("command", ["promote", "rollback", "sweep", "discard"])
@pytest.mark.parametrize("recorded", [False, True])
def test_same_digest_cannot_abandon_another_build(tmp_path, site, monkeypatch, command, recorded):
    monkeypatch.setattr(flow, "operate", lambda *a, **kw: pytest.fail("reached site operation"))
    before = site.entry.read_bytes()
    files = [tmp_path / "other"]
    if not recorded:
        site.entry.rename(tmp_path / "saved")
        files.insert(0, tmp_path / "receipt")
    args = Namespace(command=command, site=site.path, completed_build=files)
    with pytest.raises(ValueError, match="different.*receipt"):
        flow.run(args, CATALOG)
    if recorded:
        assert site.entry.read_bytes() == before


@pytest.mark.parametrize("retiring", [False, True])
@pytest.mark.parametrize("receipt", [OTHER, dict(FIRST, material_catalog={"sha256": "0" * 64})])
def test_conflict_stops_before_upload_and_does_not_move_the_schedule(tmp_path, site, monkeypatch, retiring, receipt):
    if retiring:
        inv.write(site.entry, dict(inv.read(site.entry), retireLocal=True))
    before = site.entry.read_bytes()
    inv.write(tmp_path / "other", receipt)
    inv.write(tmp_path / "plan", {"revision": "r6", "images": {"web": SHA}})
    args = Namespace(receipt=tmp_path / "other", for_plan=tmp_path / "plan")
    monkeypatch.setattr(flow, "stage", lambda *a, **kw: pytest.fail("reached upload"))
    with pytest.raises(ValueError, match="different.*receipt"):
        flow.stage_record(site.site, args, {"web": {}})
    assert site.entry.read_bytes() == before


def test_restaging_exact_project_receipt_retains_original_time_and_can_reschedule(tmp_path, site, monkeypatch):
    inv.write(tmp_path / "plan", {"revision": "r6", "images": {"web": SHA}})
    args = Namespace(receipt=tmp_path / "receipt", for_plan=tmp_path / "plan")
    monkeypatch.setattr(flow, "stage", Mock(return_value=SHA))
    flow.stage_record(site.site, args, {"web": {}})
    assert inv.read(site.entry) == {"staged": 1, "receipt": FIRST, "plannedRevision": "r6"}


def test_rollback_sweeps_only_the_prechecked_snapshot(tmp_path, site, monkeypatch):
    checked = []

    def operate(args, catalog, location, **kwargs):
        checked.append(args.command)
        if args.command == "rollback":
            inv.write(tmp_path / "receipt", OTHER)
        else:
            assert kwargs["completed"] == [FIRST]

    monkeypatch.setattr(flow, "operate", operate)
    args = Namespace(command="rollback", site=site.path, completed_build=[tmp_path / "receipt"])
    flow.run(args, CATALOG)
    assert checked == ["rollback", "sweep"]


def test_local_only_receipt_cannot_authorize_cleanup(monkeypatch):
    monkeypatch.setattr(release_host, "docker", lambda *_: pytest.fail("reached Docker"))
    monkeypatch.setattr(inv, "publish_versions", lambda *_: pytest.fail("reached publication"))
    with pytest.raises(ValueError, match="local configuration ID"):
        release_host.sync_host({}, "local", [LOCAL], set(), True, {}, inv.RELEASE_TAG, None)
    with pytest.raises(ValueError, match="local configuration ID"):
        inv.sync(None, {}, {}, set(), True, receipts=[LOCAL])


@pytest.fixture
def discard(tmp_path, site, monkeypatch):
    """Run the real discard, retention and host selection code against two in-memory inventories."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    candidate, formal = RegistryFixture(), RegistryFixture()
    candidate.url = site.site["candidate"]["url"]
    tag = flow.candidate_tag(FIRST)
    candidate.tags_by_name = {tag: SHA}
    candidate.tags = lambda repo: set(candidate.tags_by_name)
    site.site["candidate"]["pull"] = "reader.invalid"
    site.site.update(consumers=[["kubectl"]], previousDockerAuthority="old.invalid")
    inv.write(site.path, site.site)
    live = []
    monkeypatch.setattr(flow, "client", lambda settings: candidate if settings["url"] == candidate.url else formal)
    monkeypatch.setattr(flow, "collect", lambda *_: live)
    state = tmp_path / "state"
    proof = flow.proof_path(state, "web", SHA)
    proof.parent.mkdir(parents=True)
    inv.write(proof, {"receipt": FIRST})
    def slot(revision, digest):
        return {"revision": revision, "images": {"web": {"tag": revision, "source": "sim-platform-build/web@" + digest}}}
    current, rollback = slot("r4", "sha256:" + "b" * 64), slot("r3", "sha256:" + "c" * 64)
    inv.write(state / "releases.json", {"current": current, "rollback": rollback})
    inv.write(state / "pending.json", {"current": slot("r5", "sha256:" + "e" * 64), "rollback": current})
    formal.tags_by_name = {"r3": rollback["images"]["web"]["source"].split("@")[1]}
    named = {prefix + FIRST["local_tag"] for prefix in ("", "reader.invalid/", "candidate.invalid/")}
    images = {name: (FIRST["local_id"], "<none>") for name in named}
    changed = []
    def docker(*args):
        if args[:2] == ("image", "ls"):
            return "\n".join(json.dumps(dict(Repository=name.rsplit(":", 1)[0], Tag=name.rsplit(":", 1)[1],
                                             ID=ident, Digest=digest)) for name, (ident, digest) in images.items())
        if args[:2] == ("ps", "-aq"):
            return ""
        if args[:2] == ("image", "inspect"):
            return images[args[-1]][0]
        if args[:2] == ("image", "tag"):
            images[args[-1]] = (args[-2], "<none>")
        else:
            assert args[:3] == ("image", "rm", "--no-prune")
            del images[args[-1]]
        changed.append(args[-1])
        return ""
    monkeypatch.setattr(release_host, "docker", docker)
    def run(in_use=None):
        args = Namespace(command="discard", site=site.path, completed_build=[tmp_path / "receipt"], in_use=in_use)
        flow.run(args, {**CATALOG, "control": {}})
    return Namespace(run=run, images=images, named=named, live=live, candidate=candidate, tag=tag, proof=proof,
                     entry=site.entry, changed=changed)


@pytest.fixture
def sweeping(site, discard, tmp_path, monkeypatch):
    # Two accepted versions, one older tag and one expired staged build.
    old = "sha256:" + "2" * 64
    site.site.update(candidateRetentionDays=1, kubectl=["kubectl"], namespace="main", release="app")
    inv.write(site.path, site.site)
    (tmp_path / "state/pending.json").rename(tmp_path / "unused")
    inv.write(site.entry, {"staged": 1, "receipt": FIRST})
    formal = flow.client(site.site["formal"])
    formal.url = site.site["formal"]["url"]
    formal.tags_by_name["r2"] = old
    formal.repositories = lambda: {"sim-platform/web"}
    discard.candidate.repositories = lambda: {"sim-platform-build/web"}
    observed = {"legacyBindings": {}, "auxiliaryHelm": {}}
    monkeypatch.setattr(flow, "live_readback", lambda *args: observed)
    query = Mock(return_value=b"[]")
    monkeypatch.setattr(subprocess, "check_output", query)

    def sweep(extra=None):
        flow.run(Namespace(command="sweep", site=site.path, completed_build=[], in_use=extra), CATALOG)

    return Namespace(sweep=sweep, query=query, observed=observed, formal=formal, old=old)


def test_scheduled_sweep_rereads_offline_recovery_and_temporary_holds(site, discard, sweeping, tmp_path):
    retained, once = tmp_path / "recovery", tmp_path / "one-off"
    formal, old, sweep = sweeping.formal, sweeping.old, sweeping.sweep
    inv.write(retained, ["sim-platform-build/web@" + SHA])
    inv.write(once, ["sim-platform/web@" + old])
    inv.write(site.path, dict(site.site, retainedImagesFile=str(retained)))
    sweep(once)
    assert not formal.removed and not discard.candidate.removed
    sweep()
    assert formal.removed == [old]
    discard.run()
    assert not discard.candidate.removed and not discard.changed
    assert discard.entry.is_file() and discard.proof.is_file()
    inv.write(retained, [])
    sweep()
    assert discard.candidate.removed == [SHA] and set(discard.changed) == discard.named
    assert not discard.entry.exists() and not discard.proof.exists()


def auxiliary(site, **extra):
    site.site["consumers"].append(["docker", "exec", "node", "kubectl"])
    site.site["releaseHelm"] = [dict(cluster=1, namespace="second", release="aux", helm=["helm"], chart="chart", **extra)]
    inv.write(site.path, site.site)


def test_sweep_keeps_database_only_images_until_every_api_releases_them(site, discard, sweeping):
    auxiliary(site)
    primary = json.dumps(["reader.invalid/sim-platform-build/web@" + SHA]).encode()
    secondary = json.dumps(["formal.invalid/sim-platform/web@" + sweeping.old]).encode()
    sweeping.query.side_effect = [primary, secondary, b"[]", b"[]"]
    sweeping.sweep()
    assert not sweeping.formal.removed and not discard.candidate.removed and not discard.changed
    assert discard.entry.is_file() and discard.proof.is_file()
    commands = [call.args[0][:-1] for call in sweeping.query.call_args_list]
    assert commands == [
        ["kubectl", "-n", "main", "exec", "deployment/app-api", "--", "python", "-B", "-c"],
        ["docker", "exec", "-i", "node", "kubectl", "-n", "second", "exec", "deployment/aux-api", "--", "python", "-B", "-c"],
    ]
    sweeping.sweep()
    assert sweeping.formal.removed == [sweeping.old] and discard.candidate.removed == [SHA]
    assert not discard.entry.exists() and not discard.proof.exists()


@pytest.mark.parametrize("reply", [
    b"{}", b"bad", b"[null]", b'["formal.invalid/sim-platform/web:latest"]',
    json.dumps(["formal.invalid/sim-platform/unknown@" + SHA]),
    json.dumps(["unknown.invalid/sim-platform/web@" + SHA]),
    subprocess.CalledProcessError(1, "private", stderr=b"private"),
])
def test_invalid_auxiliary_queue_blocks_all_retirement(site, discard, sweeping, reply):
    auxiliary(site)
    sweeping.query.side_effect = [b"[]", reply]
    with pytest.raises(ValueError, match="task images for 1/second/aux") as failure:
        sweeping.sweep()
    assert "private" not in str(failure.value)
    assert not sweeping.formal.removed and not discard.candidate.removed and not discard.changed
    assert discard.entry.is_file() and discard.proof.is_file()


def test_suspended_queue_needs_observation_and_persistent_holds(site, discard, sweeping, tmp_path):
    auxiliary(site, suspended=True)
    with pytest.raises(ValueError, match="retainedImagesFile"):
        sweeping.sweep()
    sweeping.observed["auxiliaryHelm"]["1/second/aux"] = {"models": {"suspended": True}}
    with pytest.raises(ValueError, match="retainedImagesFile"):
        sweeping.sweep()
    assert not sweeping.formal.removed and not discard.candidate.removed
    retained = tmp_path / "offline"
    inv.write(retained, ["sim-platform/web@" + sweeping.old])
    inv.write(site.path, dict(site.site, retainedImagesFile=str(retained)))
    sweeping.sweep()
    assert sweeping.query.call_count == 1 and not sweeping.formal.removed and discard.candidate.removed == [SHA]


@pytest.mark.parametrize("source", ["site", "cli"])
@pytest.mark.parametrize("bad", [
    ["reader.invalid/sim-platform-build/web@" + SHA], ["sim-platform/weeeb@" + SHA],
    ["other/web@" + SHA], ["sim-platform/web/extra@" + SHA], ["sim-platform/web@" + SHA, False],
    {}, "missing",
])
def test_bad_retention_file_never_authorizes_discard(site, discard, tmp_path, bad, source):
    path = tmp_path / "offline"
    if bad != "missing":
        inv.write(path, bad)
    if source == "site":
        inv.write(site.path, dict(site.site, retainedImagesFile=str(path)))
    with pytest.raises((ValueError, FileNotFoundError)):
        discard.run(path if source == "cli" else None)
    assert not discard.changed and not discard.candidate.removed
    assert discard.entry.is_file() and discard.proof.is_file()


@pytest.mark.parametrize("location", [None, "", "offline.json", 0])
def test_site_retention_requires_absolute_file(site, discard, location):
    inv.write(site.path, dict(site.site, retainedImagesFile=location))
    with pytest.raises(ValueError, match="retainedImagesFile"):
        discard.run()
    assert not discard.changed and not discard.candidate.removed


def test_discard_only_removes_named_build_and_exact_candidate_aliases(discard):
    untouched = {
        # Current formal tag not yet reconciled, plus rollback, pending and unrelated tags.
        "old.invalid/sim-platform/web:r4": ("current", "sha256:" + "b" * 64),
        "formal.invalid/sim-platform/web:r3": ("rollback", "<none>"),
        "formal.invalid/sim-platform/web:r5": ("pending", "<none>"),
        "formal.invalid/sim-platform/control:r1": ("older", "<none>"),
        OTHER["local_tag"]: (FIRST["local_id"], SHA),
        "other.invalid/" + FIRST["local_tag"]: (FIRST["local_id"], SHA),
        FIRST["local_tag"].replace("/web:", "/control:"): (FIRST["local_id"], SHA),
    }
    discard.images.update(untouched)
    discard.run()
    assert set(discard.changed) == discard.named
    assert discard.images == untouched and discard.candidate.removed == [SHA]
    assert not discard.proof.exists() and not discard.entry.exists()


@pytest.mark.parametrize("held", ["consumer", "offline", "pending", "alias", "alias-without-original"])
def test_discard_needs_exclusive_ownership_before_touching_host_or_receipts(discard, tmp_path, monkeypatch, held):
    ref = "sim-platform-build/web@" + SHA
    in_use = None
    if held == "consumer":
        discard.live.append(ref)
    elif held == "offline":
        in_use = tmp_path / "offline"
        inv.write(in_use, [ref])
    elif held == "pending":
        path = tmp_path / "state/pending.json"
        pending = inv.read(path)
        pending["current"]["images"]["web"]["source"] = ref
        inv.write(path, pending)
    else:
        discard.candidate.tags_by_name[flow.candidate_tag(OTHER)] = SHA
        if held == "alias-without-original":
            del discard.candidate.tags_by_name[discard.tag]
    before = discard.entry.read_bytes(), discard.proof.read_bytes()
    monkeypatch.setattr(release_host, "docker", lambda *_: pytest.fail("no completed local candidate"))
    discard.run(in_use)
    assert not discard.candidate.removed
    assert before == (discard.entry.read_bytes(), discard.proof.read_bytes())


def test_discard_defers_a_locally_selected_build_and_can_finish_without_registry_tags(discard, monkeypatch):
    selected = {FIRST["local_id"]: {FIRST["local_tag"]}}
    monkeypatch.setattr(release_host, "selected_host_images", lambda: selected)
    discard.run()
    assert not discard.changed and discard.candidate.removed == [SHA]
    assert inv.read(discard.entry)["retireLocal"] and discard.proof.is_file()
    selected.clear()
    discard.run()
    assert set(discard.changed) == discard.named and discard.candidate.removed == [SHA]
    assert not discard.entry.exists() and not discard.proof.exists()


@pytest.mark.parametrize("change", ["alias", "retag", "restage", "qualification"])
def test_discard_rechecks_aliases_and_ownership_after_registry_walk(discard, monkeypatch, change):
    def walk(repo, sha):
        if change == "alias":
            discard.candidate.tags_by_name[flow.candidate_tag(OTHER)] = sha
        elif change == "retag":
            discard.candidate.tags_by_name[discard.tag] = "sha256:" + "f" * 64
        elif change == "restage":
            inv.write(discard.entry, dict(inv.read(discard.entry), plannedRevision="r6"))
        else:
            inv.write(discard.proof, {"receipt": FIRST, "jobUID": "new"})
        return [sha]
    monkeypatch.setattr(discard.candidate, "retirement_order", walk)
    with pytest.raises(ValueError, match="changed during discard"):
        discard.run()
    assert not discard.candidate.removed and not discard.changed
    assert discard.entry.exists() and discard.proof.exists()


def test_discard_cannot_untag_local_image_after_candidate_name_is_reused(discard, monkeypatch):
    retire = discard.candidate.retire
    def replace(repo, sha):
        retire(repo, sha)
        discard.candidate.tags_by_name[discard.tag] = "sha256:" + "f" * 64
    monkeypatch.setattr(discard.candidate, "retire", replace)
    with pytest.raises(ValueError, match="tag changed during discard"):
        discard.run()
    assert not discard.changed and discard.entry.exists() and discard.proof.exists()


@pytest.mark.parametrize("change", ["conflicting-id", "inspect", "evidence"])
def test_discard_keeps_evidence_if_host_cleanup_cannot_finish(discard, monkeypatch, change):
    if change == "conflicting-id":
        discard.images[FIRST["local_tag"]] = ("different", SHA)
    original = release_host.docker
    def changing(*args):
        if change == "inspect" and args[:2] == ("image", "inspect"):
            return "different"
        if change == "evidence" and args[:2] == ("image", "rm"):
            inv.write(discard.entry, dict(inv.read(discard.entry), plannedRevision="r6"))
        return original(*args)
    monkeypatch.setattr(release_host, "docker", changing)
    with pytest.raises(ValueError, match="no longer matches|changed before removal|changed during discard"):
        discard.run()
    assert discard.entry.exists() and discard.proof.exists()
    if change == "evidence":
        assert inv.read(discard.entry)["plannedRevision"] == "r6"
    else:
        assert not discard.changed
