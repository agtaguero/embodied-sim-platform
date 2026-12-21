"""Prepare a real, pinned three-role batch with synthetic Docker and no release or cluster."""

from base64 import b64encode
from hashlib import sha256, sha512
import json
from pathlib import Path

import pytest

from scripts.dev import plan_image_release as plans, release_inventory as ledger
from . import test_site_build_evidence as completed


batch, stage = completed.batch, completed.stage
materials, engine = completed.materials, completed.engine
build = completed.single.build
ROLES = ("control", "web", "worker-data")


def test_pilot_rejects_noncanonical_staging_before_a_result_tag_is_reserved(pilot):
    for role, stage, *_ in pilot["receipts"]:
        staged = ledger.read(stage)
        changed = dict(staged, archive="extra")
        with pytest.raises(ValueError, match="Unexpected staged"):
            completed.single.inspect_stage(pilot["root"], changed, pilot["inputs"], [])
        if role == "web":
            del staged["target"]
        else:
            staged["local_releases"] = {}
        with pytest.raises(ValueError, match="Unexpected staged"):
            completed.single.inspect_stage(pilot["root"], staged, pilot["inputs"], [])
        with pytest.raises(ValueError, match="Unexpected native"):
            completed.single.inspect_stage(pilot["root"], dict(ledger.read(stage), native={"extra": 1}),
                                           pilot["inputs"], [])


@pytest.fixture
def pilot(stage, monkeypatch, tmp_path, capsys):
    # Review and Chart consumers run real offline tools after the simulated build.
    with monkeypatch.context() as engine_patch:
        return build_pilot(stage, monkeypatch, tmp_path, capsys, engine_patch=engine_patch)


def build_pilot(stage, monkeypatch, tmp_path, capsys, *, engine_patch):
    """Keep the same synthetic engine available for the full build and any subsequent solves."""
    repo, updates = stage.repo, completed.single.updates
    monkeypatch.setattr(ledger, "ROOT", repo)
    parent = materials.layout(stage.root, streams=[(b"compressed", sha256(b"shared layer").hexdigest())])
    stage.args[1] = parent.ref
    repo_catalog = ledger.read(repo / updates.CATALOG)
    repo_catalog["web"] = {"dockerfile": updates.IMAGES + "Dockerfile.web"}
    repo_catalog["control"] = dict(repo_catalog["worker-data"], target="control")
    engine.write(repo / updates.CATALOG, repo_catalog)
    packages = ledger.read(stage.catalog)
    for key, lock in (("db", "postgres"), ("bucket", "artifacts")):
        payload = key.encode()
        digest = sha256(payload).hexdigest()
        path = f"blobs/sha256/{digest[:2]}/{digest}"
        materials.save(stage.root / path, payload)
        packages["objects"][digest] = {"path": path, "bytes": len(payload)}
        packages["items"][key] = dict(kind="wheel", state="cached", filename=f"{key}-1-py3-none-any.whl",
                                      blob_sha256=digest, expected_sha256=digest)
        (repo / updates.LOCKS / (lock + ".lock.txt")).write_text(f"{key}==1 --hash=sha256:{digest}\n")
    tar = b"node"
    digest, npm = sha256(tar).hexdigest(), sha512(tar)
    path = f"blobs/sha256/{digest[:2]}/{digest}"
    materials.save(stage.root / path, tar)
    packages["objects"][digest] = {"path": path, "bytes": len(tar)}
    packages["items"]["tar"] = dict(kind="npm", state="cached", expected_sha512=npm.hexdigest(), blob_sha256=digest)
    order = dict(ledger.read(stage.order), known_bases={parent.ref: parent.record})
    order["catalog_sha256"] = materials.save(stage.catalog, materials.raw(packages))
    stage.pin = materials.save(stage.order, materials.raw(order))
    materials.save(repo / "apps/web/package-lock.json", materials.raw({"packages": {"node_modules/demo": {
        "version": "1.0.0", "resolved": "https://registry.npmjs.org/demo/-/demo-1.0.0.tgz",
        "integrity": "sha512-" + b64encode(npm.digest()).decode(),
    }}}))
    engine.write(repo / "config/version.json", {})
    build.git(repo, "add", "--all")
    commit = materials.change(repo, "docs/initial.md")
    roles = [arg for name in ROLES for arg in ("--role", name)]
    materials.cli(stage, monkeypatch, capsys, *stage.args, "--local-bases", "--node-image", parent.ref,
                  "--web-image", parent.ref, *roles)
    limits = engine.write(tmp_path / "limits", dict(engine.LIMITS, reserve_bytes=0))
    inputs = str(stage.order), stage.pin
    args = ["--initial", "--commit", commit, "--inputs", *inputs, "--limits", *limits,
            "--scratch-directory", str(tmp_path), "--scratch-free-bytes", "0"]
    for role in reversed(ROLES):
        args.extend(["--staged", *completed.pin(stage.dest / (role + ".json")), "10"])
    output, archive = tmp_path / "built", tmp_path / "oci"
    output.mkdir()
    archive.mkdir()
    _, objects = completed.synthetic_engine(engine_patch, commit, parent, b"shared layer")
    assert completed.runner.main([*args, "--build-directory", str(output)]) == 0
    report = json.loads(capsys.readouterr().out)
    receipts = []
    for role in reversed(ROLES):
        local = output / (role + ".json")
        receipts.append((role, stage.dest / local.name, local, *completed.seal(archive, local, objects)))
    capsys.readouterr()
    return dict(root=repo, commit=commit, store=archive, receipts=receipts, inputs=inputs, limits=limits,
                batch=engine.write(tmp_path / "batch", report), max_tar_bytes=12,
                bases={k: parent.ref for k in ("PYTHON_IMAGE", "NODE_IMAGE", "WEB_IMAGE")})


