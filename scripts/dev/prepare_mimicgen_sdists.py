"""Check or prepare native source-only packages, with an explicitly offline path."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

if __package__:
    from . import build_capability_image as build
    from .image_materials import MaterialCatalog
else:
    import build_capability_image as build
    from image_materials import MaterialCatalog


ROOT = Path(__file__).resolve().parents[2] / "config/runtime-specs"
BACKEND_LOCK = ROOT.parent / "requirements/native-builder.lock.txt"
SPECS = {"robocasa-mimicgen": ("gen-robocasa-mimicgen", "robocasa/mimicgen"),
         "libero-replay": ("replay-libero-cpu", "libero/generation")}
MIRROR = "https://pypi.tuna.tsinghua.edu.cn"
INPUT_HEADERS = ("linux/input.h", "linux/input-event-codes.h", "linux/uinput.h")
SYSTEM_INCLUDE = Path("/usr/include")
GCC_TOOLS = ("cc1", "collect2", "as", "ld")


def check_evdev_pin(pin):
    """Check the declaration without requiring a compiler on catalog consumers."""
    if (not isinstance(pin, dict)
            or not re.fullmatch(r"gcc-[0-9]+", pin.get("compiler", ""))
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", pin.get("version", ""))
            or pin.get("target") != "x86_64-linux-gnu"
            or not isinstance(pin.get("sha256"), dict)
            or pin["sha256"].keys() != {"gcc", *GCC_TOOLS, *INPUT_HEADERS, "uv", "python", "python_headers"}
            or any(not re.fullmatch("[a-f0-9]{64}", h) for h in pin["sha256"].values())):
        raise ValueError("Invalid evdev toolchain lock")


def registered(recipe, *, read=Path.read_bytes):
    """Verify the output wheel against the consumer's actual pinned runtime, before any build."""
    role, prefix = SPECS[recipe]
    spec = json.loads(read(ROOT / (prefix + "-build-sdists.json")))
    descriptor = ROOT / (prefix + "-image-build.json")
    runtime, = json.loads(read(descriptor))["runtimes"]
    lock = read(descriptor.parent / runtime["lock"])
    if (sha256(lock).hexdigest() != runtime["lock_sha256"]
            or not spec["python_version"].startswith(runtime["version"] + ".")):
        raise ValueError("Inconsistent native lock or interpreter for " + role)
    rows = spec["sdists"]
    if not re.fullmatch("[0-7]{3}", spec.get("wheel_umask", "")):
        raise ValueError("Missing or invalid wheel umask for " + role)
    lines = build.locked_wheel_requirements(lock)
    wheels = [r["wheel"] for r in rows]
    targets = {name: (hashes, names) for name, hashes, names in build.wheel_matches(lines, wheels, runtime["version"])}
    if not rows or len(set(wheels)) != len(rows) or len({r["source"] for r in rows}) != len(rows):
        raise ValueError("Expected unique source and wheel mappings")
    for row in rows:
        if row["name"] == "evdev":
            check_evdev_pin(row.get("toolchain"))
        hashes, names = targets.get(row["name"] + "==" + row["version"], (set(), []))
        if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*\.tar\.gz", row["source"])
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*\.whl", row["wheel"])
                or type(row["source_bytes"]) is not int or row["source_bytes"] <= 0
                or not re.fullmatch("[a-f0-9]{64}", row["source_sha256"])
                or row["wheel"] not in names or row["wheel_sha256"] not in hashes):
            raise ValueError("Invalid source mapping or unregistered wheel for " + row["name"])
    return spec


def download(row):
    official = urlsplit(row["url"])
    if official.scheme != "https" or official.netloc != "files.pythonhosted.org":
        raise ValueError("Unexpected registered sdist host")
    for url in (MIRROR + official.path, row["url"]):
        try:
            with urlopen(url, timeout=20) as response:
                if urlsplit(response.url).scheme != "https":
                    raise ValueError("Source archive must use HTTPS")
                return response.read(row["source_bytes"] + 1)
        except (URLError, TimeoutError):
            if url == row["url"]:
                raise


def resolve(row, cache, output, store):
    """Prefer an enrolled wheel, then sealed or supplied source bytes. Reject present corruption."""
    target = output / row["wheel"] if output is not None else None
    if target is not None and os.path.lexists(target):
        build.verify_existing_wheel(target, row["wheel_sha256"])
        return "wheel", target
    if store and store.wheels.get(row["wheel"]) == row["wheel_sha256"]:
        source = store.blob(row["wheel_sha256"])
        build.verify_existing_wheel(source, row["wheel_sha256"])
        return "catalog-wheel", source
    path = cache / row["source"] if cache is not None else None
    if store and store.sdists.get(row["source"]) == row["source_sha256"]:
        path = store.blob(row["source_sha256"])
    if path is not None and os.path.lexists(path):
        if not path.is_file() or path.resolve() != path.absolute():
            raise ValueError("Source archive must be an ordinary file")
        with path.open("rb") as stream:
            data = stream.read(row["source_bytes"] + 1)
    else:
        return "missing", None
    return "source", verified_source(row, data)


