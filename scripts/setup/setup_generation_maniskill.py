#!/usr/bin/env python3
"""Create a separate planner runtime without changing the evaluation environment.

The new venv owns all effective packages, including NumPy/SciPy. Existing
ManiSkill packages are copied once, never imported from a sibling environment.
Pass unpacked NumPy/SciPy wheels and retain the local uv cache for offline setup.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.setup.runtime_installation import install_from_cache, installation_environment, materialize_runtime, project_uv



def verify_generation_runtime(python, environment=None):
    """Construct the stock Panda planner inside the selected independent interpreter."""
    script = """import importlib.metadata as m,json
expected={'numpy':'1.26.4','scipy':'1.15.3','mplib':'0.1.1','opencv-python':'4.11.0.86','contourpy':'1.3.2'}
actual={name:m.version(name) for name in expected}
assert actual==expected,(actual,expected)
import numpy,scipy,mplib,sys
from pathlib import Path
assert all(Path(module.__file__).is_relative_to(Path(sys.prefix)) for module in (numpy,scipy,mplib))
import mani_skill
p=Path(mani_skill.__file__).parent/'assets/robots/panda/panda_v2.urdf'
planner=mplib.Planner(urdf=str(p),srdf=str(p.with_suffix('.srdf')),move_group='panda_hand_tcp')
assert len(planner.move_group_joint_indices)==7
print(json.dumps({'versions':actual,'planner_joints':list(planner.move_group_joint_indices)}))
"""
    subprocess.run([str(python), "-I", "-B", "-c", script], check=True, env=environment)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--numpy-source", type=Path)
    parser.add_argument("--scipy-source", type=Path)
    args = parser.parse_args()
    root = args.runtime_root.resolve()
    environment = installation_environment(root)
    base = root / ".runtimes/envs/maniskill/bin/python"
    target = root / ".runtimes/envs/generation-maniskill"
    python = target / "bin/python"
    marker = target / "generation-runtime.json"
    if bool(args.numpy_source) != bool(args.scipy_source):
        raise ValueError("Provide both unpacked NumPy and SciPy wheels for offline setup")
    uv = project_uv(root, environment)
    probe = "import sys,sysconfig,json; print(json.dumps({'version':sys.version.split()[0],'site':sysconfig.get_paths()['purelib']}))"
    info = json.loads(subprocess.check_output([str(base), "-c", probe], text=True, env=environment))
    if not info["version"].startswith("3.12."):
        raise RuntimeError("This generation runtime requires the validated Python 3.12 base")
    if target.exists() and not marker.is_file():
        raise RuntimeError(f"Refusing to overwrite an unrecognized directory: {target}")
    for package, source in (("numpy", args.numpy_source), ("scipy", args.scipy_source)):
        if source is not None and (not (source / package).is_dir() or source.resolve().is_relative_to(target.resolve())):
            raise ValueError(f"Unpacked wheel must be outside the target and contain {package}: {source}")
    materialize_runtime(root, target, base.parent.parent)
    own = json.loads(subprocess.check_output([str(python), "-c", probe], text=True, env=environment))
    site = Path(own["site"])
    sources = {"numpy": args.numpy_source, "scipy": args.scipy_source}
    if all(sources.values()):
        # The independently copied target owns these directories. Replace only
        # the selected distributions; the donor remains byte-for-byte unchanged.
        for package, source in sources.items():
            if not (source / package).is_dir():
                raise ValueError(f"Missing package in unpacked wheel: {source}")
            for path in list(site.iterdir()):
                if path.name in (package, package + ".libs") or (path.name.startswith(package + "-") and path.name.endswith(".dist-info")):
                    if path.is_symlink():
                        raise ValueError(f"Package replacement cannot follow a symbolic link: {path}")
                    shutil.rmtree(path)
            for path in source.iterdir():
                if path.name in (package, package + ".libs") or (path.name.startswith(package + "-") and path.name.endswith(".dist-info")):
                    shutil.copytree(path, site / path.name, symlinks=False)
    packages = [] if all(sources.values()) else ["numpy==1.26.4", "scipy==1.15.3"]
    # Newer wheels require NumPy 2 and break mplib's NumPy 1 ABI.
    packages += ["opencv-python==4.11.0.86", "contourpy==1.3.2"]
    command = [uv, "pip", "install", "--python", str(python), "--no-deps", "--link-mode", "copy", *packages]
    if not install_from_cache(command, environment=environment):
        subprocess.run(command, check=True, env=environment)
    marker.write_text(json.dumps({"materialized_from": str(base.parent.parent),
                                 "independent_site_packages": str(site),
                                 "numpy": "1.26.4", "scipy": "1.15.3", "mplib": "0.1.1",
                                 "opencv-python": "4.11.0.86", "contourpy": "1.3.2"}, indent=2) + "\n")
    verify_generation_runtime(python, environment)
    print(f"Generation runtime ready: {python}")


if __name__ == "__main__":
    main()
