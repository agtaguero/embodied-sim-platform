"""Offline OpenPI selection, two source identities and the alternative fork graph."""

from email.message import Message
from hashlib import sha256
from io import BytesIO
import json
import subprocess
import tarfile
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import check_openpi_materials as check, openpi_sources as sources
from scripts.dev.openpi_workspace import project_mismatches
from .openpi_fixture import openpi_files


def settings():
    return [
        json.loads(check.LOCK.read_bytes()),
        json.loads((sources.BASE / "installed-packages.json").read_bytes()),
        (sources.FORK / "runtime-extra.lock").read_bytes(),
        (sources.BASE / "transport-requirements.txt").read_bytes(),
    ]


def test_reference_inventory_accounts_for_sources_extras_and_transport():
    args = settings()
    versions, selected = check.selections(*args)
    assert len(versions) == 203 and len(selected) == 203
    assert versions.keys() - selected.keys() == {"openpi", "openpi-client", "lerobot"}
    assert selected.keys() - versions.keys() == {"pytest", "iniconfig", "pluggy"}
    assert selected["grpcio"]["version"] == "1.73.0"
    assert {name for name, row in selected.items() if row["filename"].endswith(".tar.gz")} == {
        "antlr4-python3-runtime", "evdev",
    }
    # Developer-specific executable locations are irrelevant to reconstruction.
    args[1]["python_executable"] = "/not-a-runtime"
    assert check.selections(*args) == (versions, selected)


@pytest.mark.parametrize("change", ["duplicate", "missing", "architecture", "glibc", "version", "group", "hash",
                                    "supplement", "transport", "python"])
def test_reference_rejects_ambiguous_or_incompatible_replacements(change):
    args = settings()
    lock = args[0]
    files = lock["shared"]
    name = next(f for f in files if f.startswith("numpy-"))
    if change == "duplicate":
        files["numpy-1.26.4-py3-none-any.whl"] = files[name]
    elif change == "missing":
        files.pop(name)
    elif change in {"architecture", "glibc"}:
        platform = "manylinux_2_37_x86_64" if change == "glibc" else "manylinux_2_28_aarch64"
        files["numpy-1.26.4-cp311-cp311-" + platform + ".whl"] = files.pop(name)
    elif change == "version":
        files[name.replace("1.26.4", "1.26.5")] = files.pop(name)
    elif change == "group":
        lock["robocasa_extra"][name] = files.pop(name)
    elif change == "hash":
        files[name] = "invalid"
    elif change == "supplement":
        args[2] = args[2].replace(b"packaging==25.0", b"packaging==25.1")
    elif change == "transport":
        args[3] = args[3].replace(b"grpcio==1.73.0", b"grpcio==1.73.1")
    else:
        lock["python_version"] = "3.12.1"
    with pytest.raises(ValueError):
        check.selections(*args)


def test_linux_closure_includes_nested_extras_and_pinned_sources_once():
    source = {"registry": "https://pypi.org/simple"}
    packages = {
        "openpi": {"dependencies": [
            {"name": "jax", "extra": ["cuda12"]},
            {"name": "driver", "marker": "sys_platform == 'linux' and platform_machine == 'x86_64'",
             "version": "1", "source": source},
            {"name": "skip", "marker": "python_full_version >= '3.12'"},
        ]},
        "jax": {"optional-dependencies": {"cuda12": [{"name": "plugin", "extra": ["libs"]}]}},
        "plugin": {"optional-dependencies": {"libs": [{"name": "runtime"}]}},
        "runtime": {"dependencies": [{"name": "jax"}]}, "driver": {"version": "1", "source": source},
    }
    active = check.dependencies(packages, ["openpi"])
    assert active.keys() == packages.keys()
    assert {k: v for k, v in active.items() if v} == {"jax": ["cuda12"], "plugin": ["libs"]}
    packages["driver"]["version"] = "2"
    with pytest.raises(ValueError, match="dependency branch"):
        check.dependencies(packages, ["openpi"])


