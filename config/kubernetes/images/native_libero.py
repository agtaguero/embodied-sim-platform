"""Build-time checks for the CPU simulator side of a paired LIBERO evaluation."""

import argparse
from base64 import urlsafe_b64encode
from hashlib import sha256
from importlib.metadata import Distribution, distribution
import json
import os
from pathlib import Path
import subprocess
import sys


def media(project, pin, *, link):
    """Expose the pinned platform executable without another Python environment."""
    package = distribution("imageio-ffmpeg")
    member = Path(pin["member"])
    if (package.version != "0.6.0" or member.is_absolute() or ".." in member.parts
            or member not in (package.files or [])):
        raise ValueError("Expected the platform FFmpeg distribution")
    source = Path(package.locate_file(member))
    output = project / ".runtimes/tools/bin/ffmpeg"
    if (not source.is_relative_to(project / ".venv") or source.resolve(strict=True) != source
            or not source.is_file() or not os.access(source, os.X_OK) or output.parent.resolve() != output.parent
            or source.stat().st_size != pin["size"]):
        raise ValueError("Invalid platform FFmpeg or tool directory")
    digest = sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            digest.update(block)
    if digest.hexdigest() != pin["executable_sha256"]:
        raise ValueError("Platform FFmpeg differs from the executable lock")
    if link:
        output.parent.mkdir(parents=True, exist_ok=True)
        os.link(source, output)
    if output.is_symlink() or not output.is_file() or not source.samefile(output):
        raise ValueError("Expected one regular FFmpeg executable")
    return output


def check_products(project, materials):
    """Verify the installer selected the reviewed set and the installed probes can resolve their libraries."""
    lock = json.loads((project / "config/runtime-specs/libero/image-inputs/evaluation-products.lock.json").read_bytes())
    runtime, = json.loads((materials / "inventory.json").read_bytes())["runtimes"]
    if (lock["schema"] != "sim-platform-libero-products.v1" or lock["role"] != "bench-libero"
            or runtime["name"] != "libero" or runtime["lock_sha256"] != lock["wheel_lock_sha256"]
            or set(lock["wheels"]) != {"antlr4-python3-runtime", "egl-probe", "robomimic"}):
        raise ValueError("Wrong LIBERO wheel set")
    for name, record in lock["wheels"].items():
        filename = lock["plan"]["config"]["sources"][name]["wheel"]
        if runtime["staged_wheels"].get(filename) != record["sha256"]:
            raise ValueError("Wrong staged LIBERO product: " + name)

    site = project / ".runtimes/envs/libero/lib/python3.10/site-packages"
    dist, = Distribution.discover(name="egl-probe", path=[str(site)])
    folder = site / "egl_probe/build"
    programs = {"query_devices", "test_device"}
    if folder.resolve() != folder or {p.name for p in folder.iterdir()} != programs:
        raise ValueError("Unexpected installed EGL build files")
    files = dist.files or ()
    for name in sorted(programs):
        path = folder / name
        member, = [f for f in files if str(f) == str(path.relative_to(site))]
        if (not path.is_file() or path.is_symlink() or not os.access(path, os.X_OK)
                or path.stat().st_size != member.size or not 0 < member.size <= 16 * 1024**2
                or not member.hash or member.hash.mode != "sha256"
                or urlsafe_b64encode(sha256(path.read_bytes()).digest()).rstrip(b"=").decode() != member.hash.value):
            raise ValueError("Changed installed EGL executable: " + name)
        # Ask the same Debian loader inspected by libero_abi. Do not enumerate devices during the image build.
        dependencies = subprocess.check_output(["/lib64/ld-linux-x86-64.so.2", "--list", path], timeout=15)
        if b"not found" in dependencies or b"libc.so.6" not in dependencies:
            raise ValueError("Unresolved EGL executable dependency: " + name)


def verify(project, binary):
    from local_platform.libero_execution import paired
    from local_platform.libero_execution.reference import REFERENCE_SOURCE_FILES
    from local_platform.native.runtime_identity import inspect_environment, pinned_packages
    from local_platform.runtime_paths import runtime_python
    from local_platform.vla.artifacts import verify_source

    if os.getuid() != 1000 or os.getgid() != 1000 or paired.Simulator.runtime != "libero":
        raise ValueError("Expected an unprivileged LIBERO simulator")
    family = project / "config/runtime-specs/libero"
    source = project / ".runtimes/sources/libero-source"
    verify_source(source, json.loads((family / "source.json").read_bytes())["revision"])
    for path, expected in REFERENCE_SOURCE_FILES.items():
        if sha256((source / path).read_bytes()).hexdigest() != expected:
            raise ValueError("Changed LIBERO evaluation source: " + path)
    locks = [family / name for name in ("requirements.txt", "reference-requirements.txt")]
    inspect_environment(project, "libero", allowed_sources=(source,), pins=pinned_packages(locks),
                        python_version="3.10.12")
    check_products(project, Path("/opt/native-build"))
    subprocess.run([binary, "-nostdin", "-version"], check=True, stdout=subprocess.DEVNULL, timeout=15)
    subprocess.run([runtime_python(project, "libero"), "-B", "-c",
                    "import antlr4, egl_probe, robomimic; from local_platform.libero_execution import probe, worker; "
                    "from local_platform.rpc import policy_pb2_grpc"], check=True, timeout=60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--link-media", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    project = Path("/app")
    if Path(sys.prefix) != project / ".venv":
        raise ValueError("Use the native image's platform Python")
    spec = json.loads((project / "config/runtime-specs/libero/image-inputs/evaluation.json").read_bytes())
    binary = media(project, spec["media_tool"], link=args.link_media)
    if args.verify:
        verify(project, binary)


if __name__ == "__main__":
    main()
