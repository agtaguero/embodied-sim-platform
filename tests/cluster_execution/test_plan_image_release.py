"""Exercise the real offline receipt pipeline with synthetic package bytes and a fake Docker boundary."""

from argparse import Namespace
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256, sha512
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.dev import build_capability_image as build, image_promotion as flow
from scripts.dev import plan_image_release as release, plan_image_updates as updates, release_inventory as inventory
from . import test_plan_image_updates as plans

repo = plans.repo
BASE = "registry.invalid/runtime@sha256:" + "b" * 64
WHEEL = "sample-1.0-py3-none-any.whl"
DATA = "worker-data"


@pytest.fixture
def builder(repo, monkeypatch, capsys, isolated_engine_lock):
    raw = b"example"
    npm = sha512(raw).hexdigest()
    files = {key + "/placeholder": "" for key in build.COMMON}
    for name in ("Dockerfile.web", "Dockerfile.platform", "Dockerfile.native"):
        path = updates.IMAGES + name
        files[path] = (build.ROOT / path).read_text()
    descriptor = inventory.read(repo / updates.CAPTURE)
    descriptor["base_image"] = BASE
    checksum = sha256(raw).hexdigest()
    for entry, content in [
        (descriptor["runtimes"][0], "sample==1.0 --hash=sha256:" + checksum),
        (descriptor["system_packages"], json.dumps({"schema": "sim-platform-debian-packages.v1", "packages": [
            {"url": "https://deb.debian.org/sample.deb", "size": len(raw), "sha256": checksum},
        ]})),
    ]:
        files[updates.native_lock_path(updates.CAPTURE, entry)] = content
        entry["lock_sha256"] = sha256(content.encode()).hexdigest()
    files.update({
        updates.CAPTURE: json.dumps(descriptor),
        updates.LOCKS + "local.lock.txt": (
            "sample==1.0 --hash=sha256:" + sha256(raw).hexdigest()
            + "\nextra==1 --hash=sha256:" + checksum + "\ntools==1 --hash=sha256:" + "2" * 64
        ),
        updates.LOCKS + "platform-roles.json": json.dumps({
            "runtime": ["sample"], "resource": ["extra"], "development": ["tools"]
        }),
        "apps/web/package-lock.json": json.dumps({"packages": {"node_modules/example": {
            "resolved": "https://registry.npmjs.org/example/-/example-1.0.0.tgz",
            "integrity": "sha512-" + b64encode(bytes.fromhex(npm)).decode()
        }}}),
        "config/version.json": "{}",
    })
    plans.commit(repo, **files)
    cache = repo / "test-cache"
    source = cache / "_cacache/content-v2/sha512" / npm[:2] / npm[2:4] / npm[4:]
    source.parent.mkdir(parents=True)
    source.write_bytes(raw)
    for name in (WHEEL, "extra-1-py3-none-any.whl", "sample.deb"):
        (cache / name).write_bytes(raw)
    (repo / ".git/info").mkdir(exist_ok=True)
    (repo / ".git/info/exclude").write_text("/test-cache/\n")
    monkeypatch.setattr(inventory, "ROOT", repo)
    monkeypatch.setattr(build, "ROOT", repo)
    inspect, run = subprocess.check_output, subprocess.run

    def fake_inspect(cmd, **kw):
        if cmd[0] != "docker":
            return inspect(cmd, **kw)
        if cmd[1:3] == ["buildx", "inspect"]:
            return "Name: trial\nDriver: docker\nNodes:\nName: trial0\n"
        assert cmd[1:3] == ["image", "inspect"]
        return "linux/amd64" if cmd[-1] == BASE else "sha256:" + "1" * 64

    def fake_build(cmd, **kw):
        if cmd[0] != "docker":
            return run(cmd, **kw)
        if cmd[1:3] == ["image", "inspect"]:
            assert cmd[-2] == "--" and cmd[-1].startswith("sim-platform-build/")
            return subprocess.CompletedProcess(cmd, 1, "", "No such image")
        assert cmd[1:3] == ["buildx", "build"] and "--network=none" in cmd
        tag = cmd[cmd.index("--tag") + 1]
        Path(cmd[cmd.index("--metadata-file") + 1]).write_text(json.dumps({
            "containerimage.digest": "sha256:" + sha256(tag.encode()).hexdigest()
        }))

    monkeypatch.setattr(subprocess, "check_output", fake_inspect)
    monkeypatch.setattr(subprocess, "run", fake_build)

    def pair(capability="cpu-data"):
        args = {
            "cpu-data": ["--python-image", BASE, "--wheelhouse", str(cache)],
            "native": ["--native-build", updates.CAPTURE, "--wheelhouse", str(cache), "--deb-cache", str(cache)],
            "web": ["--node-image", BASE, "--web-image", BASE, "--npm-cache", str(cache)],
        }[capability]
        result = []
        for option in ("--check-materials", "--offline"):
            receipt = cache / (capability + option + str(len(list(cache.iterdir()))) + ".json")
            monkeypatch.setattr(sys, "argv", ["builder", capability, option, *args, "--receipt", str(receipt)])
            build.main()
            result.append(inventory.read(receipt))
        capsys.readouterr()
        return result

    return pair


