"""Run a candidate or workstation tool from verified wheel sources without a local environment."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
from zipfile import BadZipFile


ROOT = Path(__file__).resolve().parents[2]
YAML_TOOLS = (
    "plan_cpu_checks", "plan_workstation_storage", "check_workstation_pilot",
    "seed_recovery", "manage_release_images", "plan_gpu_plugin",
)
POSTGRES_TOOLS = ("check_workstation_disk", "configure_cluster_pools")
COMMANDS = YAML_TOOLS + POSTGRES_TOOLS + (
    "plan_candidate_materials", "ingest_candidate_wheels", "check_candidate_sources", "check_candidate_wheels",
    "check_libero_materials", "check_libero_products", "check_openpi_materials", "ingest_openpi_source",
    "check_oft_inputs", "check_robocasa_inputs", "check_robotwin_inputs", "build_native_candidate",
    "build_libero_products", "libero_candidate", "ingest_openpi_tools",
    "build_candidate_sdists", "build_openpi_lerobot", "openpi_candidate",
    "octo_candidate", "robodojo_candidate", "robotwin_candidate",
    "store_candidate_products", "review_native_candidates", "build_native_batch",
)
PACKAGES = ("packaging", "tomli") if sys.version_info < (3, 11) else ("packaging",)


def inputs(lock, packages):
    from scripts.dev.wheel_inputs import locked_wheel_requirements

    selected = {}
    for line in locked_wheel_requirements(lock):
        spec, *hashes = line.split()
        name, version = spec.split("==")
        key = name.partition("[")[0].lower()
        if key in packages:
            if name != key or key in selected or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", version):
                raise ValueError("Ambiguous tool dependency: " + name)
            selected[key] = version, {h.removeprefix("--hash=sha256:") for h in hashes}
    if selected.keys() != set(packages):
        raise ValueError("Incomplete tool pins in the platform lock")
    return selected


def prepare(store, folder, selected):
    """Private ZIP copies avoid both installing packages and importing from mutable catalog paths."""
    from scripts.dev.ingest_image_materials import wheel_tags

    prepared = {}
    for name, (version, allowed) in selected.items():
        if name == "pyyaml":
            from scripts.dev.build_capability_image import linux_wheel_candidate

            # Reuse the control image's locked CPython 3.10 wheel. ZIP imports expose
            # the Python parser without installing the platform extension.
            matches = [file for file, digest in store.wheels.items()
                       if file.lower().startswith(f"pyyaml-{version}-cp310-cp310-")
                       and file.endswith(".whl") and linux_wheel_candidate(file, "3.10") and digest in allowed]
            if len(matches) != 1:
                raise ValueError("Expected one locked control PyYAML wheel")
            filename = matches[0]
        else:
            filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
        pin = store.wheels.get(filename)
        if pin not in allowed:
            raise ValueError("Missing or conflicting tool wheel: " + filename)
        with store.blob(pin).open("rb") as handle:
            content = handle.read((2 << 20) + 1)
        if len(content) > 2 << 20 or sha256(content).hexdigest() != pin:
            raise ValueError("Invalid or oversized tool wheel: " + filename)
        path = folder / filename
        with path.open("xb") as stream:
            stream.write(content)
        wheel_tags(filename, path)
        prepared[name] = path
    return prepared


def load_packages(prepared, selected):
    """Database tools use the platform's pure Python adapter and the host libpq, never a native wheel."""
    from importlib.metadata import version

    runtime = {}
    if "psycopg" in prepared:
        os.environ["PSYCOPG_IMPL"] = "python"
    sys.path[:0] = [str(path) for path in prepared.values()]
    for package, path in prepared.items():
        name = "yaml" if package == "pyyaml" else package.replace("-", "_")
        module = import_module(name)
        if name == "typing_extensions":
            source, installed = path / "typing_extensions.py", version(package)
        else:
            source, installed = path / name / "__init__.py", module.__version__
        if installed != selected[package][0] or module.__file__ != str(source):
            raise ValueError("Unexpected tool origin or version: " + name)
        if name == "yaml" and module.__with_libyaml__ is not False:
            raise ValueError("Expected the pure Python YAML parser")
        if name == "psycopg":
            if module.pq.__impl__ != "python":
                raise ValueError("Expected the pure Python PostgreSQL adapter")
            runtime["libpq_version"] = module.pq.version()
    return runtime


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tools", required=True, nargs=2, metavar=("CATALOG", "SHA256"))
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        parser.error("Run with python3 -I -S -B")
    lock_name = "local.lock.txt"
    packages = ("pyyaml",) if options.command in YAML_TOOLS else PACKAGES
    modules = {*packages, "yaml", "_yaml"}
    if options.command in POSTGRES_TOOLS:
        lock_name = "postgres.lock.txt"
        packages = ("psycopg", "typing-extensions")
        modules = {"psycopg", "psycopg_binary", "psycopg_c", "typing_extensions"}
    if any(k.partition(".")[0] in modules for k in sys.modules):
        parser.error("Unexpected preloaded tool dependency")
    sys.path.append(str(ROOT))
    from scripts.dev.image_materials import MaterialCatalog

    with ExitStack() as files:
        try:
            store = MaterialCatalog(*options.tools, None)
            lock = (ROOT / "config/requirements" / lock_name).read_bytes()
            selected = inputs(lock, packages)
            temp = files.enter_context(tempfile.TemporaryDirectory(prefix="candidate-tools-"))
            prepared = prepare(store, Path(temp), selected)
            runtime = load_packages(prepared, selected)
        except (OSError, ValueError, AttributeError, KeyError, TypeError, ImportError, BadZipFile) as exc:
            parser.error(str(exc))
        print(json.dumps({"command": options.command, "tools_catalog": store.checksum,
                          "lock_sha256": sha256(lock).hexdigest(), **runtime,
                          "tools": {p.name: store.wheels[p.name] for p in prepared.values()}}), file=sys.stderr)
        sys.argv = [options.command, *options.args]
        runpy.run_module("scripts.dev." + options.command, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
