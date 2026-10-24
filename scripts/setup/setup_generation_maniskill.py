#!/usr/bin/env python3
"""Create a separate planner runtime without changing the evaluation environment.

The new venv owns NumPy/SciPy and reads the other pinned ManiSkill packages from
the existing runtime. Pass unpacked wheel directories for a fully offline setup.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--numpy-source", type=Path)
    parser.add_argument("--scipy-source", type=Path)
    args = parser.parse_args()
    root = args.runtime_root.resolve()
    base = root / ".runtimes/maniskill/bin/python"
    target = root / ".runtimes/generation-maniskill"
    python = target / "bin/python"
    marker = target / "generation-runtime.json"
    probe = "import sys,sysconfig,json; print(json.dumps({'version':sys.version.split()[0],'site':sysconfig.get_paths()['purelib']}))"
    info = json.loads(subprocess.check_output([str(base), "-c", probe], text=True))
    if not info["version"].startswith("3.12."):
        raise RuntimeError("This generation runtime requires the validated Python 3.12 base")
    if target.exists() and not marker.is_file():
        raise RuntimeError(f"Refusing to overwrite an unrecognized directory: {target}")
    if not target.exists():
        subprocess.run([str(base), "-m", "venv", "--without-pip", str(target)], check=True)
        own = json.loads(subprocess.check_output([str(python), "-c", probe], text=True))
        site = Path(own["site"])
        # .pth is a data-only path entry. Local generation dependencies take precedence.
        (site / "generation-base.pth").write_text(info["site"] + "\n")
        sources = {"numpy": args.numpy_source, "scipy": args.scipy_source}
        if any(sources.values()) and not all(sources.values()):
            raise ValueError("Provide both unpacked NumPy and SciPy wheels for offline setup")
        if all(sources.values()):
            for package, source in sources.items():
                if not (source / package).is_dir():
                    raise ValueError(f"Missing package in unpacked wheel: {source}")
                for path in source.iterdir():
                    if path.name == package or path.name == package + ".libs" or (path.name.startswith(package + "-") and path.name.endswith(".dist-info")):
                        shutil.copytree(path, site / path.name, symlinks=True)
        else:
            uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
            subprocess.run([uv, "pip", "install", "--python", str(python), "--no-deps",
                            "numpy==1.26.4", "scipy==1.15.3"], check=True)
        marker.write_text(json.dumps({"base_python": str(base), "base_site": info["site"],
                                     "numpy": "1.26.4", "scipy": "1.15.3", "mplib": "0.1.1"}, indent=2) + "\n")
    script = """import importlib.metadata as m,json
expected={'numpy':'1.26.4','scipy':'1.15.3','mplib':'0.1.1'}
actual={name:m.version(name) for name in expected}
assert actual==expected,(actual,expected)
import numpy,scipy,mplib
from pathlib import Path
import mani_skill
p=Path(mani_skill.__file__).parent/'assets/robots/panda/panda_v2.urdf'
planner=mplib.Planner(urdf=str(p),srdf=str(p.with_suffix('.srdf')),move_group='panda_hand_tcp')
assert len(planner.move_group_joint_indices)==7
print(json.dumps({'versions':actual,'planner_joints':list(planner.move_group_joint_indices)}))
"""
    subprocess.run([str(python), "-c", script], check=True)
    print(f"Generation runtime ready: {python}")


if __name__ == "__main__":
    main()
