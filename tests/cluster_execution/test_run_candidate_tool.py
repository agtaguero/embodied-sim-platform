"""Bootstrap checks use synthetic ZIPs and an isolated interpreter without site packages."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from scripts.dev import run_candidate_tool as tool


def fixture(tmp_path, fault="", command="plan_candidate_materials", *, pilot=False):
    project = tmp_path / "project"
    dev = project / "scripts/dev"
    dev.mkdir(parents=True)
    # Keep the real catalog, lock and WHEEL checks. Stand in only for the selected CLI.
    for src in Path(tool.__file__).parent.glob("*.py"):
        shutil.copyfile(src, dev / src.name)
    script = dev / (command + ".py")
    monitor = command in {"check_workstation_disk", "configure_cluster_pools"}
    module = "psycopg" if monitor else "yaml" if pilot else "packaging"
    script.write_text(
        f"import json, sys, {module} as dependency\n"
        "print(json.dumps(dict(argv=sys.argv[1:], package=dependency.__file__, site='site' in sys.modules)))\n"
        "raise SystemExit(7)\n")
    mock = tmp_path / "poison"
    mock.mkdir()
    (mock / (module + ".py")).write_text("raise AssertionError('unexpected PYTHONPATH override')")
    lock = project / "config/requirements" / ("postgres.lock.txt" if monitor else "local.lock.txt")
    lock.parent.mkdir(parents=True)
    base = tmp_path / "storage"
    catalog = base / "manifests/sample/catalog.json"
    catalog.parent.mkdir(parents=True)
    ledger = dict(schema="sim-local.materials-catalog.v1", batch="sample", items={}, objects={})
    pins = []
    names = ("psycopg", "typing-extensions") if monitor else ("pyyaml",) if pilot else tool.PACKAGES
    for name in names:
        version = "2.1"
        tag = "cp310-cp310-manylinux2014_x86_64" if pilot else "py3-none-any"
        if fault == "abi":
            tag = "cp311-cp311-manylinux2014_x86_64"
        dist = "PyYAML" if pilot else name.replace("-", "_")
        filename = f"{dist}-{version}-{tag}.whl"
        binary = BytesIO()
        with ZipFile(binary, "w") as archive:
            body = f"__version__ = '{'3.0' if fault == 'version' else version}'"
            if pilot:
                body += f"\n__with_libyaml__ = {fault == 'native'}"
            if name == "psycopg":
                body += ("\nimport os\nclass pq:\n"
                         "    __impl__ = " + ("'binary'" if fault == "native" else "os.environ['PSYCOPG_IMPL']") + "\n"
                         "    def version(): return 140005")
            if name == "typing-extensions":
                archive.writestr("typing_extensions.py", "")
                version_field = "3.0" if fault == "metadata" else version
                archive.writestr(f"{dist}-{version}.dist-info/METADATA", f"Name: {name}\nVersion: {version_field}\n")
            else:
                archive.writestr(f"{'yaml' if pilot else name}/__init__.py", body)
            if fault == "tag":
                tag = "py2-none-any"
            archive.writestr(f"{dist}-{version}.dist-info/WHEEL", f"Wheel-Version: 1.0\nTag: {tag}\n")
        content = binary.getvalue()
        pin = sha256(content).hexdigest()
        path = base / "blobs/sha256" / pin[:2] / pin
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * len(content) if fault == "bytes" else content)
        ledger["objects"][pin] = dict(path=path.relative_to(base).as_posix(), bytes=len(content))
        if fault != "absent":
            ledger["items"][name] = dict(state="cached", kind="wheel", blob_sha256=pin,
                                         filename=filename, expected_sha256=pin)
        pins.append(f"{name}=={version} --hash=sha256:{'0' * 64 if fault == 'lock' else pin}")
    lock.write_text("\n".join(pins) + "\n")
    catalog.write_text(json.dumps(ledger))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    checksum = sha256(catalog.read_bytes()).hexdigest() if fault != "catalog" else "1" * 64

    def launch(*flags, command="plan_candidate_materials"):
        return subprocess.run(
            [sys.executable, *flags, str(dev / Path(tool.__file__).name), "--tools", str(catalog), checksum,
             command, "--some-flag", "a b"], cwd=mock, timeout=15, capture_output=True, text=True,
            env={"PYTHONPATH": str(mock), "TMPDIR": str(scratch), "PATH": os.defpath})

    return launch, scratch


@pytest.mark.parametrize("command", ["plan_candidate_materials", "ingest_openpi_source", "ingest_openpi_tools",
                                     "openpi_candidate", "octo_candidate", "robotwin_candidate", "robodojo_candidate",
                                     "store_candidate_products", "review_native_candidates"])
def test_launcher_uses_only_pinned_dependencies_and_preserves_status(tmp_path, command):
    launch, scratch = fixture(tmp_path, command=command)
    run = launch("-I", "-S", "-B", command=command)
    assert run.returncode == 7, run.stderr
    result = json.loads(run.stdout)
    assert result["argv"] == ["--some-flag", "a b"] and not result["site"]
    package = Path(result["package"])
    assert package.is_relative_to(scratch)
    assert "packaging-2.1-py3-none-any.whl" in package.parts
    assert len(json.loads(run.stderr)["tools"]) == len(tool.PACKAGES)
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("fault", ["bytes", "lock", "catalog", "absent", "tag", "version"])
def test_launcher_never_starts_the_requested_tool_on_mismatch(tmp_path, fault):
    launch, scratch = fixture(tmp_path, fault)
    run = launch("-I", "-S", "-B")
    assert run.returncode == 2 and "error:" in run.stderr
    assert not run.stdout and not list(scratch.iterdir())


@pytest.mark.parametrize("args,command", [(("-I", "-S"), "plan_candidate_materials"),
                                          (("-I", "-B"), "plan_candidate_materials"),
                                          (("-S", "-B"), "plan_candidate_materials"),
                                          (("-I", "-S", "-B"), "fetch_candidate_wheels"),
                                          (("-I", "-S", "-B"), "other.module")])
def test_no_implicit_imports_or_arbitrary_commands(tmp_path, args, command):
    launch, scratch = fixture(tmp_path)
    run = launch(*args, command=command)
    assert run.returncode == 2 and not run.stdout
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("command", ["check_workstation_disk", "configure_cluster_pools"])
def test_host_storage_tools_use_the_locked_python_adapter_and_system_client(tmp_path, command):
    launch, scratch = fixture(tmp_path, command=command)
    run = launch("-ISB", command=command)
    assert run.returncode == 7, run.stderr
    result = json.loads(run.stdout)
    assert result["argv"] == ["--some-flag", "a b"] and not result["site"]
    assert Path(result["package"]).is_relative_to(scratch)
    receipt = json.loads(run.stderr)
    assert receipt["libpq_version"] == 140005
    assert set(receipt["tools"]) == {"psycopg-2.1-py3-none-any.whl", "typing_extensions-2.1-py3-none-any.whl"}
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("fault", ["bytes", "lock", "absent", "native", "metadata", "version", "tag"])
def test_host_check_rejects_wrong_driver_before_dispatch(tmp_path, fault):
    launch, scratch = fixture(tmp_path, fault, "check_workstation_disk")
    run = launch("-ISB", command="check_workstation_disk")
    assert run.returncode == 2 and "error:" in run.stderr and "invalid choice" not in run.stderr
    assert not run.stdout and not list(scratch.iterdir())


@pytest.mark.parametrize("bad", ["other==1", "packaging[other]==1", "packaging==1b0", "Packaging==1"])
def test_reject_ambiguous_tool_pins(bad):
    line = (bad + " --hash=sha256:" + "0" * 64 + "\n").encode()
    with pytest.raises(ValueError):
        tool.inputs(line, ("packaging",))
    with pytest.raises(ValueError):
        tool.inputs(line + line + (b"packaging==2 --hash=sha256:" + b"a" * 64), ("packaging", "other"))


@pytest.mark.parametrize("command", ["plan_cpu_checks", "check_workstation_pilot", "plan_workstation_storage",
                                     "seed_recovery", "manage_release_images", "plan_gpu_plugin"])
def test_workstation_tools_use_only_the_yaml_sources_in_the_pinned_control_wheel(tmp_path, command):
    launch, scratch = fixture(tmp_path, command=command, pilot=True)
    run = launch("-ISB", command=command)
    assert run.returncode == 7, run.stderr
    result = json.loads(run.stdout)
    assert result["argv"] == ["--some-flag", "a b"] and not result["site"]
    wheel, = json.loads(run.stderr)["tools"]
    assert wheel == "PyYAML-2.1-cp310-cp310-manylinux2014_x86_64.whl"
    package = Path(result["package"])
    assert package.is_relative_to(scratch) and package.parts[-3:] == (wheel, "yaml", "__init__.py")
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("fault", ["lock", "bytes", "absent", "tag", "version", "abi", "native"])
def test_pilot_rejects_a_mismatched_or_native_parser_before_loading_the_tool(tmp_path, fault):
    launch, scratch = fixture(tmp_path, fault, "plan_cpu_checks", pilot=True)
    run = launch("-ISB", command="plan_cpu_checks")
    assert run.returncode == 2 and "error:" in run.stderr and "invalid choice" not in run.stderr
    assert not run.stdout and not list(scratch.iterdir())


def test_libero_builder_and_review_are_available_but_the_raw_worker_is_not(tmp_path):
    launch, scratch = fixture(tmp_path)
    dev = tmp_path / "project/scripts/dev"
    for command in ("build_libero_products", "libero_candidate"):
        shutil.copyfile(dev / "plan_candidate_materials.py", dev / (command + ".py"))
        run = launch("-I", "-S", "-B", command=command)
        assert run.returncode == 7 and json.loads(run.stderr)["command"] == command
    blocked = launch("-I", "-S", "-B", command="libero_wheel_worker")
    assert blocked.returncode == 2 and "invalid choice" in blocked.stderr
    assert not list(scratch.iterdir())
