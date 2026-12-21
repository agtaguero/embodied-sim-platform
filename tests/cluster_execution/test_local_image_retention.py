"""A read-only simulation from two pinned reports. No Docker or registry access."""

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from scripts.dev import check_candidate_store as store, local_build_inventory as inv
from scripts.dev import review_local_image_retention as audit
from tests.cluster_execution import test_check_candidate_store as sealed


image = sealed.image
group = sealed.group


COMMIT = "c" * 40
NORMAL = "sha256:" + "1" * 64
CHECK = "sha256:" + "2" * 64
MANIFEST = "sha256:" + "3" * 64
LIMITS = dict(max_tags=1, max_ids=1, max_logical_bytes=10, max_role_builds=1, max_role_checks=0, reserve_bytes=30)


def tag(kind="build", role="control", key="a"):
    return f"{inv.PREFIX}{role}:{kind}-20261220-g{COMMIT[:12]}-{key * 12}"


BUILD = tag()
COLD = tag("check-repeat17-control-cold")
WARM = tag("check-repeat17-control-warm")


def reports(tags=None, *, containers=(), verified=False, docker=True):
    tags = {BUILD: NORMAL, COLD: CHECK, WARM: CHECK} if tags is None else tags
    details = {ident: dict(size=10, user="1000:1000", revision=COMMIT, platform="linux/amd64")
               for name, ident in tags.items() if name.startswith(inv.PREFIX)}
    state = inv.summarize(tags, details, set(containers), free=25)
    image = dict(config=NORMAL, manifest=MANIFEST, source_commit=COMMIT, role="control", layer_count=2,
                 compressed_bytes=10, receipt_sha256="9" * 64)
    if verified:
        image["expanded_bytes"] = 30
    images = {BUILD: image}
    coverage = dict(schema="sim-platform-local-store-check.v1", images=images, layer_references=2, unique_layers=2,
                    referenced_compressed_bytes=10, unique_compressed_bytes=10, layer_digests_checked=verified,
                    diff_ids_checked=verified, unique_expanded_bytes=30 if verified else None,
                    docker=store.coverage(images, state["objects"]) if docker else None,
                    loaded=False, deployed=False, deleted=False)
    return state, coverage


def test_actual_store_reports_share_one_config_across_two_roles(group):
    # The existing fixture seals tiny in-memory layers under a fake export transport.
    key, rev = group.first["local_id"], group.first["source_commit"]
    tags = {group.first["local_tag"]: key, group.other["local_tag"]: key}
    inventory = inv.summarize(tags, {key: dict(size=1, user="1000:1000", revision=rev, platform="linux/amd64")}, set(), 5)
    for limit in (None, group.limit):
        coverage = store.review(group.root, group.receipts, limit=limit)
        result = audit.review(inventory, coverage, keep=[group.first["manifest_digest"]])
        assert result["before"]["ids"] == 1 and result["before"]["tags"] == 2
        assert result["holds"][key] == ["explicit-keep"]
        for role in ("control", "web"):
            assert result["roles"][role]["verified_sealed_configs"] == int(limit is not None)
            assert result["roles"][role]["ordinary"][0]["config"] == key


@pytest.mark.parametrize("change", ["legacy", "rebound"])
def test_docker_coverage_binds_checks_to_config_ids_even_on_the_same_commit(change):
    state, report = reports()
    if change == "legacy":
        report["docker"].pop("objects_sha256", None)
    else:
        other = "sha256:" + "7" * 64
        state, changed = reports({BUILD: NORMAL, COLD: other, WARM: other})
        assert report["docker"]["checks"] == changed["docker"]["checks"]
    result = audit.review(state, report)
    assert not result["simulation"]["check_tags"]
    assert result["simulation"]["after"] == result["before"]
    assert "stale-coverage" in result["roles"]["control"]["pairs"][0]["held_by"]