def test_fork_budget_deduplicates_bytes_and_does_not_add_a_replaced_wheel_twice():
    files = {"same": {"sha256": "a", "bytes": 4}, "changed": {"sha256": "b", "bytes": 5},
             "unused": {"sha256": "c", "bytes": 6}}
    fork = {"reference_only": ["unused"], "uv_differences": {"changed": {}}, "alternative_inputs": {
        "changed": {"sha256": "d", "bytes": 7, "indexed": False},
        "found": {"sha256": "e", "bytes": 8, "indexed": True},
    }}
    assert check.fork_transfer(files, list(files), fork) == {"upstream_missing_bytes": 11, "union_missing_bytes": 22}


def test_candidates_keep_extras_metadata_and_missing_fork_sources_separate():
    wheel = "demo-1-cp311-cp311-manylinux_2_17_x86_64.whl"
    files = {"demo": dict(filename=wheel, version="1", sha256="a" * 64, bytes=10)}
    packages = {"demo": {"version": "1"}, "tree": {"version": "0.2.4"}}
    active = {"demo": ["cuda12"]}
    projects = {"pyproject.toml": b'[project]\nname="openpi"\nversion="1"\ndependencies=["lerobot==0.3.3"]',
                check.CLIENT_PROJECT: b'[project]\nname="openpi-client"\nversion="1"\ndependencies=["tree>=0.2.4"]'}
    packages.update({"openpi": {"version": "1"}, "openpi-client": {"version": "1"}, "lerobot": {"version": "0.1.0"}})
    active.update({"openpi": [], "openpi-client": [], "lerobot": []})
    catalog = check.candidate(packages, active, files, {"demo": True}, project_files=projects)
    assert catalog["declaration_conflicts"] == {
        "openpi": {"lerobot": {"installed_reference": "0.1.0", "requested": "==0.3.3"}},
        "openpi-client": {"tree": {"installed_reference": None, "requested": ">=0.2.4"}}}
    line = "demo[cuda12]==1 --hash=sha256:" + "a" * 64
    assert catalog["wheel_requirements"] == [line]
    assert catalog["wheel_requirements_sha256"] == sha256((line + "\n").encode()).hexdigest()
    assert catalog["wheel_metadata_checked"] == 0 and not catalog["missing"]
    assert not catalog["independent_build_ready"]
    with pytest.raises(ValueError, match="mismatch for openpi-client"):
        check.candidate({**packages, "openpi-client": {"version": "2"}}, active, files, {"demo": True},
                        project_files=projects)
    info = Message()
    info["Requires-Python"] = ">=3.12"
    info["Provides-Extra"] = "cuda12"
    info["Requires-Dist"] = 'driver; extra=="cuda12"'
    info["Requires-Dist"] = 'skip; extra=="cpu"'
    info["Requires-Dist"] = 'tree[optional]; sys_platform=="linux"'
    archive = dict(filename="Tree-0.2.4.tar.gz", version="0.2.4", sha256="b" * 64, bytes=27)
    fork = check.candidate(packages, {**active, "tree": []}, {**files, "tree": archive},
                           {"demo": info, "tree": False}, project_files=projects)
    assert fork["declaration_conflicts"] == {"openpi": catalog["declaration_conflicts"]["openpi"], "openpi-client": {}}
    assert fork["wheel_metadata_checked"] == fork["wheel_count"] == 1
    assert fork["missing"] == ["tree"] and fork["missing_bytes"] == 27
    assert fork["source_archives"] == {"tree": archive["filename"]}
    assert fork["unlocked_products"] == ["lerobot", "tree"] and catalog["unlocked_products"] == ["lerobot"]
    assert fork["metadata_conflicts"] == [
        ["demo", "python", ">=3.12", "3.11.16"], ["demo", "driver", "", None],
        ["demo", "tree", "missing-extra", "optional"],
    ]
    assert not fork["independent_build_ready"]
    with pytest.raises(ValueError, match="version"):
        check.candidate({**packages, "demo": {"version": "2"}}, active, files, {"demo": False},
                        project_files=projects)
    wrong = {"demo": {**files["demo"], "filename": wheel.replace("demo-", "other-")}}
    with pytest.raises(ValueError, match="wheel"):
        check.candidate(packages, active, wrong, {"demo": False}, project_files=projects)