def initial(repo, *pairs, roles=(DATA,)):
    return release.assemble(repo, None, "HEAD", "r1", roles, pairs, flow.check_receipt)


def test_local_manifest_is_an_output_bound_to_the_final_receipt(repo, builder):
    staged, candidate = builder()
    local = dict(candidate, schema="sim-platform-local-image.v1")
    del local["manifest_digest"]
    with pytest.raises(ValueError, match="complete offline build"):
        initial(repo, (staged, local))
    sealed = dict(candidate, local_oci=flow.local_image_store.MARKER)
    plan = initial(repo, (staged, sealed))
    changes = release.verify_plan(repo, None, plan)
    release.verify_receipt(repo, plan, sealed, changes)
    with pytest.raises(ValueError, match="Candidate receipt"):
        release.verify_receipt(repo, plan, candidate, changes)
    with pytest.raises(ValueError, match="sealed local OCI"):
        initial(repo, (staged, dict(candidate, local_oci="other")))


def proof(pair):
    receipt = pair[1]
    role, digest, recipe = flow.check_receipt(receipt, inventory.read(build.ROOT / updates.CATALOG))
    return {"role": role, "digest": digest, "recipe": recipe, "podUID": "pod", "receipt": receipt,
            "jobUID": "job", "container": "test", "imageID": digest, "podImages": {"pod": digest}}


def test_two_builds_then_web_only_change_uses_confirmed_baseline(repo, builder, monkeypatch, capsys):
    data, web = builder(), builder("web")
    catalog = inventory.read(repo / updates.CATALOG)
    plan = initial(repo, data, web, roles=(DATA, "web"))
    proofs = {DATA: proof(data), "web": proof(web)}
    with pytest.raises(ValueError, match="verified Job"):
        flow.proposed(None, plan, "none", catalog, lambda key, digest: {**proofs[key], "podImages": {}})
    state = flow.proposed(None, plan, "none", catalog, lambda key, digest: proofs[key])
    old = deepcopy(state)
    with pytest.raises(ValueError, match="No image"):
        release.assemble(repo, state, "HEAD", "r2", [], [], flow.check_receipt)
    commit = plans.commit(repo, **{"apps/web/src/main.ts": "new"})
    web = builder("web")
    site = {"stateDirectory": str(repo), "candidateDirectory": str(repo / "test-cache" / "stage")}
    path = repo / "releases.json"
    inventory.write(path, state)
    args = Namespace(receipt=repo / "build.json", for_plan=repo / "plan.json")
    inventory.write(args.receipt, web[1])
    inventory.write(repo / "stage.json", web[0])
    monkeypatch.setattr(sys, "argv", [
        "plan", "--state", str(path), "--commit", commit, "--revision", "r2",
        "--pair", str(repo / "stage.json"), str(args.receipt),
    ])
    release.main()
    update = json.loads(capsys.readouterr().out)
    assert set(update["rebuild"]["builds"]) == {"web"} and update["images"][DATA] == plan["images"][DATA]
    inventory.write(args.for_plan, update)
    calls = []
    monkeypatch.setattr(flow, "stage", lambda *a, **kw: calls.append(a[1]["role"]))
    flow.stage_record(site, args, catalog)
    assert calls == ["web"]
    accepted = flow.proposed(state, update, "r1", catalog, lambda *_: proof(web))
    assert accepted["current"]["images"][DATA] == state["current"]["images"][DATA]
    assert accepted["current"]["images"]["web"]["source_commit"] == commit and state == old
    wrong = deepcopy(web)
    wrong[1]["local_id"] = "sha256:" + "7" * 64
    inventory.write(args.receipt, wrong[1])
    with pytest.raises(ValueError, match="Candidate receipt"):
        flow.stage_record(site, args, catalog)
    assert calls == ["web"]
    with pytest.raises(ValueError, match="Candidate receipt"):
        flow.proposed(state, update, "r1", catalog, lambda *_: proof(wrong))
    with pytest.raises(ValueError, match="descend"):
        release.required(repo, web[1]["source_commit"] + "^", accepted, ())
    with pytest.raises(ValueError, match="Replan"):
        release.verify_plan(repo, accepted, update)
    update["images"][DATA] = "sha256:" + "8" * 64
    with pytest.raises(ValueError, match="only the required"):
        release.verify_plan(repo, state, update)