def test_another_full_revision_sharing_a_short_tag_prefix_cannot_match():
    state, coverage = reports(docker=False)
    state["objects"][CHECK]["revision"] = COMMIT[:12] + "f" * 28
    result = audit.review(state, coverage)
    assert result["roles"]["control"]["pairs"][0]["held_by"] == ["different-source-commit"]
    assert not result["simulation"]["check_tags"]


@pytest.mark.parametrize("same,ids", [(False, 2), (True, 1)])
def test_paired_tags_do_not_imply_two_ids_or_reclaimed_disk(same, ids):
    key = NORMAL if same else CHECK
    data = reports({BUILD: NORMAL, COLD: key, WARM: key})
    before = deepcopy(data)
    result = audit.review(*data, limits=LIMITS)
    assert data == before
    assert result["before"]["tags"] == 3 and result["before"]["ids"] == ids
    assert result["before"]["logical_bytes"] == ids * 10
    assert result["simulation"]["check_tags"] == 2 and result["simulation"]["affected_ids"] == 1
    assert result["simulation"]["ids_without_project_tags"] == ids - 1
    assert result["simulation"]["after"]["tags"] == result["simulation"]["after"]["ids"] == 1
    assert result["simulation"]["after"]["over_limits"] == ["reserve_bytes"]
    assert result["roles"]["control"]["pairs"][0]["ids"] == [key]
    assert result["roles"]["control"]["verified_sealed_configs"] == 0
    assert result["read_only"] and not result["deletion_authorized"] and not result["external_references_checked"]
    assert result["simulation"]["physical_bytes_reclaimable"] is None


@pytest.mark.parametrize("fault", ["container", "alias", "keep", "keep-id", "keep-manifest", "unknown", "unpaired",
                                   "other-key", "mismatch", "two-roles", "unsealed", "conflict", "stale", "metadata"])
def test_unresolved_pairs_and_explicit_or_external_references_are_held(fault):
    tags = {BUILD: NORMAL, COLD: CHECK, WARM: CHECK}
    keep = []
    if fault == "alias":
        tags["external:hidden"] = CHECK
    elif fault in {"keep", "keep-id"}:
        keep = [COLD if fault == "keep" else CHECK]
    elif fault == "keep-manifest":
        tags.update({COLD: NORMAL, WARM: NORMAL})
        keep = [MANIFEST]
    elif fault == "unknown":
        keep = ["sha256:" + "e" * 64]
    elif fault == "unpaired":
        tags.pop(WARM)
    elif fault == "other-key":
        tags.pop(WARM)
        tags[tag("check-repeat17-control-warm", key="b")] = CHECK
    elif fault == "mismatch":
        tags[WARM] = NORMAL
    elif fault == "two-roles":
        tags.pop(WARM)
        tags[tag("check-repeat17-control-warm", role="web")] = CHECK
    elif fault == "unsealed":
        tags.pop(BUILD)
    elif fault == "conflict":
        tags[BUILD] = CHECK
    elif fault == "metadata":
        tags[inv.PREFIX + "web:unexpected"] = CHECK
    data = reports(tags, containers=[CHECK] if fault == "container" else [])
    if fault == "stale":
        data[1]["docker"]["checks"] = []
    result = audit.review(*data, keep=keep)
    assert not result["simulation"]["check_tags"]
    assert result["simulation"]["after"] == result["before"]
    assert "external:hidden" not in json.dumps(result)


def test_two_distinct_pairs_reuse_a_single_id_and_orphan_has_no_normal_input():
    test = tag("check-isolated16-control-cold", key="d")
    orphan = "sha256:" + "4" * 64
    state, coverage = reports({BUILD: NORMAL, WARM: CHECK, COLD: CHECK, tag("check-second-cold"): CHECK,
                               tag("check-second-warm"): CHECK, test: orphan,
                               test.replace("-cold-", "-warm-"): orphan}, docker=False, verified=True)
    result = audit.review(state, coverage)
    role = result["roles"]["control"]
    assert role["verified_sealed_configs"] == 1 and role["minimum_gap"] == 1
    assert len(role["pairs"]) == 3 and sum(not p["held_by"] for p in role["pairs"]) == 2
    assert result["simulation"]["check_tags"] == 4
    assert result["simulation"]["ids_without_project_tags"] == 1
    assert result["before"]["ids"] == 3 and result["simulation"]["after"]["ids"] == 2


