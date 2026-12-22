"""Verify selection, protocol binding and offline evaluator extraction without loading a native library."""

from hashlib import sha256
import json
import subprocess
import sys

import pytest

from local_platform.evaluation_protocols import catalog
from local_platform.libero_execution.reference import REFERENCE_SOURCE_FILES
from scripts.dev import build_capability_image as build, check_candidate_sources as check
from scripts.dev import evaluation_sources as sources, plan_image_updates as plan
from .test_ingest_image_materials import commit_source


def read(path):
    return (build.ROOT / path).read_bytes()


def test_robotwin_source_recovery_does_not_require_a_host_package_environment():
    source = """
from pathlib import Path
from scripts.dev.check_candidate_sources import contract
role = 'bench-robotwin'
sources = contract(role).selection(lambda path: Path(path).read_bytes(), role)
assert 'scripts/collect_data.py' in sources[0]['paths']
"""
    subprocess.run([sys.executable, "-E", "-S", "-B", "-c", source], cwd=build.ROOT, check=True, timeout=10)


def selected(desc, name):
    return any(name == p or name.startswith(p + "/") for p in desc["paths"])


@pytest.mark.parametrize("role,projects", [
    ("bench-libero", [("libero", "0.1.0")]),
    ("bench-robocasa", [("robocasa", "1.0.1"), ("robosuite", "1.5.2")]),
    ("policy-octo", [("octo", None)]),
])
def test_evaluation_checkout_binds_real_editable_contract_without_running_setup(tmp_path, monkeypatch, role, projects):
    records = [build.native_source_record(s, read)[0] for s in sources.selection(read, role)]
    root = tmp_path / "sources"
    for record, (name, version) in zip(records, projects):
        checkout = root / record["destination"]
        checkout.mkdir(parents=True)
        metadata = f"version={version!r}" if version else "packages=['octo']"
        (checkout / "setup.py").write_text(f"raise RuntimeError\nsetup(name={name!r}, {metadata})")
        if "pyproject.toml" in record["paths"]:
            (checkout / "pyproject.toml").write_text("[build-system]\n")
        record["commit"] = commit_source(checkout, ".")
    # Exercise the real origin and project checks independently of the benchmark assets.
    monkeypatch.setattr(sources, "_verify_files", lambda directory, expected: None)
    monkeypatch.setattr(sources, "_protocol", lambda *args: {})
    sources.verify(tmp_path, records, read, role, evaluator={} if role == "bench-robocasa" else None)
    for record in records[:len(projects)]:
        assert build.git(root / record["destination"], "config", "--local", "remote.origin.url") == record["repository"]
    installer = root / records[0]["destination"] / "setup.py"
    installer.write_text(installer.read_text() + "\n# different code, same metadata")
    with pytest.raises(ValueError, match="registered tree"):
        sources.verify(tmp_path, records, read, role, evaluator={} if role == "bench-robocasa" else None)
    installer.write_text("setup(name='other', version='0.1.0')")
    with pytest.raises(ValueError, match="changed"):
        sources.verify(tmp_path, records, read, role, evaluator={} if role == "bench-robocasa" else None)


@pytest.mark.parametrize("declaration", [
    "setup(name='octo', packages=['other'])",
    "setup(name='octo', version='0.0.0', packages=['octo'])",
    "setup(name='octo', packages=['octo'], **more)",
    "setup(name=get_name(), packages=['octo'])",
    "setup(name='octo', packages=['octo'])\nsetup()",
])
def test_unversioned_octo_requires_its_exact_static_declaration(declaration):
    with pytest.raises(ValueError):
        sources.setup_fields(declaration, "octo", "0.0.0")


@pytest.mark.parametrize("role", sorted(plan.EVALUATION_SOURCES))
def test_registered_checkouts_cover_the_active_protocol_and_only_the_intended_role(role):
    definitions = sources.selection(read, role)
    records = {s["destination"]: build.native_source_record(s, read)[0] for s in definitions}
    current = catalog.get_protocol(sources.PROTOCOLS[role])
    assert not catalog.protocol_retired(current["id"])
    participant = "octo" if role == "policy-octo" else role.removeprefix("bench-")
    pinned, = [s for s in current["sources"] if s["id"] == participant]
    assert records[definitions[0]["destination"]]["commit"] == pinned["revision"]
    assert all(selected(definitions[0], f["path"]) for f in pinned["files"])
    if role == "bench-libero":
        assert all(selected(definitions[0], path) for path in REFERENCE_SOURCE_FILES)
        assert selected(definitions[0], "scripts/config_copy.py")
    elif role == "bench-robotwin":
        assert [s["checkout"] for s in definitions] == [
            "robotwin-worker-source", "robotwin-source/XPolicyLab", "robotwin-curobo-build-source",
        ]
        assert selected(definitions[0], "data/decode_image_bit.py")
        assert selected(definitions[0], "scripts/collect_data.py")
        assert records["robotwin-source/XPolicyLab"]["component"] == "XPolicyLab"
        assert selected(definitions[1], "client_server/ws/__init__.py")
        assert selected(definitions[2], "src/curobo/content/configs/robot/ur10e.xrdf")
        assert not selected(definitions[2], "src/curobo/content/assets/mesh.stl")
    elif role == "bench-robocasa":
        assert all("setup.py" in r["paths"] for r in records.values())
        assert selected(definitions[0], "docs/benchmarking/benchmarking_overview.md")
        for key in ("robocasa", "robosuite"):
            recipe = json.loads(read("config/generation/robocasa-mimicgen-tasks/OpenFridgeDrawer.json"))
            linked = recipe["runtime"]["sources"][key]
            assert records[linked["directory"]]["commit"] == linked["revision"]
    else:
        assert selected(definitions[1], sources.ACTION)
        assert not selected(definitions[1], "simpler_env/main_inference.py")


