"""Install pinned cuRobo sources with a system or project-local CUDA compiler."""
import argparse
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from scripts.setup.bootstrap_tools import download


# Linux x86-64 components from NVIDIA's redistrib_12.8.1.json.
COMPONENTS = {
    "cuda_nvcc": ("12.8.93", "9961b3484b6b71314063709a4f9529654f96782ad39e72bf1e00f070db8210d3"),
    "cuda_cccl": ("12.8.90", "0740e9e01e4f15e17c5ab8d68bba4f8ec0eb6b84edccba4ac45112d2d2174e4b"),
    "cuda_cudart": ("12.8.90", "8d566b5fe745c46842dc16945cf36686227536decd2302c372be86da37faca68"),
}


def compiler(root, override=None):
    if override:
        path = Path(override).resolve()
        if not os.access(path / "bin/nvcc", os.X_OK):
            raise ValueError(f"Missing nvcc under the configured CUDA toolkit: {path}")
        return path
    available = shutil.which("nvcc")
    if available:
        return Path(available).resolve().parents[1]
    if os.access("/usr/local/cuda/bin/nvcc", os.X_OK):
        return Path("/usr/local/cuda")
    tools = root / ".runtimes/tools"
    target = tools / "cuda-12.8.1"
    tools.mkdir(parents=True, exist_ok=True)
    with (tools / ".cuda-build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.exists():
            if not os.access(target / "bin/nvcc", os.X_OK):
                raise ValueError(f"Incomplete project CUDA toolchain: {target}")
            return target
        cache = root / ".cache/downloads/cuda-12.8.1"
        with tempfile.TemporaryDirectory(dir=tools) as tmp:
            stage = Path(tmp) / "toolkit"
            stage.mkdir()
            for name, (version, checksum) in COMPONENTS.items():
                archive = f"{name}-linux-x86_64-{version}-archive.tar.xz"
                url = f"https://developer.download.nvidia.com/compute/cuda/redist/{name}/linux-x86_64/{archive}"
                downloaded = download(url, cache / archive, checksum)
                subprocess.run(["tar", "-xJf", downloaded, "--strip-components=1", "-C", stage], check=True)
            (stage / "lib64").symlink_to("lib", target_is_directory=True)
            subprocess.run([stage / "bin/nvcc", "--version"], check=True)
            stage.rename(target)
    return target


def build_environment(root, python, override=None):
    cuda = compiler(root, override or os.environ.get("CUDA_HOME"))
    purelib = subprocess.check_output([python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True)
    # PyTorch wheels supply the matching BLAS, sparse and solver headers.
    includes = sorted((Path(purelib.strip()) / "nvidia").glob("*/include"))
    env = dict(os.environ, CUDA_HOME=str(cuda),
               PATH=os.pathsep.join([str(cuda / "bin"), str(python.parent), os.environ["PATH"]]))
    # Large PyTorch translation units can exceed memory when ninja starts a job per core.
    env.setdefault("MAX_JOBS", "2")
    header_paths = [str(path) for path in includes]
    if env.get("CPATH"):
        header_paths.append(env["CPATH"])
    if header_paths:
        env["CPATH"] = os.pathsep.join(header_paths)
    return env


def install(root, uv, python, source, override=None):
    subprocess.run([uv, "pip", "install", "--python", python, "--no-deps", "--no-build-isolation", "-e", source],
                   env=build_environment(root, python, override), check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "uv", "python", "source"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    install(args.root, args.uv, args.python, args.source, os.environ.get("ROBOTWIN_CUDA_HOME"))