def verified_source(row, data):
    if len(data) != row["source_bytes"] or sha256(data).hexdigest() != row["source_sha256"]:
        raise ValueError("Source archive differs from its registered checksum: " + row["source"])
    return data


def backend_pins(spec, raw):
    """Pin the build environment independently of the target wheel and the user's uv cache."""
    lines = build.locked_wheel_requirements(raw)
    pins = {}
    for line in lines:
        requirement, checksum = line.split()
        name, version = requirement.split("==")
        if not re.fullmatch("[a-z0-9_]+", name) or name in pins or spec["build_constraints"].get(name) != version:
            raise ValueError("Build wheel lock conflicts with the enrolled constraints")
        pins[name] = (f"{name}-{version}-py3-none-any.whl", checksum.removeprefix("--hash=sha256:"))
    if pins.keys() != spec["build_constraints"].keys():
        raise ValueError("Incomplete build wheel lock")
    return pins


def backend_inputs(spec, directory, store):
    result = {}
    for filename, checksum in backend_pins(spec, BACKEND_LOCK.read_bytes()).values():
        source = None
        if store and store.wheels.get(filename) == checksum:
            source = store.blob(checksum)
        elif directory is not None and os.path.lexists(directory / filename):
            source = directory / filename
        if source is not None:
            if source.resolve() != source.absolute():
                raise ValueError("Build wheel must be an ordinary file: " + filename)
            build.verify_existing_wheel(source, checksum)
        result[filename] = (source, checksum)
    return result


def stage_backend(stage, wheels):
    links = stage / "backend"
    links.mkdir()
    for filename, (source, checksum) in wheels.items():
        if build.stage_local_wheel(source, links / filename, {checksum}) != checksum:
            raise ValueError("Build wheel changed during staging: " + filename)
    return ["--no-index", "--find-links", links.absolute(), "--no-cache"]


