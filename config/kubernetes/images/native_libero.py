"""Build-time checks for the CPU simulator side of a paired LIBERO evaluation."""

import argparse
from hashlib import sha256
from importlib.metadata import distribution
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
    subprocess.run([binary, "-nostdin", "-version"], check=True, stdout=subprocess.DEVNULL, timeout=15)
    subprocess.run([runtime_python(project, "libero"), "-B", "-c",
                    "from local_platform.libero_execution import probe, worker; "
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
