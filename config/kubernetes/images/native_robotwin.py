"""Compile cuRobo in the isolated builder or check the installed RoboTwin worker inside its final image."""

import argparse
from hashlib import sha256
import importlib
from importlib import metadata
from importlib.machinery import PathFinder
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import sysconfig


PROJECT = Path("/app")
FAMILY = PROJECT / "config/runtime-specs/robotwin"
RUNTIME = PROJECT / ".runtimes/envs/robotwin"
SOURCES = PROJECT / ".runtimes/sources"
CHECKOUT = SOURCES / "robotwin-source"
CUROBO = SOURCES / "robotwin-curobo-source"
SITE = SOURCES / "robotwin-site"
TOOLS = Path("/opt/robotwin-tools")
BUILD = Path("/opt/native-build")
EXPORTS = {
    "geom_cu": "pose_distance", "kinematics_fused_cu": "forward", "lbfgs_step_cu": "forward",
    "line_search_cu": "line_search", "tensor_step_cu": "step_position",
}


def check_contract(spec, registration, contract, inventory):
    runtime, = inventory["runtimes"]
    pin = spec["toppra"]
    source = contract["curobo"]
    if (spec["role"] != "bench-robotwin" or runtime["name"] != "robotwin"
            or runtime["lock_sha256"] != spec["runtime"]["lock_sha256"]
            or runtime["staged_wheels"].get(pin["filename"]) != pin["sha256"]
            or not registration["curobo"].items() <= source.items()
            or source["tag"] != "v" + source["expected_version"]
            or source["ref_sha256"] != spec["curobo_tag_sha256"]
            or source["missing_declared_packages"] or len(source["headers"]) != 3
            or set(source["modules"]) != {"curobo.curobolib." + k for k in EXPORTS}
            or sum(map(len, source["modules"].values())) != 13):
        raise ValueError("Wrong RoboTwin worker, source or extension contract")


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, "--no-optional-locks", *args], text=True, timeout=30).strip()


def check_checkouts(registration, submodule):
    for directory, record in ((CUROBO, registration["curobo"]), (CHECKOUT, registration),
                              (CHECKOUT / "XPolicyLab", submodule)):
        if (git(directory, "rev-parse", "HEAD") != record["revision"]
                or git(directory, "status", "--porcelain", "--untracked-files=no")):
            raise ValueError("Changed evaluation checkout: " + directory.name)
    if git(CUROBO, "describe", "--tags", "--exact-match", "HEAD") != registration["curobo"]["tag"]:
        raise ValueError("cuRobo needs its original release tag")


def extension_files(directory, suffix):
    expected = {name: directory / (name + suffix) for name in EXPORTS}
    if (set(directory.glob("*.so")) != set(expected.values())
            or any(not p.is_file() or p.resolve() != p or not 0 < p.stat().st_size <= 128 * 1024**2
                   for p in expected.values())):
        raise ValueError("Expected exactly five native cuRobo extensions")
    return expected