def evdev_toolchain(args, pin):
    """Resolve the actual compiler components and normalize the include path embedded in evdev."""
    env = {k: os.environ[k] for k in ("HOME", "TMPDIR") if k in os.environ}
    env.update(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8")

    def verify(key, path):
        with path.open("rb") as stream:
            if build.copy_digest(stream) != pin["sha256"][key]:
                raise ValueError("evdev toolchain checksum mismatch: " + key)

    def program(key, name, path=None):
        location = shutil.which(os.fspath(name), path=path)
        if not location:
            raise ValueError("Missing evdev build tool: " + str(name))
        exe = Path(location).absolute()
        verify(key, exe)
        return exe

    def query(*cmd):
        return subprocess.check_output(cmd, env=env, text=True).strip()

    cc = program("gcc", pin["compiler"], env["PATH"])
    if query(cc, "-dumpfullversion") != pin["version"] or query(cc, "-dumpmachine") != pin["target"]:
        raise ValueError("Unexpected evdev compiler version or target")
    for tool in GCC_TOOLS:
        program(tool, query(cc, "-print-prog-name=" + tool), env["PATH"])
    for header in INPUT_HEADERS:
        verify(header, SYSTEM_INCLUDE / header)
    python = program("python", args.python)
    uv = program("uv", args.uv)
    include = Path(query(python, "-I", "-S", "-c", "import sysconfig; print(sysconfig.get_path('include'))"))
    digest = sha256()
    for header in sorted(include.rglob("*.h")):
        digest.update(header.relative_to(include).as_posix().encode() + b"\0" + sha256(header.read_bytes()).digest())
    if digest.hexdigest() != pin["sha256"]["python_headers"]:
        raise ValueError("evdev toolchain checksum mismatch: python_headers")
    mapping = shlex.quote(f"-ffile-prefix-map={include}=/py/include/{include.name}")
    env.update(CC=f"{cc} -pthread", CFLAGS=f"-g0 {mapping}")
    return python, uv, env


def build_wheel(args, spec, row, data, backend, tools):
    python, uv, settings = tools
    environment = {**settings, "PYTHONHASHSEED": "0", "SOURCE_DATE_EPOCH": str(spec["source_date_epoch"]),
                   "LC_ALL": "C.UTF-8", "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1"}
    for option in ("UV_DEFAULT_INDEX", "UV_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL",
                   "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "UV_FIND_LINKS", "PIP_FIND_LINKS"):
        environment.pop(option, None)
    origins = [["--offline"]]
    if backend:
        environment = {k: v for k, v in environment.items() if not k.startswith(("UV_", "PIP_"))}
    if args.offline:
        environment.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", PIP_NO_INDEX="1",
                           PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1")
    else:
        origins.extend([["--default-index", MIRROR + "/simple"], ["--default-index", "https://pypi.org/simple"]])
    with tempfile.TemporaryDirectory(dir=args.output) as temp:
        stage = Path(temp)
        constraints = stage / "constraints.txt"
        constraints.write_text("".join(f"{k}=={v}\n" for k, v in sorted(spec["build_constraints"].items())))
        source = stage / row["source"]
        source.write_bytes(data)
        command = [uv, "build", source, "--wheel", "--no-sources", "--no-config", "--no-python-downloads",
                   "--python", python, "--build-constraints", constraints, "--out-dir", stage]
        command.extend(stage_backend(stage, backend) if backend else ["--cache-dir", args.uv_cache])
        for origin in origins:
            result = subprocess.run([*command, *origin], env=environment, umask=int(spec["wheel_umask"], 8))
            if result.returncode == 0:
                break
        result.check_returncode()
        built = stage / row["wheel"]
        build.verify_existing_wheel(built, row["wheel_sha256"])
        try:
            os.link(built, args.output / row["wheel"])
        except FileExistsError:
            build.verify_existing_wheel(args.output / row["wheel"], row["wheel_sha256"])


def prepare(args):
    spec = registered(args.recipe)
    store = MaterialCatalog(args.material_catalog, args.catalog_sha256, None) if args.material_catalog else None
    rows = spec["sdists"]
    inputs = [resolve(row, args.cache, args.output, store) for row in rows]
    missing = [row["source"] for row, (state, _) in zip(rows, inputs) if state == "missing"]
    backend = {}
    needs_build = any(state in {"source", "missing"} for state, _ in inputs)
    if needs_build and (store or args.build_wheelhouse is not None):
        backend = backend_inputs(spec, args.build_wheelhouse, store)
    absent = sorted(name for name, (path, _) in backend.items() if path is None)
    if args.check_materials:
        print(json.dumps({
            "build_wheels": {name: checksum for name, (_, checksum) in backend.items()},
            "missing_build_wheels": absent,
            "role": SPECS[args.recipe][0], "python": spec["python_version"],
            "build_constraints": spec["build_constraints"], "builder_checked": False, "missing": missing,
            "catalog": store.receipt() if store else None,
            "inputs": [{**row, "verified": state} for row, (state, _) in zip(rows, inputs)],
        }, sort_keys=True))
        return 2 if missing or absent else 0
    if missing and args.offline:
        raise ValueError("Missing offline source archives: " + ", ".join(missing))
    if absent:
        raise ValueError("Missing locked build wheels: " + ", ".join(absent))
    if needs_build:
        native = next((r for r, (state, _) in zip(rows, inputs)
                       if r["name"] == "evdev" and state in {"source", "missing"}), None)
        tools = (evdev_toolchain(args, native["toolchain"]) if native
                 else (args.python, args.uv, {**os.environ, "CFLAGS": "-g0"}))
        version = subprocess.check_output([tools[0], "-I", "-S", "-c", "import platform;print(platform.python_version())"],
                                          env=tools[2], text=True).strip()
        if version != spec["python_version"]:
            raise ValueError("Use the registered CPython version for these native wheels")
    args.output.mkdir(parents=True, exist_ok=True)
    for row, (state, source) in zip(rows, inputs):
        if state == "source":
            build_wheel(args, spec, row, source, backend, tools)
        elif state == "missing":
            build_wheel(args, spec, row, verified_source(row, download(row)), backend, tools)
        elif state == "catalog-wheel":
            if not build.stage_local_wheel(source, args.output / row["wheel"], {row["wheel_sha256"]}):
                raise ValueError("Catalog wheel changed during staging")
        print(row["wheel"], row["wheel_sha256"], flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe", choices=SPECS, default="robocasa-mimicgen")
    parser.add_argument("--check-materials", action="store_true", help="Check inputs only. Missing files return status 2")
    parser.add_argument("--material-catalog", type=Path, help="Use sealed wheels and sdists offline")
    parser.add_argument("--catalog-sha256")
    parser.add_argument("--build-wheelhouse", type=Path, help="Offline directory of pinned build dependency wheels")
    parser.add_argument("--offline", action="store_true", help="Disable source fetch and all online uv retries")
    for option in ("uv", "python", "cache", "uv-cache", "output"):
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args()
    if (args.material_catalog is None) != (args.catalog_sha256 is None):
        parser.error("Use --material-catalog and --catalog-sha256 together")
    if not args.cache and not args.material_catalog:
        parser.error("Choose a source cache or a sealed material catalog")
    sealed = args.material_catalog is not None or args.build_wheelhouse is not None
    if not args.check_materials and not (args.uv and args.python and args.output and (sealed or args.uv_cache)):
        parser.error("Use --uv, --python, --output and a catalog, --build-wheelhouse or --uv-cache")
    args.offline = (args.offline or args.check_materials or sealed
                    or os.environ.get("SIM_BUILD_OFFLINE") == "1"
                    or any(os.environ.get(key, "").lower() in {"1", "true", "yes", "on"}
                           for key in ("UV_OFFLINE", "PIP_NO_INDEX")))
    try:
        return prepare(args)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
