"""Exercise a real tiny OCI layout and independent Debian and wheel inputs without Docker."""

import gzip
from hashlib import sha256
import json
from pathlib import Path

import pytest

from scripts.dev import regression_materials as kit
from . import test_check_offline_build as checks
from .test_plan_image_updates import commit


batch = checks.batch


@pytest.fixture
def materials(batch):
    data = b"layer"
    image = checks.layout(batch.root, streams=[(gzip.compress(data, mtime=0), sha256(data).hexdigest())])
    digest = sha256(b"deb").hexdigest()
    path = "blobs/sha256/" + digest[:2] + "/" + digest
    checks.save(batch.root / path, b"deb")
    catalog = json.loads(batch.catalog.read_bytes())
    catalog["objects"][digest] = {"path": path, "bytes": 3}
    catalog["items"]["lib"] = dict(state="cached", kind="deb", blob_sha256=digest, expected_sha256=digest)
    tool = sha256(b"test-tool").hexdigest()
    extra = "blobs/sha256/" + tool[:2] + "/" + tool
    batch.tool = batch.root / extra
    checks.save(batch.tool, b"test-tool")
    catalog["objects"][tool] = {"path": extra, "bytes": 9}
    catalog["items"]["xz"] = dict(state="cached", kind="deb", blob_sha256=tool, expected_sha256=tool)
    # Build-only parents use digest keys. An additive extension must preserve them verbatim.
    catalog["items"] = {r["kind"] + ":sha256:" + r["blob_sha256"]: r for r in catalog["items"].values()}
    index = json.loads(batch.order.read_bytes())
    index["catalog_sha256"] = checks.save(batch.catalog, checks.raw(catalog))
    index["known_bases"] = {image.ref: image.record}
    batch.pin = checks.save(batch.order, checks.raw(index))
    package = dict(sha256=digest, size=3, name="lib", url="https://deb.debian.org/test.deb")
    attrs = dict(schema="sim-platform-debian-packages.v1", distribution="debian", codename="bookworm",
                 architecture="amd64")
    contents = json.dumps(dict(attrs, packages=[package]))
    utility = dict(package, sha256=tool, name="xz-utils", size=9, url="https://deb.debian.org/xz.deb")
    lock = dict(lock="system.json", lock_sha256=sha256(contents.encode()).hexdigest())
    recipe = json.dumps(dict(base_image=image.ref, system_packages=lock))
    line = "foo==1 --hash=sha256:" + batch.path.name
    files = {name: name for name in kit.TOOLS}
    files[kit.TOOL_LOCK] = json.dumps(dict(attrs, packages=[utility]))
    files.update({"config/requirements/" + key + ".lock.txt": line for key in kit.LOCKS})
    files.update({kit.DESCRIPTOR: recipe, kit.updates.native_lock_path(kit.DESCRIPTOR, lock): contents})
    batch.commit = commit(batch.repo, **files)
    batch.image = image
    batch.deb = batch.root / path
    return batch


def args(m, target, reserve=0):
    return ["--inputs", str(m.order), m.pin, "--commit", m.commit, "--output", str(target),
            "--min-free-bytes", str(reserve)]


def test_stage_exact_locked_context_without_host_checkout(materials, tmp_path, capsys):
    m = materials
    (m.repo / kit.TOOLS[0]).write_text("not committed")
    (m.repo / ".env").write_text("not a build input")
    output = tmp_path / "out"
    assert kit.main(args(m, output)) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["source_commit"] == m.commit and not receipt["built"] and not receipt["tested"]
    assert receipt["local_bases"]["bindings"][m.image.ref]["config"] == m.image.config
    assert "127.0.0.1:0/" in receipt["build_options"][1]
    assert receipt["wheels"] == {"foo-1-py3-none-any.whl": m.path.name}
    assert receipt["debs"] == [m.deb.name, m.tool.name]
    context = output / "context"
    assert (context / "Dockerfile").read_text() == kit.TOOLS[0]
    packages = json.loads((context / "system.json").read_text())["packages"]
    assert [pkg["name"] for pkg in packages] == ["lib", "xz-utils"]
    assert len((context / "requirements.txt").read_text().splitlines()) == 1
    expected = {**receipt["files"], "debs/" + m.deb.name + ".deb": m.deb.name,
                "debs/" + m.tool.name + ".deb": m.tool.name, "wheels/foo-1-py3-none-any.whl": m.path.name}
    files = [f for f in context.rglob("*") if f.is_file()]
    assert {str(f.relative_to(context)): sha256(f.read_bytes()).hexdigest() for f in files} == expected
    assert sum(f.stat().st_size for f in files) == receipt["inputs_bytes"]
    with pytest.raises(SystemExit, match="2"):
        kit.main(args(m, output))
    assert (context / "Dockerfile").read_text() == kit.TOOLS[0]


