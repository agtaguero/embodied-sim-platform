"""Panda comes from its exact Git tree. Selected ManiSkill methods need both the wheel and profile pins."""

from hashlib import sha256
import json
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import regression_fixtures as fixture
from .test_plan_image_updates import commit


def test_portable_fixture_only_contains_verified_files(tmp_path, monkeypatch):
    panda = tmp_path / "panda"
    repo = tmp_path / "platform"
    for root in (panda, repo):
        root.mkdir()
        fixture.build.git(root, "init", "--quiet", "--template=")
    entry = fixture.PANDA + "/panda.xml"
    revision = commit(panda, **{entry: "xml", "other/robot.xml": "unrelated"})
    monkeypatch.setattr(fixture, "PANDA_REVISION", revision)
    monkeypatch.setattr(fixture.build, "ROOT", repo)
    (panda / entry).write_text("uncommitted")
    wheel = tmp_path / "wheel"
    hashes = {name: sha256(name.encode()).hexdigest() for names in fixture.SOURCES.values() for name in names}
    with ZipFile(wheel, "x") as package:
        for name in [*hashes, "extra.py"]:
            package.writestr("mani_skill/" + name, name)
    digest = sha256(wheel.read_bytes()).hexdigest()
    inputs = {fixture.LOCK: "mani-skill==1 --hash=sha256:" + digest}
    for task in fixture.SOURCES:
        profile = "config/generation/maniskill-ppo-profiles/native_ppo_" + task + ".json"
        inputs[profile] = json.dumps({"native_sha256": hashes})
    head = commit(repo, **inputs)
    target = tmp_path / "empty"
    receipt = fixture.prepare(panda, wheel, target)
    files = {str(p.relative_to(target / "fixtures")): p.read_bytes()
             for p in (target / "fixtures").rglob("*") if p.is_file()}
    assert files == {entry: b"xml", **{fixture.PACKAGE + "/" + p: p.encode() for p in hashes}}
    assert receipt["source_commit"] == head and receipt["panda_revision"] == revision
    assert receipt["files"] == {p: sha256(raw).hexdigest() for p, raw in files.items()}
    with pytest.raises(ValueError, match="new absolute"):
        fixture.prepare(panda, wheel, target)
    commit(repo, **{profile: json.dumps({"native_sha256": dict.fromkeys(hashes, "a" * 64)})})
    with pytest.raises(ValueError, match="task profile"):
        fixture.prepare(panda, wheel, tmp_path / "changed")
    wheel.write_bytes(b"wrong bytes")
    with pytest.raises(ValueError, match="generation lock"):
        fixture.prepare(panda, wheel, tmp_path / "wrong")
    assert not (tmp_path / "changed").exists() and not (tmp_path / "wrong").exists()


@pytest.mark.parametrize("fault", ["absent", "disagree", "stale", "ok"])
def test_software_gate_pins_both_references_and_excludes_unneeded_sources(tmp_path, monkeypatch, fault):
    upstream = fixture.openpi_sources
    twin = "scripts/eval_policy_xpolicylab.py"
    repo = tmp_path / "reference"
    repo.mkdir()
    fixture.build.git(repo, "init", "--quiet", "--template=")
    commit_id = commit(repo, **{twin: "pinned", "unreferenced.py": "do not copy"})
    (repo / twin).write_text("uncommitted")

    def read(name):
        return (fixture.build.ROOT / name).read_bytes()

    def repository(name, revision):
        assert (name, revision) == ("robotwin-evaluation-source", commit_id)
        return repo

    def simulate_protocol(read, protocol, name):
        source = original(read, protocol, name)
        if name == "robotwin":
            payload = b"uncommitted" if fault == "stale" or (fault == "disagree" and protocol.endswith("v4")) else b"pinned"
            source.update(revision=commit_id, files=[{"path": twin, "sha256": sha256(payload).hexdigest()}])
        return source

    def repack(root, pin, spec, *, include):
        assert root == tmp_path and pin == recipe["build_inputs"][0]["sha256"]
        return {name: name.encode() for name in include | {"pyproject.toml", "uv.lock", "demo/extra.py"}}

    recipe = json.loads(read("config/runtime-specs/robocasa/evaluation-image-build.json"))
    store = SimpleNamespace(root=tmp_path, repository=repository, blob=lambda pin: tmp_path / pin,
                            indexes_build_input=lambda row: fault != "absent" and row in recipe["build_inputs"])
    original = upstream.protocol_source
    monkeypatch.setattr(upstream, "protocol_source", simulate_protocol)
    monkeypatch.setattr(upstream, "fork_files", repack)
    monkeypatch.setattr(upstream, "original_receipt", lambda *args: b"verified elsewhere")
    if fault != "ok":
        reason = {"absent": "Unindexed", "disagree": "disagree", "stale": "differs from"}[fault]
        with pytest.raises(ValueError, match=reason):
            fixture.evaluator_files(read, store)
        return
    files = fixture.evaluator_files(read, store)
    assert files.pop("robotwin-source/" + twin) == b"pinned"
    source = json.loads(read("config/runtime-specs/policy-pi05-robocasa/source.json"))
    expected = {item["path"] for item in source["files"] if item["path"].startswith("packages/openpi-client/src/")}
    expected.add(upstream.ENTRY)
    assert files == {"openpi-robocasa-source/" + name: name.encode() for name in expected}
