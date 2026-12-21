"""Exercise the real local handoff, batch and OCI receipt formats using a synthetic engine."""

from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scripts.dev import build_image_batch as runner, image_handoff, image_promotion, site_build_evidence as evidence
from scripts.dev import local_image_store as store, plan_image_release as release, release_inventory as ledger
from scripts.dev import release_chart, site_chart
from . import test_check_offline_build as materials, test_local_build_budget as engine, test_local_image_store as oci


batch, stage = materials.batch, materials.stage
single = runner.single
DATA, EXPORT = "worker-data", "worker-lerobot-export"


def pin(path):
    return str(path), sha256(path.read_bytes()).hexdigest()


def synthetic_engine(monkeypatch, commit, parent, layer, *, distinct_manifest=False):
    """Run the real builder in process. Only the Docker operations and machine inventory are simulated."""
    tags, contents = {}, {}
    diff_ids = [oci.checksum(layer)]
    original = subprocess.run

    def execute(cmd, **kwargs):
        if cmd[0] in ("git", "tar"):
            return original(cmd, **kwargs)
        if cmd[0] == sys.executable:
            assert "--offline" in cmd
            assert (int(cmd[cmd.index("--engine-lock-fd") + 1]),) == kwargs["pass_fds"]
            with patch.object(sys, "argv", cmd[cmd.index("-B") + 1:]), redirect_stdout(io.StringIO()):
                single.build.main()
            return subprocess.CompletedProcess(cmd, 0)
        if cmd[:3] == ["docker", "buildx", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, "Driver: docker\n")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, tags[cmd[-1]])
        assert cmd[:3] == ["docker", "buildx", "build"] and "--network=none" in cmd
        tag = cmd[cmd.index("--tag") + 1]
        config = store.encode({
            "os": "linux", "architecture": "amd64", "rootfs": {"type": "layers", "diff_ids": diff_ids},
            "config": {"User": "1000:1000", "Labels": {"org.opencontainers.image.revision": commit, "tag": tag}},
        })
        key = tags[tag] = oci.checksum(config)
        contents[key] = {key: config, diff_ids[0]: layer}
        metadata = {"containerimage.digest": key}
        if distinct_manifest:
            metadata = {"containerimage.digest": "sha256:" + "b" * 64, "containerimage.config.digest": key}
        engine.write(Path(cmd[cmd.index("--metadata-file") + 1]), metadata)
        return subprocess.CompletedProcess(cmd, 0)

    def inspect(tag):
        if tag == single.docker.local_tag(parent.record["manifest"]):
            return parent.config, "linux/amd64", diff_ids
        if tag in tags:
            return tags[tag], "linux/amd64", diff_ids

    monkeypatch.setattr(single, "engine_lock", lambda: nullcontext(55))
    monkeypatch.setattr(single.docker, "engine_lock", lambda fd: nullcontext(fd))
    monkeypatch.setattr(single.inventory, "snapshot", lambda: engine.inventory(tags, revision=commit))
    monkeypatch.setattr(single.docker, "require_local_engine", lambda: None)
    monkeypatch.setattr(single.docker, "current_builder", lambda: "synthetic")
    monkeypatch.setattr(single.docker, "inspect_local", inspect)
    monkeypatch.setattr(subprocess, "run", execute)
    return tags, contents


def seal(root, path, objects):
    local = ledger.read(path)
    target = path.with_suffix(".sealed.json")
    row = SimpleNamespace(receipt=local, objects=objects[local["local_id"]])
    saved = SimpleNamespace(stdout=oci.streamed(row), wait=lambda: 0)
    args = ["seal", "--store", str(root), "--receipt", str(path), "--receipt-sha256", pin(path)[1],
            "--max-tar-bytes", str(2**20), "--min-free-bytes", "0", "--output", str(target)]
    with patch.object(subprocess, "Popen", return_value=nullcontext(saved)), patch.object(sys, "argv", args):
        store.main()
    assert store.StoredImage(root, ledger.read(target)).verify(2**20)["diff_ids_checked"]
    return pin(target)