@pytest.mark.parametrize("fault", [
    "wheel", "deb", "tool", "layer", "system", "duplicate", "platform", "reserve", "checkout", "catalog", "commit",
])
def test_incomplete_inputs_cannot_leave_a_build_context(materials, tmp_path, fault):
    m = materials
    target = tmp_path / "out"
    if fault in ("duplicate", "platform"):
        doc = json.loads((m.repo / kit.TOOL_LOCK).read_bytes())
        if fault == "duplicate":
            doc["packages"][0]["name"] = "lib"
        else:
            doc["architecture"] = "arm64"
        m.commit = commit(m.repo, **{kit.TOOL_LOCK: json.dumps(doc)})
    if fault in ("wheel", "deb", "tool", "layer"):
        path = {"wheel": m.path, "deb": m.deb, "tool": m.tool, "layer": m.image.layer}[fault]
        path.write_bytes(b"x" * path.stat().st_size)
    if fault == "system":
        m.commit = commit(m.repo, **{str(Path(kit.DESCRIPTOR).parent / "system.json"): "{}"})
    if fault == "catalog":
        target = m.root / "out"
    if fault == "checkout":
        target = m.repo / "out"
    if fault == "commit":
        m.commit = "HEAD"
    with pytest.raises(SystemExit, match="2"):
        kit.main(args(m, target, 2**62 if fault == "reserve" else 0))
    assert not (target / "context").exists()
    assert not target.exists() or not list(target.iterdir())


@pytest.mark.parametrize("fault", ["valid", "wheel", "deb", "hashes", "version", "mixed", "override", "legacy"])
def test_locked_tool_intake_before_staging(materials, tmp_path, fault):
    from scripts.dev import ingest_image_materials as intake
    from .test_ingest_image_materials import WHEEL, wheel_bytes

    m = materials
    folder = tmp_path / "incoming"
    folder.mkdir()
    data = wheel_bytes()
    digest = sha256(data).hexdigest()
    other = sha256(b"other").hexdigest()
    line = "demo==1.0 --hash=sha256:" + digest
    files = {"config/requirements/" + name + ".lock.txt": line for name in kit.LOCKS}
    files["config/requirements/local.lock.txt"] = line + " --hash=sha256:" + other
    if fault == "hashes":
        files["config/requirements/postgres.lock.txt"] = line.replace(digest, other)
    if fault == "version":
        files["config/requirements/artifacts.lock.txt"] = line.replace("1.0", "1.2")
    m.commit = commit(m.repo, **files)
    (folder / WHEEL).write_bytes(b"wrong" if fault == "wheel" else data)
    (folder / "xz.deb").write_bytes(b"test-t00l" if fault == "deb" else m.tool.read_bytes())
    roles = ["software-regression"]
    if fault == "mixed":
        roles.append("control")
    if fault == "legacy":
        doc = json.loads(m.catalog.read_bytes())
        doc["items"]["legacy"] = {"state": "pending"}
        m.catalog.write_text(json.dumps(doc))
    args = (m.repo, m.commit, roles, m.catalog, sha256(m.catalog.read_bytes()).hexdigest(), folder, 0)
    original = set((m.root / "manifests").iterdir())
    if fault != "valid":
        with pytest.raises(ValueError):
            intake.ingest(*args, supersede=[other] if fault == "override" else ())
        assert set((m.root / "manifests").iterdir()) == original
        assert not (m.root / "blobs/sha256" / digest[:2] / digest).exists()
        return
    receipt = intake.ingest(*args)
    assert receipt["new_blob_bytes"] == len(data) and not receipt["superseded"]
    manifest = m.root / "manifests" / receipt["batch"] / "catalog.json"
    assert json.loads(manifest.read_bytes())["roles"] == roles
    result = kit.stage(m.repo, m.commit, tmp_path / "build", 0, (m.order, m.pin),
                       [(str(manifest), receipt["catalog_sha256"])])
    assert result["wheels"] == {WHEEL: digest} and m.tool.name in result["debs"]