def test_can_review_fresh_batch_without_main_event_or_cluster(pilot, monkeypatch, capsys):
    from scripts.dev import review_cpu_pilot as cpu

    def forbidden(*args, **kwargs):
        pytest.fail("Initial review cannot use the existing site, Docker, network or an accepted main event")

    monkeypatch.setattr(completed.image_handoff, "review", forbidden)
    monkeypatch.setattr(completed.single.inventory, "snapshot", forbidden)
    monkeypatch.setattr(completed.single.docker, "inspect_local", forbidden)
    report = cpu.review(**pilot)
    plan = report["plan"]
    assert set(plan) == {"revision", "images", "rebuild"} and "delivery" not in plan["rebuild"]
    assert plan["revision"] == "r1" and sorted(plan["images"]) == list(ROLES)
    assert set(plans.verify_plan(pilot["root"], None, plan)) == set(ROLES)
    assert report["status"] == "review-required" and report["qualified"] is report["deployed"] is False
    assert report["oci"]["layer_references"] == 3 and report["oci"]["unique_layers"] == 1
    assert report["oci"]["unique_expanded_bytes"] == 12 and report["oci"]["diff_ids_checked"]
    assert report["plan_fingerprint"] == plans.fingerprint(plan)
    assert str(pilot["root"].parent) not in json.dumps(report)
    args = ["--store", str(pilot["store"]), "--commit", pilot["commit"], "--max-tar-bytes", "12"]
    for key in ("inputs", "limits", "batch"):
        args.extend(["--" + key, *pilot[key]])
    for key, value in pilot["bases"].items():
        args.extend(["--" + key.lower().replace("_", "-"), value])
    for role, *files in pilot["receipts"]:
        args.extend(["--role-receipt", role, *map(str, files)])
    assert cpu.main(args) == 0
    assert json.loads(capsys.readouterr().out) == report


def test_rejects_wrong_event_receipts_role_set_materials_and_oci(pilot, tmp_path):
    from scripts.dev import review_cpu_pilot as cpu

    def reject(**change):
        with pytest.raises(ValueError):
            cpu.review(**{**pilot, **change})

    receipt = pilot["receipts"]
    reject(receipts=receipt[:-1])
    reject(receipts=receipt + receipt[:1])
    reject(receipts=[receipt[0], ("other", *receipt[1][1:]), receipt[2]])
    reject(commit="HEAD")
    reject(limits=(pilot["limits"][0], "a" * 64))
    reject(bases=dict(pilot["bases"], WEB_IMAGE="wrong.invalid/site@sha256:" + "1" * 64))
    reject(max_tar_bytes=None)
    reject(max_tar_bytes=11)
    original = ledger.read(Path(pilot["batch"][0]))
    for i, override in enumerate(({"event_id": "a" * 64}, {"deployed": True}, {"decision": "hold"})):
        reject(batch=engine.write(tmp_path / f"changed{i}", dict(original, **override)))
    reject(receipts=[(*receipt[0][:3], *receipt[1][3:]), *receipt[1:]])
    for field in (1, 2, 3):
        path = Path(receipt[0][field])
        before = path.read_bytes()
        path.write_bytes(before + b" ")
        reject()
        path.write_bytes(before)
    # Corrupt the actual shared layer, retaining its size and aliases.
    candidates = list((pilot["store"] / "blobs/sha256").glob("*/*"))
    layer = next(p for p in candidates if p.read_bytes().startswith(b"\x1f\x8b"))
    layer.write_bytes(b"x" * layer.stat().st_size)
    reject()
