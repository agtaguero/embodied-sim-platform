"""Guard offline environment migration and its source-preservation boundaries."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest


SOURCE = Path(__file__).resolve().parents[2] / "scripts/dev/localize_python_environments.py"
SPEC = importlib.util.spec_from_file_location("localize_python_environments", SOURCE)
migration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migration)


def file(path: Path, value: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    return path


def test_preview_discovers_nested_build_environments_without_writes(tmp_path):
    root, conda, uv = tmp_path / "project", tmp_path / "conda", tmp_path / "uv"
    original = file(uv / migration.UV_NAMES[0] / "bin/python3.11", "original")
    environment = root / ".cache/uv/builds-v0/sample/.venv"
    cfg = file(environment / "pyvenv.cfg", f"home = {original.parent}\n")
    link = environment / "bin/python"
    link.parent.mkdir()
    link.symlink_to(original)
    operations = migration.rewire_plan(root, conda, uv)
    assert {item["kind"] for item in operations} == {"text", "symlink"}
    assert cfg.read_text() == f"home = {original.parent}\n"
    assert link.resolve() == original
    assert not (root / ".runtimes/python").exists()


def test_rewire_checks_all_targets_before_changing_any_file(tmp_path):
    cfg = file(tmp_path / "env/pyvenv.cfg", "before")
    original = file(tmp_path / "original/python", "binary")
    link = tmp_path / "env/python"
    link.symlink_to(original)
    operations = [
        {"kind": "text", "path": str(cfg), "before": "before", "after": "after"},
        {"kind": "symlink", "path": str(link), "before": str(original), "after": "missing"},
    ]
    with pytest.raises(ValueError, match="target is missing"):
        migration.apply_rewire(tmp_path, operations)
    assert cfg.read_text() == "before"
    assert link.resolve() == original


def test_rewire_preserves_external_source_and_is_idempotent(tmp_path):
    root, conda, uv = tmp_path / "project", tmp_path / "conda", tmp_path / "uv"
    original = file(conda / "envs/alpha-seed-mujoco/bin/python3.12", "source")
    prepared = file(root / ".runtimes/conda/alpha-seed-mujoco/bin/python3.12", "copy")
    env = root / ".runtimes/maniskill"
    cfg = file(env / "pyvenv.cfg", f"home = {original.parent}\ninclude-system-site-packages = false\n")
    link = env / "bin/python"
    link.parent.mkdir()
    link.symlink_to(original)
    migration.apply_rewire(root, migration.rewire_plan(root, conda, uv))
    assert link.resolve() == prepared
    assert not os.path.isabs(os.readlink(link))
    assert str(prepared.parent) in cfg.read_text()
    assert original.read_text() == "source"
    assert migration.rewire_plan(root, conda, uv) == []


def test_linked_parent_cannot_escape_destination(tmp_path):
    external = tmp_path / "external"
    external.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    (root / ".runtimes").symlink_to(external)
    with pytest.raises(ValueError, match="symlink"):
        migration.safe_target(root / ".runtimes/conda/base", root)
    assert list(external.iterdir()) == []


def test_text_relocation_preserves_binary_and_external_link(tmp_path):
    external = file(tmp_path / "source/file", "old-prefix/source")
    target = tmp_path / "target"
    binary = file(target / "binary")
    binary.write_bytes(b"\x00old-prefix\xff")
    text = file(target / "entry", "#!old-prefix/bin/python\n# locally patched\n")
    (target / "linked").symlink_to(external)
    assert migration.rewrite_tree_text(target, {"old-prefix": "new-prefix"}) == 1
    assert text.read_text() == "#!new-prefix/bin/python\n# locally patched\n"
    assert binary.read_bytes() == b"\x00old-prefix\xff"
    assert external.read_text() == "old-prefix/source"


def test_atomic_write_rejects_changed_file_and_preserves_mode(tmp_path):
    target = file(tmp_path / "entry", "newer")
    target.chmod(0o755)
    with pytest.raises(ValueError, match="changed"):
        migration.atomic_write(target, b"replacement", expected=b"older")
    assert target.read_text() == "newer"
    migration.atomic_write(target, b"replacement", expected=b"newer")
    assert target.stat().st_mode & 0o777 == 0o755


def test_stage_cache_creates_conda_magic_file_and_checks_existing_archives(tmp_path):
    root, conda = tmp_path / "project", tmp_path / "miniconda"
    source = conda / "pkgs/python-test"
    url = "https://example.invalid/python-test.conda"
    file(source / "info/index.json", "{}")
    file(source / "info/paths.json", "{}")
    file(source / "info/repodata_record.json", json.dumps({"url": url}))
    archive = file(conda / "pkgs/python-test.conda", "archive")
    for env in migration.CONDA_NAMES:
        file(conda / f"envs/{env}/conda-meta/python.json", json.dumps({
            "link": {"source": str(source)}, "fn": archive.name,
        }))
    assert migration.stage_packages(root, conda) == 1
    assert (root / ".cache/conda/urls.txt").read_text() == url + "\n"
    assert migration.stage_packages(root, conda) == 1
    assert not os.path.samestat(archive.stat(), (root / ".cache/conda/python-test.conda").stat())
    (root / ".cache/conda/python-test.conda").write_text("damaged")
    with pytest.raises(ValueError, match="archive differs"):
        migration.stage_packages(root, conda)
    assert archive.read_text() == "archive"


def test_generation_link_refuses_unknown_environment(tmp_path):
    root = tmp_path / "project"
    (root / ".runtimes").mkdir(parents=True)
    (root / ".runtimes/generation-robocasa").symlink_to(tmp_path / "unrelated")
    with pytest.raises(ValueError, match="Unrecognized generation"):
        migration.rewire_plan(root, tmp_path / "conda", tmp_path / "uv")


def test_path_mapping_does_not_retarget_a_similarly_named_environment():
    mapping = {"/old/robocasa": "/new/robocasa"}
    assert migration.mapped_path(Path("/old/robocasa/bin/python"), mapping) == Path("/new/robocasa/bin/python")
    assert migration.mapped_path(Path("/old/robocasa-other/bin/python"), mapping) == Path("/old/robocasa-other/bin/python")


def test_binary_relocation_rejects_an_intermediate_directory_link(tmp_path, monkeypatch):
    source, target, cache = tmp_path / "source", tmp_path / "target", tmp_path / "cache"
    external = file(tmp_path / "external/library.so", "must remain unchanged")
    file(source / "lib/library.so", "original")
    file(source / "conda-meta/package.json", json.dumps({
        "link": {"source": str(cache / "package")},
        "paths_data": {"paths": [{"_path": "lib/library.so", "file_mode": "binary",
                                     "prefix_placeholder": "/placeholder"}]},
    }))
    target.mkdir()
    (target / "lib").symlink_to(external.parent)
    for name in ("conda", "conda.core", "conda.models", "conda.core.portability", "conda.models.enums"):
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["conda.models.enums"].FileMode = SimpleNamespace(binary="binary")

    def unexpected_relocation(*args):
        pytest.fail("Destination boundary must be checked before binary relocation")

    sys.modules["conda.core.portability"].replace_prefix = unexpected_relocation
    monkeypatch.setattr(sys, "argv", ["relocate", str(source), str(target), str(cache)])
    with pytest.raises(ValueError, match="destination traverses a symlink"):
        exec(migration.RELOCATE_BINARY, {})
    assert external.read_text() == "must remain unchanged"


def test_rewire_does_not_overwrite_link_changed_after_preflight(tmp_path, monkeypatch):
    original = file(tmp_path / "original", "original")
    prepared = file(tmp_path / "prepared", "prepared")
    concurrent = file(tmp_path / "concurrent", "concurrent")
    link = tmp_path / "python"
    link.symlink_to(original)
    original_mkstemp = migration.tempfile.mkstemp

    def change_during_preparation(*args, **kwargs):
        result = original_mkstemp(*args, **kwargs)
        link.unlink()
        link.symlink_to(concurrent)
        return result

    monkeypatch.setattr(migration.tempfile, "mkstemp", change_during_preparation)
    operation = {"kind": "symlink", "path": str(link), "before": str(original), "after": str(prepared)}
    with pytest.raises(ValueError, match="Link changed after preflight"):
        migration.apply_rewire(tmp_path, [operation])
    assert link.resolve() == concurrent
    assert not list(tmp_path.glob(".localize-link-*"))


@pytest.mark.skipif(not shutil.which("cc") or not shutil.which("readelf"), reason="ELF compiler tools unavailable")
def test_native_rpath_relocation_preserves_elf_and_loaded_behavior(tmp_path):
    source_prefix = tmp_path / "external-environment-robocasa"
    target_prefix = tmp_path / "project/.runtimes/conda/robocasa"
    native = target_prefix / "lib/python3.11/site-packages/evdev/_input.so"
    native.parent.mkdir(parents=True)
    source = file(tmp_path / "library.c", "int answer(void) { return 42; }\n")
    subprocess.run(["cc", "-shared", "-fPIC", f"-Wl,-rpath,{source_prefix}/lib",
                    str(source), "-o", str(native)], check=True)
    before_size = native.stat().st_size
    changed = migration.patch_elf_rpaths(target_prefix, source_prefix)
    assert changed == [str(native)]
    assert migration.dynamic_rpaths(native) == ["$ORIGIN/../../.."]
    assert native.stat().st_size == before_size
    import ctypes
    assert ctypes.CDLL(str(native)).answer() == 42
    assert migration.patch_elf_rpaths(target_prefix, source_prefix) == []