def test_fork_alternative_cannot_hide_a_different_digest_under_the_same_name():
    name = "demo-1-py3-none-any.whl"
    url = "https://files.pythonhosted.org/packages/ab/cd/" + "c" * 60 + "/" + name
    packages = {"demo": {"source": {"registry": "https://pypi.org/simple"}, "version": "1",
                         "wheels": [{"url": url, "hash": "sha256:" + "d" * 64, "size": 8}]}}
    with pytest.raises(ValueError, match="digest"):
        check.fork_alternatives(SimpleNamespace(wheels={name: "e" * 64}), packages, {"demo"}, False)


def test_upstream_marker_and_git_revision_fail_closed():
    revision = "a" * 40
    project = f"""
        [project]
        dependencies = ["openpi-client"]
        [tool.uv.sources]
        lerobot = {{git = "{check.GIT}", rev = "{revision}"}}
    """.encode()
    lock = f"""
        [[package]]
        name = "lerobot"
        version = "0.1.0"
        source = {{git = "{check.GIT}?rev={revision}#{revision}"}}
        [[package]]
        name = "openpi"
        version = "0.1.0"
        source = {{editable = "."}}
        [[package]]
        name = "openpi-client"
        version = "0.1.0"
        source = {{editable = "packages/openpi-client"}}
        [[package]]
        name = "cuda"
        version = "12.6"
        resolution-markers = ["sys_platform == 'linux' and platform_machine != 'aarch64'"]
        [[package]]
        name = "cuda"
        version = "12.9"
        resolution-markers = ["platform_machine == 'aarch64'"]
    """.encode()
    versions = dict.fromkeys(["openpi", "openpi-client", "lerobot"], "0.1.0")

    def read(raw):
        return check.upstream({"pyproject.toml": project, "uv.lock": raw}, {"lerobot": revision}, versions)

    assert read(lock)[1]["cuda"]["version"] == "12.6"
    with pytest.raises(ValueError, match="Ambiguous"):
        read(lock.replace(b"== 'aarch64'", b"== 'x86_64'"))
    with pytest.raises(ValueError, match="source dependency"):
        read(lock.replace(revision.encode(), b"f" * 40))
    with pytest.raises(ValueError, match="source dependency"):
        read(lock.replace(b"packages/openpi-client", b"/unchecked"))


def test_compatible_release_still_requires_unique_identity_and_official_origin():
    filename = "demo-1-py3-none-any.whl"
    item = dict(filename=filename, version="1", sha256="1" * 64)
    url = "https://files.pythonhosted.org/packages/ab/cd/" + "f" * 60 + "/" + filename
    wheel = {"hash": "sha256:" + item["sha256"], "size": 12, "url": url}
    pkg = {"source": {"registry": "https://pypi.org/simple"}, "version": "1", "wheels": [wheel]}
    assert check.resolve(item, pkg) == {**item, "url": url, "bytes": 12}
    for wrong in ({"version": "2"}, {"wheels": [wheel, wheel]}, {"wheels": [{**wheel, "size": -1}]},
                  {"wheels": [{**wheel, "url": url.replace("pythonhosted.org", "example.invalid")}]},
                  {"wheels": [{**wheel, "hash": "sha256:" + "a" * 64}]}):
        with pytest.raises(ValueError):
            check.resolve(item, {**pkg, **wrong})
    store = SimpleNamespace(wheels={}, sdists={})
    alternate, checked = check.fork_alternatives(store, {"demo": pkg}, {"demo"}, False)
    assert checked == {"demo": False}
    assert not alternate["demo"]["indexed"] and alternate["demo"]["sha256"] == item["sha256"]
    assert project_mismatches({"dependencies": ["demo==2", "other; python_version<'3.11'"]}, {"demo": "1"}) == {
        "demo": {"installed_reference": "1", "requested": "==2"},
    }