@pytest.fixture
def site(stage, monkeypatch, tmp_path, capsys, request):
    repo, git = stage.repo, single.build.git
    monkeypatch.setattr(ledger, "ROOT", repo)
    if git(repo, "branch", "--show-current") != "main":
        git(repo, "branch", "-m", "main")
    catalog = ledger.read(repo / single.updates.CATALOG)
    catalog[EXPORT] = dict(catalog[DATA], target="cpu-export")
    engine.write(repo / single.updates.CATALOG, catalog)
    locks = repo / single.updates.LOCKS
    (locks / "lerobot-export.lock.txt").write_bytes((locks / "local.lock.txt").read_bytes().splitlines()[0] + b"\n")
    chart = repo / "config/kubernetes/chart"
    (chart / "templates").mkdir(parents=True, exist_ok=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: sample\nversion: 0.1.0\n")
    (chart / "values.yaml").write_text("{}\n")
    (chart / "templates/unit.yaml").write_text("kind: Test\n")
    git(repo, "add", "--all")
    before = materials.change(repo, "baseline.md")
    roles = [EXPORT, DATA]  # The batch order need not be sorted like the handoff's role set.
    state = ledger.advance(None, dict(revision="r2", images={
        name: dict(source="site/" + name + "@sha256:" + str(i) * 64, source_commit=before,
                   recipe=catalog[name]["dockerfile"] + "#" + catalog[name]["target"])
        for i, name in enumerate(roles, 1)
    }), "none", catalog)
    state_path = tmp_path / "releases.json"
    ledger.write(state_path, state)
    if getattr(request, "param", None) == "chart":
        revision = materials.change(repo, release_chart.CHART + "/templates/new.yaml")
        observed = {"revision": "r2", "configMapUID": "accepted", "imageBindingsDigest": "sha256:" + "a" * 64,
                    "readyPods": {key: ["ready"] for key in ("api", "web", "orchestrator")}}
        observed["appliedChart"] = site_chart.receipt(repo, tmp_path, state["current"], observed, revision,
                                                     release_chart.identity(repo, revision, {}))
        ledger.write(tmp_path / "observed-r2.json", observed)
    commit = materials.change(repo, "local_platform/shared.py")
    layer = b"fixed local input"
    parent = materials.layout(stage.root, streams=[(b"compressed", sha256(layer).hexdigest())])
    inputs = engine.write(stage.order, dict(ledger.read(stage.order), known_bases={parent.ref: parent.record}))
    stage.pin = inputs[1]
    catalog_path, checksum = materials.extend(stage.catalog)
    extension = str(catalog_path), checksum
    bases = {"PYTHON_IMAGE": parent.ref, "EXPORT_PYTHON_IMAGE": parent.ref}
    base_args = ["--python-image", parent.ref, "--export-python-image", parent.ref, "--extend-catalog", *extension]
    common = ["--state", str(state_path), *base_args]
    assert image_handoff.main(["--inputs", inputs[0], "--inputs-sha256", inputs[1], "--expect-main", commit,
                               *common]) == 0
    event = json.loads(capsys.readouterr().out)
    handoff = engine.write(tmp_path / "handoff", event)
    materials.cli(stage, monkeypatch, capsys, *common, "--stage-directory", str(stage.dest),
                  "--min-free-bytes", "0", "--local-bases")
    limits = engine.write(tmp_path / "limits", engine.LIMITS)
    args = ["--commit", commit, "--handoff", *handoff, *common, "--inputs", *inputs, "--limits", *limits,
            "--scratch-directory", str(tmp_path), "--scratch-free-bytes", "0"]
    for role in roles:
        args.extend(["--staged", *pin(stage.dest / (role + ".json")), "10"])
    output, archive = tmp_path / "built", tmp_path / "archive"
    output.mkdir()
    archive.mkdir()
    tags, objects = synthetic_engine(monkeypatch, commit, parent, layer,
                                    distinct_manifest=getattr(request, "param", False))
    assert runner.main([*args, "--build-directory", str(output)]) == 0
    captured = capsys.readouterr()
    if getattr(request, "param", False):
        assert captured.err.count("buildkit-manifest=sha256:" + "b" * 64) == len(roles)
    report = json.loads(captured.out)
    assert report["built"] == roles
    receipts = []
    for role in roles:
        local = output / (role + ".json")
        receipts.append((role, stage.dest / local.name, local, *seal(archive, local, objects)))
    capsys.readouterr()
    options = dict(handoff=handoff, inputs=inputs, limits=limits, bases=bases, extensions=[extension],
                   batch=engine.write(tmp_path / "batch", report), receipts=receipts)
    return SimpleNamespace(repo=repo, commit=commit, path=state_path, options=options, args=args, tags=tags, contents=objects)


def verify(site, **overrides):
    return evidence.verify(site.repo, site.commit, site.path, **{**site.options, **overrides})


@pytest.mark.parametrize("site", ["chart"], indirect=True)
def test_chart_readback_travels_with_the_synthetic_build_and_pinned_release_inputs(site):
    observation = site.path.with_name("observed-r2.json")
    expected = pin(observation)[1]
    event = ledger.read(Path(site.options["handoff"][0]))
    assert event["decision"] == "build" and not event["deployment_paths"]
    assert event["applied_chart"]["observed_sha256"] == expected
    pairs, pins = verify(site, observed_sha256=expected)
    assert len(pairs) == 2 and pins["event_id"] == event["event_id"]
    with pytest.raises(ValueError, match="chart readback"):
        verify(site, observed_sha256="0" * 64)
    observation.write_bytes(observation.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="handoff"):
        verify(site, observed_sha256=expected)


def test_real_receipts_feed_the_offline_release_plan_and_preserve_all_three_byte_hashes(site, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("No engine or live site access during receipt verification")

    monkeypatch.setattr(single.inventory, "snapshot", fail)
    monkeypatch.setattr(single.docker, "inspect_local", fail)
    monkeypatch.setattr(single.docker, "check_build", fail)
    pairs, pins = verify(site)
    assert [stage["role"] for stage, _ in pairs] == [DATA, EXPORT]
    assert str(site.repo.parent) not in json.dumps(pins)
    for role, staged, local, sealed, digest in site.options["receipts"]:
        assert pins["receipts"][role] == dict(staged_sha256=pin(staged)[1], local_sha256=pin(local)[1],
                                              sealed_sha256=digest)
    state = ledger.read(site.path)
    plan = release.assemble(site.repo, state, site.commit, "r3", (), pairs, image_promotion.check_receipt)
    assert plan["images"] == {r["role"]: r["manifest_digest"] for _, r in pairs}
    assert pins["state_sha256"] == pin(site.path)[1] != plan["rebuild"]["state_sha256"]
    assert pins["release_revision"] == "r2" and pins["delivery_epoch"] == "0" * 64


@pytest.mark.parametrize("site", [False, True], indirect=True, ids=["config-only", "distinct-manifest"])
def test_reuse_and_mixed_batches_preserve_their_distinct_capacity_accounting(site, tmp_path, capsys):
    args = site.args.copy()
    for _, _, path, sealed, _ in site.options["receipts"]:
        local = ledger.read(path)
        assert local["schema"] == "sim-platform-local-image.v1" and "manifest_digest" not in local
        assert local["local_id"] == site.tags[local["local_tag"]]
        assert ledger.read(Path(sealed))["manifest_digest"] != "sha256:" + "b" * 64
        args.extend(["--existing", *pin(path)])
    lower = engine.write(tmp_path / "zero", dict.fromkeys(engine.LIMITS, 0))
    offset = args.index("--limits") + 1
    args[offset:offset + 2] = lower
    assert runner.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["decision"] == "reuse" and report["additional_tags"] == report["reserved_bytes"] == 0
    reused = engine.write(tmp_path / "reused", report)
    verify(site, batch=reused, limits=lower)
    assert set(evidence.capacity_targets(reused, lower)) == {DATA, EXPORT}
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    site.tags.pop(report["roles"][EXPORT]["tag"])
    prior = site.options["receipts"][1][2]
    assert runner.main([*site.args, "--existing", *pin(prior), "--build-directory", str(mixed)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["built"] == [EXPORT] and report["reserved_bytes"] == 10
    completed = engine.write(tmp_path / "mixed-report", report)
    verify(site, batch=completed)
    assert evidence.capacity_targets(completed, site.options["limits"]) == {
        name: row["local_id"] for name, row in report["roles"].items()
    }


def test_preseal_inventory_only_counts_completed_batch_configs(site, tmp_path, capsys, monkeypatch):
    from scripts.dev import check_candidate_store as audit

    archive = tmp_path / "archive"
    limits = dict(max_layouts=2, max_role_layouts=1, max_unique_bytes=2**24, max_role_unique_bytes=2**24)
    cli = ["--inventory", "--limits", *engine.write(tmp_path / "store-budget", limits),
           "--build-limits", *site.options["limits"]]
    read = ["--batch", *site.options["batch"]]
    batch = single.pinned(*site.options["batch"])
    monkeypatch.setattr(single.inventory, "snapshot", lambda: pytest.fail("Docker is not required"))
    assert audit.main(["--store", str(archive), *cli, *read]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["batch"]["possible_reuse"] == sorted([DATA, EXPORT])
    assert info["batch"]["batch_sha256"] == site.options["batch"][1]
    assert not info["layer_digests_checked"] and not info["deleted"]

    empty = tmp_path / "empty"
    empty.mkdir()
    budget = engine.write(tmp_path / "single", {**limits, "max_layouts": 1})
    cli[2:4] = budget
    args = ["--store", str(empty), *cli]
    assert audit.main([*args, *read]) == 1
    info = json.loads(capsys.readouterr().out)
    assert info["blockers"] == ["max_layouts"] and info["batch"]["minimum_new_layouts"] == 2
    assert not list(empty.iterdir())

    for change in ({"schema": "sim-platform-cache-batch.v1"}, {"decision": "build"}, {"decision": "hold"},
                   {"roles": {}}, {"deployed": True},
                   {"roles": {name: {**row, "local_id": "invalid"} for name, row in batch["roles"].items()}}):
        data = engine.write(tmp_path / "unverified", {**batch, **change})
        with pytest.raises(SystemExit, match="2"):
            audit.main([*args, "--batch", *data])
    with pytest.raises(SystemExit, match="2"):
        audit.main([*args, *read[:-1], "f" * 64])
    with pytest.raises(SystemExit, match="2"):
        audit.main([*args[:-3], *read])
    assert not list(empty.iterdir())


def test_batch_must_be_one_successful_readback_for_every_role(site, tmp_path):
    report = single.pinned(*site.options["batch"])
    attempts = [
        {"decision": "hold"}, {"decision": "build"}, {"event_id": None}, {"event_id": "1" * 64},
        {"source_commit": "1" * 40}, {"inputs_sha256": "1" * 64}, {"limits_sha256": "2" * 64},
        {"deployed": 0}, {"additional_tags": True}, {"reserved_bytes": 10}, {"blockers": ["role-held"]},
        {"roles": {DATA: report["roles"][DATA]}}, {"built": [DATA]}, {"built": [EXPORT, DATA, DATA]},
        {"built": [DATA, EXPORT]},
    ]
    current = report["roles"][DATA]
    for update in [
        {"decision": "hold"}, {"decision": "reuse"}, {"verified": 1}, {"verified": False}, {"built": False},
        {"peak_bytes": True}, {"deployed": True}, {"role": EXPORT}, {"source_commit": "3" * 40},
        {"blockers": ["post-build-capacity"]}, {"tag": current["tag"].replace(":build-", ":check-warm-")},
        {"local_id": engine.OTHER}, {"limits_sha256": "4" * 64}, {"receipt_sha256": "4" * 64},
        {"staged_sha256": "4" * 64}, {"counters": dict(current["counters"], ids=True)},
        {"counters": dict(current["counters"], docker_free_bytes=0)}, {"build_check": {}},
    ]:
        attempts.append({"roles": {**report["roles"], DATA: {**current, **update}}})
    for update in attempts:
        with pytest.raises(ValueError):
            verify(site, batch=engine.write(tmp_path / "modified", {**report, **update}))
    broken = deepcopy(report)
    del broken["roles"][DATA]["receipt_sha256"]
    with pytest.raises(ValueError, match="Missing or malformed"):
        verify(site, batch=engine.write(tmp_path / "partial", broken))
    path = Path(site.options["batch"][0])
    data = b'{"built":[],' + path.read_bytes()[1:]
    path.write_bytes(data)
    with pytest.raises(ValueError, match="Duplicate"):
        verify(site, batch=pin(path))


def test_local_and_sealed_evidence_cannot_be_swapped_even_with_new_file_hashes(site, tmp_path):
    first, second = site.options["receipts"]
    role, stage_path, local_path, sealed_path, sealed_hash = first
    for selection in ([first], [first, first], [first, second, first], [(DATA, *first[1:]), second]):
        with pytest.raises(ValueError):
            verify(site, receipts=selection)
    indirect = tmp_path / "link"
    indirect.symlink_to(local_path)
    pending = tmp_path / (single.inventory.PENDING + "interrupted")
    pending.mkdir()
    hidden = pending / "local.json"
    hidden.write_bytes(local_path.read_bytes())
    for supplied in (indirect, hidden, second[2]):
        with pytest.raises(ValueError):
            verify(site, receipts=[(role, stage_path, supplied, sealed_path, sealed_hash), second])
    local = ledger.read(local_path)
    sealed = ledger.read(Path(sealed_path))
    for update in [
        {"schema": single.HELD}, {"local_oci": "another"}, {"manifest_digest": local["local_id"]},
        {"build_check": {}}, {"local_tag": "other"}, {"role": DATA}, {"local_id": engine.OTHER},
        {"source_commit": "b" * 40}, {"local_bases": {}}, {"base_images": {}},
    ]:
        altered = engine.write(tmp_path / "altered", {**sealed, **update})
        with pytest.raises(ValueError):
            verify(site, receipts=[(role, stage_path, local_path, *altered), second])
    for update in [{"schema": single.HELD}, {"build_check": {}}, {"manifest_digest": sealed["manifest_digest"]}]:
        fake = engine.write(tmp_path / "not-normal", {**local, **update})
        report = single.pinned(*site.options["batch"])
        report["roles"][role]["receipt_sha256"] = fake[1]
        with pytest.raises(ValueError):
            verify(site, batch=engine.write(tmp_path / "rehashed", report),
                   receipts=[(role, stage_path, fake[0], sealed_path, sealed_hash), second])


def test_matching_but_changed_staged_local_and_sealed_records_still_need_the_original_inputs(site, tmp_path):
    first, second = site.options["receipts"]
    role, stage_path, local_path, sealed_path, _ = first
    for field in ("base", "catalog", "objects", "binding", "wheels", "mirror", "recipe", "check", "archive"):
        staged = ledger.read(stage_path)
        if field == "base":
            staged["base_images"]["PYTHON_IMAGE"] = "elsewhere@sha256:" + "4" * 64
        elif field == "catalog":
            staged["material_catalog"]["sha256"] = "0" * 64
        elif field == "objects":
            staged["material_catalog"]["objects"] = []
        elif field == "binding":
            next(iter(staged["local_bases"]["bindings"].values()))["config"] = engine.IDENT
        elif field == "wheels":
            staged["local_wheels"]["runtime"].clear()
        elif field == "mirror":
            staged["build_mirrors"] = {}
        elif field == "recipe":
            staged["dockerfile_sha256"] = "a" * 64
        elif field == "archive":
            staged["archive"] = "unexpected"
        else:
            staged["build_check"] = {"namespace": "warm"}
        changes = {k: v for k, v in staged.items() if k not in single.MARKERS}
        changes["local_tag"] = single.expected_tag(site.repo, staged)
        a = engine.write(tmp_path / "new-stage", staged)
        b = engine.write(tmp_path / "new-local", {**ledger.read(local_path), **changes})
        c = engine.write(tmp_path / "new-seal", {**ledger.read(Path(sealed_path)), **changes})
        report = single.pinned(*site.options["batch"])
        report["roles"][role].update(staged_sha256=a[1], receipt_sha256=b[1], tag=changes["local_tag"])
        with pytest.raises(ValueError):
            verify(site, batch=engine.write(tmp_path / "modified-report", report),
                   receipts=[(role, a[0], b[0], *c), second])


def test_recheck_authority_and_receipt_bytes_without_following_a_moved_main(site, tmp_path):
    for key in ("batch", "handoff", "inputs", "limits"):
        with pytest.raises(ValueError):
            verify(site, **{key: (site.options[key][0], "1" * 64)})
    with pytest.raises(ValueError):
        verify(site, extensions=[])
    with pytest.raises(ValueError):
        verify(site, bases={})
    first = deepcopy(site)
    first.path = tmp_path / "copy/releases.json"
    materials.save(first.path, site.path.read_bytes())
    with pytest.raises(ValueError):
        verify(first)
    original = site.path.read_bytes()
    site.path.write_bytes(original + b"\n")
    with pytest.raises(ValueError):
        verify(site)
    site.path.write_bytes(original)
    materials.change(site.repo, "docs/later.md")
    with pytest.raises(ValueError, match="main"):
        verify(site)


def test_delivery_epoch_is_bound_to_the_entire_handoff_and_batch(site, tmp_path, monkeypatch):
    original = single.pinned(*site.options["handoff"])
    report = single.pinned(*site.options["batch"])
    for epoch in ("a" * 64, "A" * 64, "0" * 63):
        latest = dict(original, delivery_epoch=epoch)
        del latest["event_id"]
        latest["event_id"] = release.fingerprint(latest)
        monkeypatch.setattr(image_handoff, "review", lambda *a, **kw: latest)
        with pytest.raises(ValueError):
            verify(site)
        updated = dict(handoff=engine.write(tmp_path / "next-handoff", latest))
        with pytest.raises(ValueError):
            verify(site, **updated)
        updated["batch"] = engine.write(tmp_path / "next-batch", dict(report, event_id=latest["event_id"]))
        if epoch == "a" * 64:
            _, pins = verify(site, **updated)
            assert pins["delivery_epoch"] == epoch and pins["event_id"] == latest["event_id"]
        else:
            with pytest.raises(ValueError, match="epoch"):
                verify(site, **updated)
