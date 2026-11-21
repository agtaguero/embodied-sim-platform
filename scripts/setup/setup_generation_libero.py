#!/usr/bin/env python3
"""Create a complete independent LIBERO generation environment, from the pinned h5py release."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.setup.bootstrap_tools import wheel
from scripts.setup.runtime_installation import installation_environment, materialize_runtime, project_uv

# Fixed official manylinux CPython 3.10 wheel, also used by the control plane.
H5PY_WHEEL_SHA256 = "77b19a40788e3e362b54af4dcf9e6fde59ca016db2c61360aa30b47c7b7cef00"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--h5py-wheel", type=Path)
    args = parser.parse_args()
    if args.h5py_wheel is None:
        args.h5py_wheel = wheel("h5py", "3.11.0", H5PY_WHEEL_SHA256, args.runtime_root / ".cache/wheels/bootstrap")
    if hashlib.sha256(args.h5py_wheel.read_bytes()).hexdigest() != H5PY_WHEEL_SHA256:
        parser.error("The offline h5py wheel differs from its fixed digest")
    root = args.runtime_root.resolve()
    environment = installation_environment(root)
    uv = project_uv(root, environment)
    base, target = root / ".runtimes/envs/libero/bin/python", root / ".runtimes/envs/generation-libero"
    marker, python = target / "generation-runtime.json", target / "bin/python"
    probe = "import sys,sysconfig,json; print(json.dumps({'version':sys.version.split()[0],'site':sysconfig.get_paths()['purelib']}))"
    info = json.loads(subprocess.check_output([str(base), "-c", probe], text=True, env=environment))
    if not info["version"].startswith("3.10."):
        raise RuntimeError("This independent runtime requires the pinned Python 3.10 LIBERO packages")
    if target.exists() and not marker.is_file():
        raise RuntimeError("Refusing to overwrite an unrecognized generation runtime")
    materialize_runtime(root, target, base.parent.parent)
    own = json.loads(subprocess.check_output([str(python), "-c", probe], text=True, env=environment))
    subprocess.run([uv, "pip", "install", "--python", str(python), "--offline", "--no-deps",
                    "--link-mode", "copy", "--reinstall-package", "h5py", str(args.h5py_wheel.resolve())],
                   check=True, env=environment)
    marker.write_text(json.dumps({"materialized_from": str(base.parent.parent),
                                 "independent_site_packages": own["site"],
                                 "h5py": "3.11.0", "wheel_sha256": H5PY_WHEEL_SHA256}, indent=2) + "\n")
    subprocess.run([str(python), "-c", "import h5py,numpy; assert h5py.__version__=='3.11.0'; print('h5py',h5py.__version__,'numpy',numpy.__version__)"], check=True, env=environment)
    print("Source replay runtime ready:", python)


if __name__ == "__main__":
    main()
