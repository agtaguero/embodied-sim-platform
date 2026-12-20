from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from packaging.requirements import Requirement
import pytest

from scripts.dev import check_robocasa_inputs as audit


def test_editables_are_read_as_data():
    source = b"""
raise RuntimeError('must not run')
setup(name='robosuite', version='1.5.2', install_requires=['Pillow', 'qpsolvers[quadprog]>=4.3.1'])
"""
    result = audit.requirements(source, "robosuite", "1.5.2")
    assert set(result) == {"pillow", "qpsolvers"}
    assert result["qpsolvers"].extras == {"quadprog"}


@pytest.mark.parametrize("declaration", [
    "other()", "[]", "['Pillow', 'pillow']", "['x @ https://example.invalid/x']",
    """["x; extra == 'test'"]""", "['ok'], **kwargs", "['x'], name='other'", "['x'], version='3'",
])
def test_editable_metadata_must_be_literal_and_unambiguous(declaration):
    with pytest.raises(ValueError):
        audit.requirements(f"setup(name='a', version='1', install_requires={declaration})", "a", "1")


def wheel(tmp_path, name, version, metadata):
    file = tmp_path / f"{name}-{version}-py3-none-any.whl"
    with ZipFile(file, "w") as archive:
        folder = f"{name}-{version}.dist-info"
        archive.writestr(folder + "/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        archive.writestr(folder + "/METADATA", f"Name: {name}\nVersion: {version}\n" + metadata)
    return file, sha256(file.read_bytes()).hexdigest()


def test_frozen_conflicts_are_reported_without_adopting_unlocked_materials(tmp_path):
    files = [wheel(tmp_path, "lerobot", "0.3.3", "Requires-Dist: gymnasium<1\nRequires-Dist: other\n"),
             wheel(tmp_path, "tianshou", "0.4.10", "Requires-Dist: protobuf~=3.19.0\n"),
             wheel(tmp_path, "lerobot", "0.4.4", "Requires-Dist: gymnasium>=1\n")]
    store = SimpleNamespace(wheels={f.name: h for f, h in files}, blob={h: f for f, h in files}.__getitem__)
    requirements = {"lerobot": Requirement("lerobot==0.3.3"), "tianshou": Requirement("tianshou==0.4.10")}
    suite = {"qpsolvers": Requirement("qpsolvers[quadprog]>=4.3.1")}
    result = audit.dependencies(store, Path.read_bytes, requirements, suite)
    assert not result["present"] and not result["solver_extra_checked"]
    assert "quadprog" in result["missing_sha256"]
    assert {row[1] for row in result["editable_conflicts"]} == {"lerobot", "tianshou"}
    evidence = result["diagnostic_only"]
    assert evidence["lerobot"]["pinned_conflicts"] == [["lerobot", "gymnasium", "<1", "1.1.1"]]
    assert evidence["tianshou"]["pinned_conflicts"] == [["tianshou", "protobuf", "~=3.19.0", "4.25.8"]]
    files[0][0].write_bytes(b"bad")
    with pytest.raises(ValueError, match="digest"):
        audit.dependencies(store, Path.read_bytes, requirements, suite)


@pytest.mark.parametrize("case", ["compatible", "extra-missing", "extra-empty", "conflict", "no-backend"])
def test_solver_extra_requires_an_actual_backend_wheel_pin(tmp_path, case):
    metadata = "" if case == "extra-missing" else "Provides-Extra: quadprog\n"
    if case != "extra-empty":
        bound = ">=1" if case == "conflict" else ">=0.1.11"
        metadata += f'Requires-Dist: quadprog{bound} ; extra == "quadprog"\n'
    file, digest = wheel(tmp_path, "qpsolvers", "4.7.1", metadata)
    store = SimpleNamespace(wheels={file.name: digest}, blob=lambda h: file)

    def read(path):
        if not path.name.endswith(".wheels.lock.txt"):
            return path.read_bytes()
        lines = path.read_bytes().splitlines()
        if case == "no-backend":
            lines = [line for line in lines if not line.startswith(b"quadprog==")]
        return b"\n".join(line.split(b"sha256:")[0] + b"sha256:" + digest.encode()
                          if line.startswith(b"qpsolvers==") else line for line in lines)

    args = (store, read, {}, {"qpsolvers": Requirement("qpsolvers[quadprog]>=4.3.1")})
    if case not in {"compatible", "conflict"}:
        with pytest.raises(ValueError, match="extra|quadprog"):
            audit.dependencies(*args)
        return
    result = audit.dependencies(*args)
    assert result["solver_extra_checked"] and "quadprog" in result["missing_sha256"]
    assert not result["base_dependency_conflicts"]
    assert result["editable_conflicts"] == ([["qpsolvers", "quadprog", ">=1", "0.1.14"]] if case == "conflict" else [])


@pytest.mark.parametrize("case", [
    "digest", "symlink", "archive", "model_ready", "unexpected", "changed", "extra", "loader", "success",
])
def test_full_policy_tree_requires_the_original_receipt_and_both_evaluator_pins(tmp_path, monkeypatch, case):
    from local_platform.evaluation_protocols import catalog
    from local_platform.robocasa_execution import policy

    files = {audit.ENTRY: b"entry", ".github/CODEOWNERS": b"hidden", "src/module.py": b"module"}
    spec = {
        "revision": "a" * 40, "content_sha256": "c" * 64, "archive_sha256": "d" * 64,
        "files": [{"path": name, "size": len(raw), "sha256": sha256(raw).hexdigest()} for name, raw in files.items()],
    }
    marker = {k: spec[k] for k in ("revision", "content_sha256", "archive_sha256")}
    marker.update(schema="robocasa-pi05-source-installation.v1", status="source_verified", model_ready=False)
    if case == "archive":
        marker["archive_sha256"] = "b" * 64
    if case == "model_ready":
        marker["model_ready"] = 0
    if case == "unexpected":
        marker["path"] = "not part of the receipt"
    path = tmp_path / "receipt"
    raw = json.dumps(marker, indent=4).encode()
    path.write_bytes(raw)
    if case == "symlink":
        (tmp_path / "link").symlink_to(path)
        path = tmp_path / "link"
    pin = "0" * 64 if case == "digest" else sha256(raw).hexdigest()
    if case == "changed":
        files["src/module.py"] = b"forged"
    if case == "extra":
        files["extra"] = b"extra"
    sha = "0" * 64 if case == "loader" else sha256(files[audit.ENTRY]).hexdigest()
    loader = {"sources": [{"id": "robocasa-openpi", "files": [{"path": audit.ENTRY, "sha256": sha}]}]}
    monkeypatch.setattr(policy, "_specifications", lambda: (spec, {}))
    monkeypatch.setattr(audit.openpi_sources, "fork_files", lambda *a, **kw: files)
    monkeypatch.setattr(catalog, "get_protocol", lambda *a, **kw: loader)
    (tmp_path / "sources").mkdir()
    store = SimpleNamespace(scratch=tmp_path, root=tmp_path)
    args = (store, lambda _: json.dumps(spec), "b" * 64, (path, pin))
    if case != "success":
        with pytest.raises(ValueError):
            audit.policy_source(*args)
        return
    proof = audit.policy_source(*args)
    assert proof["files"] == 3 and not proof["upstream_archive_verified"] and not proof["checkpoint_verified"]
    root = tmp_path / "sources/openpi-robocasa-source"
    assert (root / "installation.json").read_bytes() == raw
    assert (root / ".github/CODEOWNERS").read_bytes() == b"hidden"
    with pytest.raises(FileExistsError):
        audit.policy_source(*args)