def compile_curobo(contract):
    """Install the editable metadata separately, leaving this intermediate interpreter unchanged."""
    purelib = Path(sysconfig.get_path("purelib"))
    includes = sorted((purelib / "nvidia").glob("*/include"))
    if not includes or SITE.exists() or not TOOLS.is_dir():
        raise ValueError("Expected clean CUDA build inputs and NVIDIA wheel headers")
    env = dict(PATH=f"{TOOLS}/bin:{TOOLS}/gcc/usr/bin:{TOOLS}/cuda/bin:{RUNTIME}/bin:/usr/bin:/bin",
               HOME="/tmp", TMPDIR="/tmp", LC_ALL="C.UTF-8", CUDA_HOME=str(TOOLS / "cuda"),
               CC="gcc", CXX="g++", CPATH=os.pathsep.join(map(str, includes)), MAX_JOBS="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1",
               CUDA_VISIBLE_DEVICES="", TORCH_CUDA_ARCH_LIST=contract["target"]["TORCH_CUDA_ARCH_LIST"],
               TORCH_EXTENSIONS_DIR="/tmp/torch-extensions", SETUPTOOLS_SCM_IGNORE_VCS_ROOTS=str(CUROBO),
               PYTHONDONTWRITEBYTECODE="1", PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1")
    for tool in ("gcc", "g++"):
        version = subprocess.check_output([tool, "-dumpfullversion"], env=env, text=True, timeout=15).strip()
        if version != contract["tools"]["compiler_version"]:
            raise ValueError("Wrong cuRobo host compiler")
    nvcc = subprocess.check_output(["nvcc", "--version"], env=env, text=True, timeout=15)
    if "V12.8.93" not in nvcc:
        raise ValueError("Wrong CUDA compiler")
    subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "--disable-pip-version-check", "install",
                    "--no-index", "--no-deps", "--no-build-isolation", "--no-cache-dir", "--no-compile",
                    "--use-pep517", "--target", SITE, "--editable", CUROBO], env=env, timeout=1800, check=True)
    version = contract["curobo"]["expected_version"]
    pth = SITE / f"__editable__.nvidia_curobo-{version}.pth"
    if ({p.name for p in SITE.iterdir()} != {pth.name, f"nvidia_curobo-{version}.dist-info"}
            or pth.read_text().strip() != str(CUROBO / "src")):
        raise ValueError("Unexpected editable installation payload")
    extension_files(CUROBO / "src/curobo/curobolib", sysconfig.get_config_var("EXT_SUFFIX"))
    print("Built five cuRobo extensions for", env["TORCH_CUDA_ARCH_LIST"])


def verify_distributions(spec, contract, inventory):
    from packaging.utils import canonicalize_name, parse_wheel_filename
    from scripts.dev.wheel_inputs import locked_wheel_requirements

    lock = (FAMILY / "image-inputs/evaluation-linux-amd64-cp311.wheels.lock.txt").read_bytes()
    lines = locked_wheel_requirements(lock)
    expected, hashes = {}, {}
    release, = json.loads((FAMILY / "image-inputs/evaluation-sources.lock.json").read_bytes())["sdists"]
    lines.append(f"toppra=={release['version']} --hash=sha256:{spec['toppra']['sha256']}")
    for line in lines:
        key, digest = line.split()
        name, version = key.split("==")
        if name in expected or not digest.startswith("--hash=sha256:"):
            raise ValueError("Duplicate or unpinned RoboTwin distribution")
        expected[name] = version
        hashes[name] = digest.removeprefix("--hash=sha256:")
    wheels = inventory["runtimes"][0]["staged_wheels"]
    combined = "".join(f"{name}=={expected[name]} --hash=sha256:{hashes[name]}\n" for name in sorted(expected))
    if (release["name"] != "toppra" or len(expected) != len(wheels)
            or sha256(combined.encode()).hexdigest() != spec["runtime"]["lock_sha256"]
            or hashes != {parse_wheel_filename(filename)[0]: digest for filename, digest in wheels.items()}):
        raise ValueError("Installed environment differs from the reviewed wheel set")
    expected["nvidia-curobo"] = contract["curobo"]["expected_version"]
    observed = {}
    for item in metadata.distributions(path=[sysconfig.get_path("purelib")]):
        key = canonicalize_name(item.metadata["Name"])
        if key in observed:
            raise ValueError("Duplicate installed distribution: " + key)
        observed[key] = item.version
    observed.pop("pip", None)
    if observed != expected:
        raise ValueError("Unexpected RoboTwin package set: " + str(sorted(set(observed.items()) ^ set(expected.items()))))
    link = json.loads(metadata.distribution("nvidia-curobo").read_text("direct_url.json") or "{}")
    if link.get("url") != CUROBO.as_uri() or link.get("dir_info", {}).get("editable") is not True:
        raise ValueError("cuRobo was not installed from the reviewed checkout")


def verify_codec():
    # Use the runner's import path without importing envs, which reads external object catalogs.
    sys.path.insert(0, str(CHECKOUT))
    try:
        codec = importlib.import_module("data.decode_image_bit")
        if (Path(codec.__file__).resolve() != CHECKOUT / "data/decode_image_bit.py"
                or not all(callable(getattr(codec, name, None)) for name in ("images_encoding", "decode_image_bit"))):
            raise ValueError("Wrong RoboTwin image codec or missing entry points")
    finally:
        sys.path.pop(0)