def test_same_day_different_materials_are_never_sorted_into_a_retirement_order():
    names = [tag(key=k) for k in "abcd"]
    ids = ["sha256:" + k * 64 for k in "1145"]
    state, coverage = reports(dict(zip(names, ids)), verified=True, docker=False)
    for tag_name, key in zip(names[1:], ids[1:], strict=True):
        coverage["images"][tag_name] = dict(coverage["images"][BUILD], config=key,
            manifest=MANIFEST if key == NORMAL else "sha256:" + sha256(key.encode()).hexdigest(),
            receipt_sha256=sha256(tag_name.encode()).hexdigest())
    coverage.update(layer_references=8, referenced_compressed_bytes=40)
    result = audit.review(state, coverage)
    assert result["simulation"]["after"] == result["before"]
    role = result["roles"]["control"]
    assert len(role["ordinary"]) == 4 and role["verified_sealed_configs"] == 3
    assert not role["minimum_gap"] and role["order"] == "unknown"
    assert role["duplicate_build_tags"] == 1


def write(path, data):
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    return [str(path), sha256(raw).hexdigest()]


def test_next_build_projection_separates_role_counts_and_batch_bytes():
    state, coverage = reports()
    limits = dict(LIMITS, max_tags=3, max_ids=3, max_logical_bytes=28, reserve_bytes=5)
    result = audit.review(state, coverage, limits=limits, reserve=[("control", "9"), ("web", "10")])
    current = result["new_builds"]["before"]
    after = result["new_builds"]["after"]
    assert current["reserved_bytes"] == after["reserved_bytes"] == 19
    assert current["blockers"] == ["control:max_role_builds", "max_ids", "max_logical_bytes", "max_tags"]
    assert after["blockers"] == ["control:max_role_builds", "max_logical_bytes"]
    assert after["individual"]["web"] == [] and after["individual"]["control"] == ["max_role_builds"]
    assert after["projected"] == {"tags": 3, "ids": 3, "logical_bytes": 29}
    assert after["shortfall"] == {"control:max_role_builds": 1, "max_logical_bytes": 1}
    assert after["projected"]["logical_bytes"] - current["projected"]["logical_bytes"] == -10
    assert not result["deletion_authorized"]


def test_no_credit_for_disk_space_and_no_use_of_protected_tags():
    state, coverage = reports()
    limits = dict(LIMITS, max_tags=2, max_ids=2, max_logical_bytes=99, reserve_bytes=17)
    projected = audit.review(state, coverage, limits=limits, reserve=[("web", "9")])["new_builds"]
    assert projected["after"]["blockers"] == ["reserve_bytes"]
    assert projected["after"]["shortfall"] == {"reserve_bytes": 1}
    assert projected["after"]["individual"]["web"] == ["reserve_bytes"]
    held = audit.review(state, coverage, limits=limits, reserve=[("web", "9")], keep=[WARM])["new_builds"]
    assert held["after"] == projected["before"] == held["before"]


