#!/usr/bin/env python3
"""Create an isolated h5py overlay; keep the existing LIBERO environment intact."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

# Fixed official manylinux CPython 3.10 wheel, also used by the control plane.
H5PY_WHEEL_SHA256 = "77b19a40788e3e362b54af4dcf9e6fde59ca016db2c61360aa30b47c7b7cef00"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--h5py-wheel", type=Path, required=True)
    args = parser.parse_args()
    if hashlib.sha256(args.h5py_wheel.read_bytes()).hexdigest() != H5PY_WHEEL_SHA256:
        parser.error("The offline h5py wheel differs from its fixed digest")
    root = args.runtime_root.resolve()
    base, target = root / ".runtimes/libero/bin/python", root / ".runtimes/generation-libero"
    marker, python = target / "generation-runtime.json", target / "bin/python"
    probe = "import sys,sysconfig,json; print(json.dumps({'version':sys.version.split()[0],'site':sysconfig.get_paths()['purelib']}))"
    info = json.loads(subprocess.check_output([str(base), "-c", probe], text=True))
    if not info["version"].startswith("3.10."):
        raise RuntimeError("This offline overlay requires the pinned Python 3.10 LIBERO runtime")
    if target.exists() and not marker.is_file():
        raise RuntimeError("Refusing to overwrite an unrecognized generation runtime")
    if not target.exists():
        subprocess.run([str(base), "-m", "venv", "--without-pip", str(target)], check=True)
        own = json.loads(subprocess.check_output([str(python), "-c", probe], text=True))
        site = Path(own["site"])
        (site / "generation-base.pth").write_text(info["site"] + "\n")
        with zipfile.ZipFile(args.h5py_wheel) as wheel:
            wheel.extractall(site)  # trusted wheel bytes verified above, never user-provided code
        marker.write_text(json.dumps({"base_python": str(base), "base_site": info["site"],
                                      "h5py": "3.11.0", "wheel_sha256": H5PY_WHEEL_SHA256}, indent=2) + "\n")
    subprocess.run([str(python), "-c", "import h5py,numpy; assert h5py.__version__=='3.11.0'; print('h5py',h5py.__version__,'numpy',numpy.__version__)"], check=True)
    print("Source replay runtime ready:", python)


if __name__ == "__main__":
    main()
