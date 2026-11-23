"""Install and check the exact provider environments recorded by the image builder."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import pwd
import subprocess
import tempfile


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

        if not dest.exists() or not verify(dest):
            with tempfile.TemporaryDirectory(dir=cache) as directory:
                downloader = pwd.getpwnam("_apt")
                os.chown(directory, downloader.pw_uid, downloader.pw_gid)
                temporary = Path(directory) / "package.deb"
                subprocess.run(
                    [
                        "/usr/lib/apt/apt-helper",
                        "-o",
                        "Acquire::Retries=3",
                        "download-file",
                        package["url"],
                        str(temporary),
                        "SHA256:" + package["sha256"],
                    ],
                    check=True,
                )
                if not verify(temporary):
                    raise ValueError("System library digest or size differs: " + package["name"])
                temporary.replace(dest)
        return str(dest)

    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(checked, spec["packages"]))
    subprocess.run(["dpkg", "--install", *paths], check=True)


def runtimes():
    base = Path("/opt/native-build")
    spec = json.loads((base / "inventory.json").read_text())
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
        indexes = []
        if any(Path("/opt/native-wheels").glob("*.whl")):
            indexes = ["--no-index", "--find-links", "/opt/native-wheels"]
        elif "pytorch_channel" in runtime:
            indexes = ["--extra-index-url", "https://download.pytorch.org/whl/" + runtime["pytorch_channel"]]
        subprocess.run(
            [
                python,
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "--require-hashes",
                *indexes,
                "-r",
                str(base / "locks" / (runtime["name"] + ".txt")),
            ],
            check=True,
        )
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
        subprocess.run(
            [
                python,
                "-c",
                "import importlib,sys; [importlib.import_module(m) for m in sys.argv[1:]]",
                *runtime["imports"],
            ],
            check=True,
        )
    bindings = {
        "runtimes": {
            key: {"python": "/app/.runtimes/envs/" + name + "/bin/python"}
            for key, name in spec["catalog_bindings"].items()
        }
    }
    target = Path("/app/config/kubernetes/runtime-bindings.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(bindings) + "\n")


def verify_sources():
    spec = json.loads(Path("/opt/native-build/inventory.json").read_text())
    for entry in spec["sources"]:
        root = Path("/app/.runtimes/sources") / entry["destination"]
        prefix = ["git", "--no-optional-locks", "-C", str(root)]
        head = subprocess.check_output([*prefix, "rev-parse", "HEAD"], text=True).strip()
        changes = subprocess.check_output([*prefix, "status", "--porcelain", "--untracked-files=no"])
        if head != entry["commit"] or changes:
            raise ValueError("Image user cannot read the original clean native source commit")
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
    options = parser.parse_args()
    if options.system:
        system_packages()
    elif options.verify_sources:
        verify_sources()
    else:
        runtimes()