def test_reserve_cli_keeps_current_limits_and_flags_an_impossible_batch(tmp_path, capsys):
    state, coverage = reports()
    limits = dict(LIMITS, max_tags=5, max_ids=5, max_role_checks=2, max_logical_bytes=29, reserve_bytes=4)
    args = ["--inventory", *write(tmp_path / "inventory", state), "--coverage", *write(tmp_path / "coverage", coverage),
            "--limits", *write(tmp_path / "limits", limits), "--reserve-build", "web", "8"]
    assert audit.main(args) == 0
    assert json.loads(capsys.readouterr().out)["new_builds"]["before"]["blockers"] == []
    assert audit.main([*args, "--reserve-build", "worker-data", "8"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["new_builds"]["before"]["shortfall"] == {"max_logical_bytes": 7}
    assert not report["new_builds"]["after"]["blockers"]


@pytest.mark.parametrize("requests", [[("control", "1"), ("control", "2")], [("../tmp", "1")],
                                       [("web", "0")], [("web", "3.5")], [("web", "-2")], [("web", True)]])
def test_invalid_reservations_are_not_estimates(requests):
    state, coverage = reports()
    with pytest.raises(ValueError):
        audit.review(state, coverage, limits=LIMITS, reserve=requests)
    with pytest.raises(ValueError):
        audit.review(state, coverage, reserve=[("web", "10")])


def test_cli_reads_only_the_pinned_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(inv, "snapshot", lambda: pytest.fail("Docker must not be contacted"))
    state, coverage = reports()
    args = ["--inventory", *write(tmp_path / "inventory", state), "--coverage", *write(tmp_path / "coverage", coverage),
            "--limits", *write(tmp_path / "limits", LIMITS), "--keep", WARM, "--keep", NORMAL]
    assert audit.main(args) == 1  # Report current budget overruns without doing anything.
    result = json.loads(capsys.readouterr().out)
    assert result["inventory_sha256"] == args[2] and result["coverage_sha256"] == args[5]
    assert result["limits_sha256"] == args[8] and not result["simulation"]["check_tags"]
    assert audit.main(args[:6]) == 0
    assert json.loads(capsys.readouterr().out)["simulation"]["check_tags"] == 2
    (tmp_path / "coverage").write_bytes(b"{}")
    with pytest.raises(SystemExit) as exc:
        audit.main(args)
    assert exc.value.code == 2


@pytest.mark.parametrize("fault", ["size", "summary", "duplicate", "role", "unchecked", "limit", "manifest"])
def test_malformed_or_inconsistent_inputs_do_not_produce_plans(fault):
    state, coverage = reports()
    limits = dict(LIMITS)
    if fault == "size":
        state["objects"][CHECK]["size"] = True
    elif fault == "summary":
        state["tags"] = 2
    elif fault == "duplicate":
        state["objects"][NORMAL]["tags"].append(COLD)
    elif fault == "role":
        coverage["images"][BUILD]["role"] = "web"
    elif fault == "unchecked":
        coverage["diff_ids_checked"] = True
    elif fault == "limit":
        limits["max_ids"] = True
    else:
        coverage["images"][BUILD]["manifest"] = NORMAL
    with pytest.raises(ValueError):
        audit.review(state, coverage, limits=limits)


BASE, APP, OTHER = ("sha256:" + ch * 64 for ch in "abc")


def engine(monkeypatch, state, roots, histories, *, after=None):
    snapshots = iter((state, after or dict(state, docker_free_bytes=999)))
    monkeypatch.setattr(inv, "snapshot", lambda: next(snapshots))
    queried = []

    def docker(*args):
        if args[:2] == ("image", "inspect"):
            assert args[2:5] == ("--format", "{{.Id}} {{.Size}} {{.RootFS.Type}} {{json .RootFS.Layers}}", "--")
            assert set(args[5:]) == set(state["engine_ids"])
            return [f"{ident} {size} layers {json.dumps(seq)}" for ident, (size, seq) in roots.items()]
        assert args[:-1] == ("image", "history", "--no-trunc", "--human=false", "--format", "{{.Size}}", "--")
        queried.append(args[-1])
        return list(map(str, reversed(histories[args[-1]])))

    monkeypatch.setattr(inv, "docker", docker)
    return queried


def test_inspection_compares_engine_wide_chains_without_adding_disk_credit(monkeypatch, tmp_path, capsys):
    state, report = reports()
    state["engine_ids"].append(OTHER)
    roots = {NORMAL: (10, [APP]), CHECK: (10, [BASE, APP]), OTHER: (7, [BASE])}
    queried = engine(monkeypatch, state, roots, {CHECK: [0, 7, 3]})
    assert audit.main(["--inventory", *write(tmp_path / "i", state), "--coverage", *write(tmp_path / "c", report),
                       "--inspect-layers"]) == 0
    result = json.loads(capsys.readouterr().out)
    simulation = result.pop("simulation")
    layers = simulation.pop("layers")
    assert layers == dict(engine_ids=3, simulated_ids=1, fully_shared_ids=0, unique_chain_prefixes=1,
                          unique_diff_ids=0, logical_bytes_lower=3, logical_bytes_upper=3)
    assert queried == [CHECK]
    assert simulation == audit.review(state, report)["simulation"]
    assert simulation["physical_bytes_reclaimable"] is None
    assert not result["deletion_authorized"] and not result["external_references_checked"]


@pytest.mark.parametrize("source", ["held", "alias", "same-chain"])
def test_protected_or_fully_shared_images_do_not_contribute(monkeypatch, source):
    same = source == "same-chain"
    state, report = reports(containers=[CHECK] if source == "held" else [],
                            tags={BUILD: NORMAL, COLD: NORMAL, WARM: NORMAL} if source == "alias" else None)
    roots = {k: (10, [BASE, APP]) for k in state["engine_ids"]}
    queried = engine(monkeypatch, state, roots, {CHECK: [7, 3]})
    result = audit.review(state, report, inspect_layers=True)["simulation"]["layers"]
    assert not result["logical_bytes_upper"] and not result["unique_chain_prefixes"]
    assert result["fully_shared_ids"] == result["simulated_ids"] == int(same)
    assert NORMAL not in queried and (same or CHECK not in queried)


@pytest.mark.parametrize("fault", ["before", "after", "id", "size", "missing", "history", "order", "conflict"])
def test_layer_inspection_rejects_incomplete_or_changing_inputs(monkeypatch, fault):
    state, report = reports()
    changed = dict(state, docker_device=1)
    roots = {NORMAL: (10, [BASE]), CHECK: (10, [BASE, APP])}
    history = [10, 0]
    if fault == "id":
        roots[CHECK] = (10, ["invalid"])
    elif fault == "size":
        roots[NORMAL] = (12, [BASE])
    elif fault == "missing":
        del roots[NORMAL]
    elif fault == "history":
        history = [9, 0]
    elif fault == "order":
        history = [3, 4, 3]
    elif fault == "conflict":
        history = [6, 4]
    engine(monkeypatch, changed if fault == "before" else state, roots, {CHECK: history},
           after=changed if fault == "after" else None)
    with pytest.raises(ValueError):
        audit.review(state, report, inspect_layers=True)


@pytest.mark.parametrize("ambiguous", [True, False])
def test_nested_simulated_chains_count_shared_prefix_once_and_bound_zero_history(monkeypatch, ambiguous):
    cold = tag("check-resume-cold")
    warm = tag("check-resume-warm")
    state, report = reports({BUILD: NORMAL, COLD: CHECK, WARM: CHECK, cold: OTHER, warm: OTHER})
    roots = {NORMAL: (10, [MANIFEST]), CHECK: (10, [BASE, APP]), OTHER: (10, [BASE, MANIFEST])}
    histories = {CHECK: [0, 10, 0], OTHER: [0, 10, 0] if ambiguous else [0, 10]}
    engine(monkeypatch, state, roots, histories)
    result = audit.review(state, report, inspect_layers=True)["simulation"]["layers"]
    # Zero rows can be real empty layers or metadata. Both images constrain
    # the size of their common prefix, including the one counted first.
    assert result["unique_chain_prefixes"] == 3 and result["unique_diff_ids"] == 2
    assert result["logical_bytes_lower"] == (10 if ambiguous else 20)
    assert result["logical_bytes_upper"] == 20