def verify_collector():
    # The build process already imported the platform's scripts package. Resolve the
    # worker's own package without importing envs or reading the external asset tree.
    package = PathFinder.find_spec("scripts", [str(CHECKOUT)])
    if not package or package.origin != str(CHECKOUT / "scripts/__init__.py"):
        raise ValueError("Missing RoboTwin scripts package")
    collector = PathFinder.find_spec("scripts.collect_data", package.submodule_search_locations)
    if not collector or collector.origin != str(CHECKOUT / "scripts/collect_data.py"):
        raise ValueError("Missing RoboTwin expert collector")


def verify_worker(spec, contract, inventory):
    if TOOLS.exists() or SITE.exists():
        raise ValueError("Builder tools must not reach the final image")
    sys.path.insert(0, str(PROJECT))
    verify_distributions(spec, contract, inventory)
    subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "check"], check=True, timeout=60)
    generate = runpy.run_path(str(FAMILY / "generate_catalog.py"))["generate"]
    if generate(CHECKOUT) != json.loads((FAMILY / "tasks.json").read_bytes()):
        raise ValueError("Official task registry or native horizons differ")
    import torch
    import curobo
    import sapien
    import imageio_ffmpeg
    from local_platform.rpc import policy_pb2_grpc

    target = contract["target"]
    if (torch.__version__ != target["torch"] or torch.version.cuda != target["torch_cuda"]
            or curobo.__version__ != contract["curobo"]["expected_version"]
            or Path(curobo.__file__).resolve() != CUROBO / "src/curobo/__init__.py" or not policy_pb2_grpc.__file__):
        raise ValueError("Incorrect Torch, CUDA, cuRobo or RPC provider")
    for name, path in extension_files(CUROBO / "src/curobo/curobolib", sysconfig.get_config_var("EXT_SUFFIX")).items():
        module = importlib.import_module("curobo.curobolib." + name)
        if Path(module.__file__).resolve() != path or not callable(getattr(module, EXPORTS[name], None)):
            raise ValueError("Wrong installed cuRobo extension: " + name)
    for name in ("toppra._CythonUtils", "toppra.solverwrapper.cy_seidel_solverwrapper", "mplib", "open3d", "cv2"):
        importlib.import_module(name)
    verify_codec()
    verify_collector()
    for relative in ("vulkan/icd.d/nvidia_icd.json", "glvnd/egl_vendor.d/10_nvidia.json"):
        supplied = Path(sapien.__file__).parent / "vulkan_library" / Path(relative).name
        if json.loads((Path("/usr/share") / relative).read_bytes()) != json.loads(supplied.read_bytes()):
            raise ValueError("Image graphics manifest differs from the SAPIEN wheel")
    media = PROJECT / ".runtimes/tools/bin/ffmpeg"
    if not media.samefile(imageio_ffmpeg.get_ffmpeg_exe()) or torch.cuda.is_initialized():
        raise ValueError("Unexpected recording tool or device initialization")
    subprocess.run([media, "-nostdin", "-version"], check=True, timeout=15, stdout=subprocess.DEVNULL)
    print("Verified 50 task definitions, cuRobo extensions, simulation imports and media without scene assets or GPU tasks")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if (Path(sys.prefix) != RUNTIME or sys.version_info[:3] != (3, 11, 16) or not sys.flags.isolated
            or (os.getuid(), os.getgid()) != (1000, 1000) or os.access(PROJECT, os.W_OK)
            or set(os.listdir("/sys/class/net")) != {"lo"} or Path("/dev/dri").exists()
            or any(Path("/dev").glob("nvidia*"))):
        raise ValueError("Expected the isolated offline CPU image build and unprivileged RoboTwin worker")
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    spec = json.loads((FAMILY / "image-inputs/evaluation.json").read_bytes())
    registration = json.loads((FAMILY / "source.json").read_bytes())
    submodule = json.loads((FAMILY / "image-inputs/source.json").read_bytes())["submodules"]["XPolicyLab"]
    contract = json.loads((BUILD / "robotwin-build.json").read_bytes())
    inventory = json.loads((BUILD / "inventory.json").read_bytes())
    check_contract(spec, registration, contract, inventory)
    check_checkouts(registration, submodule)
    if args.build:
        compile_curobo(contract)
    else:
        verify_worker(spec, contract, inventory)


if __name__ == "__main__":
    main()
