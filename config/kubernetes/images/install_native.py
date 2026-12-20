"""Install and check the exact provider environments recorded by the image builder."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


def system_packages():
    spec = json.loads(Path("/opt/native-build/system.json").read_text())
    if not spec:
        return
    release = dict(row.split("=", 1) for row in Path("/etc/os-release").read_text().splitlines() if "=" in row)
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    if (release["ID"].strip('"'), release["VERSION_CODENAME"].strip('"'), arch) != (
        spec["distribution"],
        spec["codename"],
        spec["architecture"],
    ):
        raise ValueError("The base distribution differs from its system package lock")
    cache = Path("/var/cache/sim-packages")
    cache.mkdir(parents=True, exist_ok=True)

    def checked(package):
        dest = cache / (package["sha256"] + ".deb")

        def verify(path):
            if path.stat().st_size != package["size"]:
                return False
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024**2), b""):
                    digest.update(block)
            return digest.hexdigest() == package["sha256"]

        provided = Path("/opt/locked-debs") / dest.name
        if provided.exists():
            if not verify(provided):
                raise ValueError("Local system library differs from its lock: " + package["name"])
            return str(provided)
        if os.environ.get("SIM_BUILD_OFFLINE") == "1":
            raise ValueError("Offline build is missing a locked system package: " + package["name"])
        if not dest.exists() or not verify(dest):
            with tempfile.TemporaryDirectory(dir=cache) as directory:
                downloader = pwd.getpwnam("_apt")
                os.chown(directory, downloader.pw_uid, downloader.pw_gid)
                temporary = Path(directory) / "package.deb"
                official = package["url"]
                mirror = os.environ.get("DEBIAN_MIRROR", "").rstrip("/")
                urls = [mirror + urlsplit(official).path, official] if mirror else [official]
                for url in dict.fromkeys(urls):
                    result = subprocess.run(
                        ["/usr/lib/apt/apt-helper", "-o", "Acquire::Retries=1", "download-file",
                         url, str(temporary), "SHA256:" + package["sha256"]],
                        text=True, capture_output=True,
                    )
                    if result.returncode == 0:
                        break
                    print(result.stderr, file=sys.stderr, end="", flush=True)
                    if url == official or "hash sum mismatch" in (result.stdout + result.stderr).lower():
                        result.check_returncode()
                    temporary.unlink(missing_ok=True)
                if not verify(temporary):
                    raise ValueError("System library digest or size differs: " + package["name"])
                temporary.replace(dest)
        return str(dest)

    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(checked, spec["packages"]))
    subprocess.run(["dpkg", "--install", *paths], check=True)


def verify_imports(python, runtime):
    subprocess.run(
        [python, "-c", "import importlib,sys; [importlib.import_module(m) for m in sys.argv[1:]]",
         *runtime["imports"]], check=True,
    )


def runtimes():
    base = Path("/opt/native-build")
    spec = json.loads((base / "dependencies.json").read_text())
    for runtime in spec["runtimes"]:
        executable = runtime["python"]
        version = subprocess.check_output(
            [executable, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], text=True
        ).strip()
        if version != runtime["version"]:
            raise ValueError("Native interpreter differs from locked runtime " + runtime["name"])
        env = Path("/app/.runtimes/envs") / runtime["name"]
        subprocess.run([executable, "-m", "venv", str(env)], check=True)
        python = str(env / "bin/python")
        lock = base / "locks" / (runtime["name"] + ".txt")
        wheels = Path("/var/cache/native-wheels") / runtime["lock_sha256"]
        prepare = [python, "/opt/build-tools/scripts/dev/prepare_worker_wheels.py",
                   "--install", "--lock", str(lock), "--cache", "/opt/native-wheels", "--output", str(wheels)]
        if "pytorch_channel" in runtime:
            prepare.extend(["--pytorch-channel", runtime["pytorch_channel"]])
        # Some locked wheels (e.g. peft) depend on an editable from a pinned checkout.
        # Install only hashed inputs in this layer. Resolve the full lock once that provider exists.
        if runtime.get("resolve_after_editables"):
            prepare.append("--no-deps")
        subprocess.run(prepare, check=True)
        if not runtime.get("resolve_after_editables"):
            subprocess.run([python, "-m", "pip", "check"], check=True)
        if runtime.get("install_ffmpeg_tool"):
            binary = Path(subprocess.check_output(
                [python, "-I", "-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"],
                text=True,
            ).strip()).resolve(strict=True)
            if not binary.is_relative_to(env) or not os.access(binary, os.X_OK):
                raise ValueError("The media tool must come from the locked runtime distribution")
            target = Path("/app/.runtimes/tools/bin/ffmpeg")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(binary, target)
        if not runtime.get("resolve_after_editables"):
            verify_imports(python, runtime)
    bindings = {
        "runtimes": {
            key: {"python": "/app/.runtimes/envs/" + name + "/bin/python"}
            for key, name in spec["catalog_bindings"].items()
        }
    }
    target = Path("/app/config/kubernetes/runtime-bindings.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(bindings) + "\n")


def verify_editables(packages):
    from importlib.metadata import distribution

    for package in packages:
        dist = distribution(package["distribution"])
        link = json.loads(dist.read_text("direct_url.json") or "{}")
        source = Path("/app/.runtimes/sources") / package["directory"]
        if (dist.version != package["version"] or link.get("dir_info", {}).get("editable") is not True
                or link.get("url") != source.as_uri()):
            raise ValueError("Installed editable differs from the pinned checkout: " + package["directory"])


def late_resolutions(dependencies, inventory):
    expected = {row["name"]: row for row in dependencies if row.get("resolve_after_editables")}
    selected = {row["name"]: row for row in inventory if row.get("resolve_after_editables")}
    if expected.keys() != selected.keys():
        raise ValueError("Delayed native checks differ from the dependency layer")
    for name, row in expected.items():
        entry = selected[name]
        if (row["resolve_after_editables"] is not True or entry["resolve_after_editables"] is not True
                or sum(r["name"] == name for r in dependencies) != 1 or sum(r["name"] == name for r in inventory) != 1
                or any(row[key] != entry.get(key) for key in row)
                or not (entry.get("editable_source") or entry.get("editable_sources")) or "compatibility" in entry):
            raise ValueError("Delayed native checks require matching runtime and editable source settings")
    return set(expected)


def resolve_installed(python, lock, runtime):
    if hashlib.sha256(lock.read_bytes()).hexdigest() != runtime["lock_sha256"]:
        raise ValueError("Runtime lock changed before editable dependency resolution")
    # No index, no alternative wheel directory and no writes. All requirements and
    # selected extras must be satisfied by the installed wheels and checked sources.
    subprocess.run([python, "-I", "-m", "pip", "install", "--dry-run", "--no-index",
                    "--no-cache-dir", "--require-hashes", "--only-binary=:all:", "-r", str(lock)], check=True)


def install_registered_sources():
    base = Path("/opt/native-build")
    inventory = json.loads((base / "inventory.json").read_bytes())
    dependencies = json.loads((base / "dependencies.json").read_bytes())
    late = late_resolutions(dependencies["runtimes"], inventory["runtimes"])
    for entry in inventory["runtimes"]:
        contract = entry.get("compatibility")
        packages = [entry["editable_source"]] if "editable_source" in entry else entry.get("editable_sources", [])
        if not contract and not packages:
            continue
        python = Path("/app/.runtimes/envs") / entry["name"] / "bin/python"
        sources = contract["sources"].values() if contract else packages
        selected = []
        for source in sources:
            selected.extend(("--editable", str(Path("/app/.runtimes/sources") / source["directory"])))
        subprocess.run([python, "-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation",
                        "--use-pep517", *selected], check=True)
        if packages:
            subprocess.run([python, "-I", __file__, "--verify-editables", json.dumps(packages)], check=True)
            if entry["name"] in late:
                resolve_installed(python, base / "locks" / (entry["name"] + ".txt"), entry)
            subprocess.run([python, "-m", "pip", "check"], check=True)
            if entry["name"] in late:
                verify_imports(python, entry)


def check_mimicgen_diagnostics(status, output, contract):
    if status != 1 or sorted(output.splitlines()) != contract["pip_check"]:
        raise ValueError("pip check differs from the four enrolled robomimic metadata conflicts")


def verify_mimicgen():
    from importlib import import_module, metadata

    inventory = json.loads(Path("/opt/native-build/inventory.json").read_bytes())
    runtime, = (r for r in inventory["runtimes"] if r.get("compatibility"))
    contract = runtime["compatibility"]
    expected_root = Path("/app/.runtimes/envs") / runtime["name"]
    if Path(sys.prefix) != expected_root:
        raise ValueError("MimicGen package verification requires its isolated interpreter")
    observed = {}
    for dist in metadata.distributions():
        name = re.sub("[-_.]+", "-", dist.metadata["Name"]).lower()
        if name in observed and observed[name] != dist.version:
            raise ValueError("Conflicting installed distribution versions")
        observed[name] = dist.version
    if observed != contract["packages"]:
        raise ValueError("Installed MimicGen distributions differ from the complete frozen package set")
    outcome = subprocess.run([sys.executable, "-m", "pip", "check"], stdout=subprocess.PIPE, text=True)
    print(outcome.stdout, end="", flush=True)
    check_mimicgen_diagnostics(outcome.returncode, outcome.stdout, contract)
    for module, source in contract["sources"].items():
        expected = Path("/app/.runtimes/sources") / source["directory"] / module / "__init__.py"
        if Path(import_module(module).__file__).resolve(strict=True) != expected.resolve(strict=True):
            raise ValueError("Imported MimicGen module differs from its frozen source: " + module)


def verify_sources():
    spec = json.loads(Path("/opt/native-build/inventory.json").read_text())
    for entry in spec["sources"]:
        root = Path("/app/.runtimes/sources") / entry["destination"]
        prefix = ["git", "--no-optional-locks", "-C", str(root)]
        head = subprocess.check_output([*prefix, "rev-parse", "HEAD"], text=True).strip()
        changes = subprocess.check_output([*prefix, "status", "--porcelain", "--untracked-files=no"])
        if head != entry["commit"] or changes:
            raise ValueError("Image user cannot read the original clean native source commit")
    for runtime in spec["runtimes"]:
        if runtime.get("compatibility"):
            with tempfile.TemporaryDirectory(prefix="mimicgen-verification-") as scratch:
                python = Path("/app/.runtimes/envs") / runtime["name"] / "bin/python"
                subprocess.run([python, "-I", __file__, "--verify-mimicgen"], check=True,
                               env={**os.environ, "HOME": scratch, "MPLCONFIGDIR": scratch, "NUMBA_CACHE_DIR": scratch,
                                    "PIP_NO_CACHE_DIR": "1", "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl"})
    planner = spec["catalog_bindings"].get("generation-maniskill")
    if planner is not None:
        from scripts.setup.setup_generation_maniskill import verify_generation_runtime

        with tempfile.TemporaryDirectory(prefix="planner-verification-") as scratch:
            verify_generation_runtime(
                Path("/app/.runtimes/envs") / planner / "bin/python",
                {**os.environ, "MPLCONFIGDIR": scratch},
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system", action="store_true")
    parser.add_argument("--verify-sources", action="store_true")
    parser.add_argument("--install-sources", action="store_true")
    parser.add_argument("--verify-mimicgen", action="store_true")
    parser.add_argument("--verify-editables")
    options = parser.parse_args()
    if options.system:
        system_packages()
    elif options.verify_sources:
        verify_sources()
    elif options.install_sources:
        install_registered_sources()
    elif options.verify_editables is not None:
        verify_editables(json.loads(options.verify_editables))
    elif options.verify_mimicgen:
        verify_mimicgen()
    else:
        runtimes()