def test_source_pack_uses_commit_bytes_not_checkout_or_ignored_files(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], env=sources.build.local_git_env())

    git("init", "--quiet", "--template=")
    contents = {"pyproject.toml": b"metadata", "uv.lock": b"lock", "src.py": b"no execution"}
    packaging = {check.CLIENT_PROJECT: b"client", "README.md": b"readme", "LICENSE": b"license"}
    for name, payload in (contents | packaging).items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(payload)
    git("add", "--", *contents, *packaging)
    git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "frozen")
    revision = git("rev-parse", "HEAD").decode().strip()
    (tmp_path / "uv.lock").write_bytes(b"working tree")
    store = SimpleNamespace(repository=lambda name, commit: tmp_path)
    spec = dict(repository="https://github.com/Physical-Intelligence/openpi.git", revision=revision,
                files_sha256={name: sha256(data).hexdigest() for name, data in contents.items()})
    assert sources.base_files(store, spec)["uv.lock"] == b"lock"
    pins = {name: sha256(raw).hexdigest() for name, raw in packaging.items()}
    (tmp_path / check.CLIENT_PROJECT).write_bytes(b"uncommitted")
    selected = sources.base_files(store, spec, build_files=pins)
    assert packaging.items() <= selected.items() and spec["files_sha256"].keys() == contents.keys()
    with pytest.raises(ValueError, match="digest mismatch"):
        sources.base_files(store, spec, build_files={**pins, "LICENSE": "0" * 64})
    with pytest.raises(ValueError, match="conflicts"):
        sources.base_files(store, spec, build_files={"uv.lock": "0" * 64})
    with pytest.raises(ValueError, match="Missing regular"):
        sources.base_files(store, spec, build_files={"untracked": "0" * 64})
    spec["files_sha256"]["src.py"] = "a" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        sources.base_files(store, spec)