@pytest.mark.parametrize("command", [release, updates])
def test_pending_journal_alias_is_rejected_before_any_planning(repo, monkeypatch, capsys, command):
    pending = repo / "pending.json"
    pending.write_text("not an inventory")
    alias = repo / "releases.json"
    alias.symlink_to(pending)
    args = ["plan", "--state", str(alias), "--commit", "HEAD"]
    if command is release:
        args.extend(["--revision", "r2", "--pair", "a", "b"])
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit, match="2"):
        command.main()
    assert "ordinary accepted release" in capsys.readouterr().err


def test_unmatched_or_stale_builds_never_form_a_release(repo, builder):
    pair = builder()
    with pytest.raises(ValueError, match="Missing required builds: web"):
        initial(repo, pair, roles=(DATA, "web"))
    with pytest.raises(ValueError, match="duplicate"):
        initial(repo, pair, pair)
    with pytest.raises(ValueError, match="Unexpected"):
        initial(repo, pair, roles=("web",))
    with pytest.raises(ValueError, match="held roles"):
        initial(repo, roles=("bench-robodojo",))
    for role in ("bench-libero", "policy-openvla-oft"):
        with pytest.raises(ValueError, match=f"Missing required builds: {role}"):
            initial(repo, roles=(role,))
    with pytest.raises(ValueError, match="List every"):
        initial(repo, pair, roles=(DATA, DATA))
    stage, receipt = pair
    with pytest.raises(ValueError, match="material staging"):
        initial(repo, (receipt, receipt))
    with pytest.raises(ValueError, match="Staged inputs"):
        initial(repo, ({**stage, "base_images": {"PYTHON_IMAGE": BASE + "a"}}, receipt))
    with pytest.raises(ValueError, match="offline build"):
        initial(repo, (stage, {**receipt, "build_check": {}}))
    with pytest.raises(ValueError, match="Candidate tag"):
        initial(repo, (stage, {**receipt, "local_tag": receipt["local_tag"] + "1"}))
    plans.commit(repo, **{"local_platform/image.py": "now stale"})
    with pytest.raises(ValueError, match="offline build"):
        initial(repo, pair)


def test_native_runtime_and_system_both_use_committed_locks(repo, builder):
    pair = builder("native")
    role = "worker-mujoco"
    plan = initial(repo, pair, roles=(role,))
    assert set(plan["images"]) == {role}
    release.verify_packages(repo, pair[1], role, inventory.read(repo / updates.CATALOG)[role])
    for key, expected in [("wheel", "unverified staged wheel"), ("system", "package digests")]:
        wrong = deepcopy(pair[1])
        if key == "wheel":
            wrong["native"]["runtimes"][0]["staged_wheels"].clear()
        else:
            wrong["local_releases"]["debian_sha256"].clear()
        with pytest.raises(ValueError, match=expected):
            release.verify_packages(repo, wrong, role, inventory.read(repo / updates.CATALOG)[role])


def test_matching_forged_package_lists_still_need_the_committed_locks(repo, builder):
    for capability, edit, error in [
        ("cpu-data", {"local_wheels": {"runtime": {WHEEL: "9" * 64}}}, "unverified staged wheel"),
        ("cpu-data", {"local_wheels": {"runtime": {}}}, "unverified staged wheel"),
        ("cpu-data", {"platform_lock_sha256": {}}, "group locks"),
        ("web", {"local_releases": {"npm_sha512": []}}, "package digests"),
        ("web", {"base_images": {"NODE_IMAGE": BASE}}, "base image set"),
    ]:
        stage, receipt = builder(capability)
        stage.update(edit)
        receipt.update(edit)
        inputs = {k: v for k, v in stage.items() if k not in {"schema", "base_images_checked", "target_interpreter_checked"}}
        receipt["local_tag"] = receipt["local_tag"][:-12] + release.fingerprint(inputs)[:12]
        with pytest.raises(ValueError, match=error):
            initial(repo, (stage, receipt), roles=(receipt["role"],))