@pytest.mark.parametrize("fault", [
    "old_pack", "evaluation_only", "missing", "no_collector", "scripts", "scripts/setup.py",
    "data", "data/process_stuck.py", "data/episode.json", "assets/objects",
])
def test_robotwin_requires_only_the_selected_worker_scripts_and_data_codec(fault):
    key = plan.EVALUATION_SOURCES["bench-robotwin"]
    doc = json.loads(read(key))
    source = doc["sources"][0]
    if fault == "old_pack":
        source["checkout"] = "robotwin-source"
    elif fault == "evaluation_only":
        source["checkout"] = "robotwin-evaluation-source"
    elif fault == "no_collector":
        source["paths"].remove("scripts/collect_data.py")
    elif fault == "missing":
        source["paths"].remove("data/decode_image_bit.py")
    else:
        source["paths"] = sorted([*source["paths"], fault])
    with pytest.raises(ValueError):
        sources.selection(lambda path: json.dumps(doc) if path == key else read(path), "bench-robotwin")


def test_robotwin_rejects_a_changed_codec_before_protocol_checks(tmp_path):
    records = [build.native_source_record(s, read)[0] for s in sources.selection(read, "bench-robotwin")]
    codec = tmp_path / "sources/robotwin-source/data/decode_image_bit.py"
    codec.parent.mkdir(parents=True)
    codec.write_text("def images_encoding(images): return images")
    with pytest.raises(ValueError, match="data/decode_image_bit.py"):
        sources.verify(tmp_path, records, read, "bench-robotwin")


@pytest.mark.parametrize("fault", ["wrong", "alias", "component", "protocol", "duplicates", "data", "parent", "traversal"])
def test_lock_cannot_redirect_the_reader_or_add_benchmark_assets(fault):
    key = plan.EVALUATION_SOURCES["bench-libero"]
    data = json.loads(read(key))
    descriptor, = data["sources"]
    if fault == "wrong":
        data["role"] = "bench-robocasa"
    elif fault == "alias":
        descriptor["checkout"] = "robocasa-source"
    elif fault == "component":
        descriptor["component"] = "assets"
    elif fault == "protocol":
        descriptor["protocol"] = "other"
    else:
        name = {"duplicates": "setup.py", "data": "libero/libero/bddl_files/task.bddl",
                "parent": "libero", "traversal": "../outside"}[fault]
        descriptor["paths"] = sorted([name, *descriptor["paths"]])
    with pytest.raises(ValueError):
        sources.selection(lambda path: json.dumps(data) if path == key else read(path), "bench-libero")


def test_protocol_checks_the_actual_materialized_bytes_and_rejects_a_missing_controller(tmp_path, monkeypatch):
    role = "policy-octo"
    policy = "simpler_env/policies/octo/octo_model.py"
    items = {"octo": ["main.py"], "simpler": [policy, sources.ACTION, "simulator.py"]}
    roots, records = {}, []
    for key, paths in items.items():
        root = tmp_path / key
        records.append({"id": key, "repository": "https://example.invalid/" + key, "revision": "a" * 40,
                        "files": [{"path": p, "sha256": sha256(p.encode()).hexdigest()} for p in paths]})
        roots[key] = ({"commit": "a" * 40, "repository": records[-1]["repository"] + ".git"}, root)
        for p in paths:
            if p != "simulator.py":
                (root / p).parent.mkdir(parents=True, exist_ok=True)
                (root / p).write_text(p)
    prototype = {"sources": records, "sha256": "1" * 64}
    monkeypatch.setattr(catalog, "get_protocol", lambda *a, **kw: prototype)
    result = sources._protocol(read, role, roots)
    assert (result["matched"], result["other_role_files"]) == (3, 1)
    (tmp_path / "simpler" / sources.ACTION).write_text("different")
    with pytest.raises(ValueError, match="protocol input"):
        sources._protocol(read, role, roots)
    roots["simpler"][0]["commit"] = "b" * 40
    with pytest.raises(ValueError, match="Git source"):
        sources._protocol(read, role, roots)


def test_robocasa_evaluator_requires_its_real_client_and_never_materializes_unrelated_files(tmp_path, monkeypatch):
    spec = json.loads(read(plan.SPECS + "policy-pi05-robocasa/source.json"))
    clients = {f["path"] for f in spec["files"] if f["path"].startswith("packages/openpi-client/src/")}
    entry = "examples/robocasa/main.py"
    seen = set()

    def verified(root, pin, source, *, include):
        assert source == spec and pin == "c" * 64
        seen.update(include)
        return {**{name: name.encode() for name in include}, "uv.lock": b"unused"}

    monkeypatch.setattr(sources.openpi_sources, "fork_files", verified)
    (tmp_path / "sources").mkdir()
    result = sources.evaluator(tmp_path, "c" * 64, tmp_path, read)
    staged = tmp_path / "sources/robocasa-openpi"
    assert result["client_files"] == len(clients) and clients and not result["upstream_archive_verified"]
    assert clients | {entry} <= seen
    assert (staged / entry).read_bytes() == entry.encode() and not (staged / "uv.lock").exists()
    assert all((staged / name).read_bytes() == name.encode() for name in clients)
    with pytest.raises(FileExistsError):
        sources.evaluator(tmp_path, "c" * 64, tmp_path, read)


@pytest.mark.parametrize("role,pin", [("bench-robocasa", None), ("bench-libero", "a" * 64)])
def test_repack_input_is_role_scoped_and_never_optional_for_robocasa(tmp_path, role, pin):
    with pytest.raises(ValueError, match="independent OpenPI"):
        check.stage([], role, read, None, tmp_path, 0, repack_sha256=pin)