def repack(root, change=""):
    items = [{"path": name, "size": len(name), "sha256": sha256(name.encode()).hexdigest()}
             for name in sorted(sources.PROJECT_FILES)]
    identity = sha256(json.dumps(items, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    spec = dict(schema="robocasa-pi05-source.v1", repo="https://github.com/robocasa-benchmark/openpi",
                revision="a" * 40, archive_sha256="f" * 64, files=items, content_sha256=identity)
    data = BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        names = [item["path"] for item in items]
        if change == "missing":
            names.pop()
        if change in {"duplicate", "extra", "traversal"}:
            names.append({"duplicate": names[0], "extra": "installation.json", "traversal": "../escape"}[change])
        for name in names:
            entry = tarfile.TarInfo(name)
            if change == "link":
                entry.type, entry.linkname = tarfile.SYMTYPE, "elsewhere"
            entry.size = len(name)
            tar.addfile(entry, BytesIO((name.upper() if change == "changed" else name).encode()))
    digest = sha256(data.getvalue()).hexdigest()
    dest = root / "blobs/sha256" / digest[:2] / digest
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data.getvalue())
    return spec, digest, dest


@pytest.mark.parametrize("change", ["duplicate", "missing", "extra", "link", "traversal", "changed"])
def test_pinned_repack_cannot_inject_or_substitute_files(tmp_path, change):
    spec, digest, _ = repack(tmp_path, change)
    with pytest.raises(ValueError):
        sources.fork_files(tmp_path, digest, spec)
    assert not (tmp_path / "escape").exists()


def test_repack_and_upstream_archive_are_distinct_and_both_content_and_bytes_are_pinned(tmp_path):
    spec, digest, dest = repack(tmp_path)
    assert sources.fork_files(tmp_path, digest, spec)["uv.lock"] == b"uv.lock"
    with pytest.raises(ValueError, match="inventory"):
        sources.fork_files(tmp_path, digest, spec, include={"unregistered/evaluator.py"})
    with pytest.raises(ValueError, match="distinct"):
        sources.fork_files(tmp_path, digest, {**spec, "archive_sha256": digest})
    with pytest.raises(ValueError, match="inventory"):
        sources.fork_files(tmp_path, digest, {**spec, "content_sha256": "b" * 64})
    dest.write_bytes(b"modified")
    with pytest.raises(ValueError, match="independent digest"):
        sources.fork_files(tmp_path, digest, spec)


@pytest.fixture
def workspace():
    return openpi_files()


def test_assembled_workspace_uses_only_the_selected_commit_and_checks_each_file(tmp_path, workspace, monkeypatch):
    files, _, _, modules = workspace
    raw = {**files, **{key: b"pass" for key in modules}}
    for path, data in raw.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    git = check.build.git
    git(tmp_path, "init", "-q", "--template=")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qm", "frozen")
    revision = git(tmp_path, "rev-parse", "HEAD")
    name = "openpi-source"
    store = SimpleNamespace(packs={(name, revision)}, scratch=tmp_path, repository=lambda *_: tmp_path)
    layout = check.build_projects(*workspace, name)
    spec = dict(repository="https://example.invalid/openpi.git", revision=revision,
                files_sha256={k: sha256(data).hexdigest() for k, data in raw.items() if k not in check.BASE_BUILD_FILES})
    monkeypatch.setattr(check, "BASE_BUILD_FILES", layout["packaging_sha256"])
    (tmp_path / check.CLIENT_PROJECT).write_text("uncommitted")

    def run(verify):
        return check.base_projection(store, lambda _: json.dumps(spec).encode(), spec, layout["projects"], verify)

    assert not run(False)["checked"]
    result = run(True)
    assert result["checked"] and result["file_count"] == len(raw) and result["commit"] == revision
    assert [p["distribution"] for p in result["editable_sources"]] == ["openpi-client", "openpi"]
    spec["files_sha256"]["src/openpi/__init__.py"] = "0" * 64
    with pytest.raises(ValueError, match="Staged OpenPI source"):
        run(True)


def test_nested_editable_is_not_a_gitlink_and_the_two_clients_can_disagree(workspace):
    base = check.build_projects(*workspace, "openpi-source")
    assert base["projects"]["openpi"]["native_path_accepted"] is True
    assert base["build_tools_in_uv_lock"] == {}
    client = base["projects"]["openpi-client"]
    assert client["native_path_accepted"] is True and client["declaration_conflicts"] == {}
    assert client["checkout"] == "openpi-source"
    assert client["directory"] == "openpi-source/packages/openpi-client"
    assert client["build_system"] == {"requires": ["hatchling"], "build-backend": "hatchling.build"}
    files = workspace[0]
    files[check.CLIENT_PROJECT] = files[check.CLIENT_PROJECT].replace(b"numpy>=1.22.4,<2.0.0", b"tree>=0.2.4")
    fork = check.build_projects(*workspace, "openpi-robocasa-source")
    assert fork["packaging_sha256"][check.CLIENT_PROJECT] != base["packaging_sha256"][check.CLIENT_PROJECT]
    assert fork["projects"]["openpi"]["declaration_conflicts"] == {}
    assert fork["projects"]["openpi-client"]["declaration_conflicts"] == {
        "tree": {"installed_reference": None, "requested": ">=0.2.4"}}


@pytest.mark.parametrize("source,old,new", [
    ("pyproject.toml", b"hatchling.build", b"unregistered"),
    ("pyproject.toml", b"workspace = true", b"workspace = 1"),
    ("pyproject.toml", b"README.md", b"../other"),
    ("pyproject.toml", b">=3.11", b">=3.12"),
    (check.CLIENT_PROJECT, b'hatchling"', b'hatchling", "extra-tool"'),
    (check.CLIENT_PROJECT, b'[build-system]', b'[build-system]\nbackend-path = ["."]'),
    (check.CLIENT_PROJECT, b"0.1.0", b"0.1.1"),
    (check.CLIENT_PROJECT, b"openpi-client", b"other"),
])
def test_unknown_project_build_inputs_are_rejected(workspace, source, old, new):
    files = workspace[0]
    files[source] = files[source].replace(old, new)
    with pytest.raises(ValueError, match="OpenPI"):
        check.build_projects(*workspace, "openpi-source")


@pytest.mark.parametrize("fault", ["license", "client", "layout"])
def test_missing_or_misplaced_packaging_sources_block_the_layout(workspace, fault):
    files, packages, _, registered = workspace
    if fault == "license":
        del files["LICENSE"]
    elif fault == "client":
        registered.remove("packages/openpi-client/src/openpi_client/__init__.py")
    else:
        packages["openpi-client"]["source"] = {"editable": "other"}
    with pytest.raises(ValueError, match="OpenPI"):
        check.build_projects(*workspace, "openpi-source")


def test_builder_pins_are_separate_from_runtime_pins_and_reuse_overlapping_wheels():
    tools = check.build_tool_inputs()
    _, selected = check.selections(*settings())
    shared = tools.keys() & selected.keys()
    assert shared == {"packaging", "pluggy"}
    for name in shared:
        assert all(tools[name][key] == selected[name][key] for key in ("filename", "version", "sha256"))
    assert "poetry-core" in tools and "hatchling" in tools and "editables" in tools
    assert "setuptools" not in tools  # evdev and antlr4 products still need their own build contracts.


@pytest.mark.parametrize("fault", ["missing", "duplicate", "backend", "size", "url", "tag", "digest", "python"])
def test_reject_unreviewed_or_incomplete_builder_pins(fault):
    lock = json.loads(check.TOOLS_LOCK.read_bytes())
    row = next(r for r in lock["wheels"] if r["filename"].startswith("editables-"))
    if fault == "missing":
        lock["wheels"].remove(row)
    elif fault == "duplicate":
        lock["wheels"].append(row)
    elif fault == "backend":
        for key in ("filename", "url"):
            row[key] = row[key].replace("editables-0.5", "editables-0.1")
    elif fault == "size":
        row["bytes"] = True
    elif fault == "url":
        row["url"] += "?mirror"
    elif fault == "tag":
        for key in ("filename", "url"):
            row[key] = row[key].replace("py3-", "py2-")
    elif fault == "digest":
        row["sha256"] = "0" * 63
    else:
        lock["python_version"] = "3.10.12"
    with pytest.raises(ValueError, match="OpenPI build"):
        check.build_tool_inputs(lambda _: json.dumps(lock).encode())


def test_only_locked_builder_wheels_contribute_metadata_and_no_backend_is_executed(tmp_path):
    lock = json.loads(check.TOOLS_LOCK.read_bytes())
    tools = check.build_tool_inputs()
    paths = {}
    store = SimpleNamespace(wheels={"hatchling-1.0-py3-none-any.whl": "1" * 64}, blob=paths.__getitem__)
    missing = check.build_toolchain(store, True)
    assert set(missing["missing_target_wheels"]) == tools.keys() and not missing["dependencies_checked"]
    for row in lock["wheels"]:
        path = tmp_path / row["filename"]
        name, version = check.parse_wheel_filename(path.name)[:2]
        folder = f"{name}-{version}.dist-info"
        metadata = f"Name: {name}\nVersion: {version}\nRequires-Python: >=3.9\n"
        if name == "hatchling":
            metadata += 'Requires-Dist: tomli; python_version < "3.11"\nRequires-Dist: pluggy>=2\n'
        with ZipFile(path, "w") as archive:
            archive.writestr(folder + "/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
            archive.writestr(folder + "/METADATA", metadata)
            archive.writestr(name + "/build.py", "raise AssertionError('backend executed')")
        store.wheels[path.name] = row["sha256"] = sha256(path.read_bytes()).hexdigest()
        row["bytes"] = path.stat().st_size
        paths[row["sha256"]] = path

    def read(_):
        return json.dumps(lock).encode()

    assert not check.build_toolchain(store, False, read=read)["dependencies_checked"]
    found = check.build_toolchain(store, True, read=read)
    assert found["missing_target_wheels"] == [] and found["dependencies_checked"] and not found["installed"]
    assert found["metadata_conflicts"] == [["hatchling", "pluggy", ">=2", "1.6.0"]]
    path.write_bytes(b"x" * row["bytes"])
    with pytest.raises(ValueError, match="digest"):
        check.build_toolchain(store, True, read=read)
