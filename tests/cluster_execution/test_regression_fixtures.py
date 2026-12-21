"""Panda comes from its exact Git tree. Selected ManiSkill methods need both the wheel and profile pins."""

from hashlib import sha256
import json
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
