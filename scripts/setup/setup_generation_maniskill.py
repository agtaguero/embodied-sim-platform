#!/usr/bin/env python3
"""Create a separate planner runtime without changing the evaluation environment.

The new venv owns NumPy/SciPy and reads the other pinned ManiSkill packages from
the existing runtime. Pass unpacked wheel directories for a fully offline setup.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess


def installation_environment(root):
    helper = Path(__file__).resolve().parents[1] / "lib/runtime_paths.sh"
    bootstrap_environment = dict(os.environ)
    # Noninteractive Bash still reads BASH_ENV; do not execute a caller's shell
    # startup file or preload an unrelated library before the helper can run.
    for name in ("BASH_ENV", "ENV", "LD_PRELOAD"):
        bootstrap_environment.pop(name, None)
    try:
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-euc",
             'source "$1"; sim_platform_runtime_paths "$2"; /usr/bin/env -0',
             "generation-installation-environment", str(helper), str(root)],
            env=bootstrap_environment, capture_output=True, check=True, timeout=30,
        )
    except subprocess.CalledProcessError as exc:
        detail = os.fsdecode(exc.stderr or b"").strip()
        raise RuntimeError(f"Unable to prepare installation environment with {helper} "
                           f"(exit {exc.returncode}): {detail}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Unable to prepare installation environment with {helper}: {exc}") from exc
    return dict(os.fsdecode(entry).split("=", 1)
                for entry in result.stdout.split(b"\0") if entry)


def project_uv(root, environment):
    uv = environment.get("UV_BIN") or environment.get("UV") or str(root / ".runtimes/tools/bin/uv")
    if not Path(uv).is_file() or not os.access(uv, os.X_OK):
        raise RuntimeError(f"Project uv is missing: {uv}. Copy an existing executable into "
                           ".runtimes/tools/bin/uv or explicitly set UV_BIN; prepare Python under "
                           ".runtimes/python before setup. No tools are downloaded automatically.")
    return uv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--numpy-source", type=Path)
    parser.add_argument("--scipy-source", type=Path)
    args = parser.parse_args()
    root = args.runtime_root.resolve()
    environment = installation_environment(root)
    base = root / ".runtimes/maniskill/bin/python"
    target = root / ".runtimes/generation-maniskill"
    python = target / "bin/python"
    marker = target / "generation-runtime.json"
    uv = None
    if not target.exists() and not (args.numpy_source and args.scipy_source):
        uv = project_uv(root, environment)
    probe = "import sys,sysconfig,json; print(json.dumps({'version':sys.version.split()[0],'site':sysconfig.get_paths()['purelib']}))"
    info = json.loads(subprocess.check_output([str(base), "-c", probe], text=True, env=environment))
    if not info["version"].startswith("3.12."):
        raise RuntimeError("This generation runtime requires the validated Python 3.12 base")
    if target.exists() and not marker.is_file():
        raise RuntimeError(f"Refusing to overwrite an unrecognized directory: {target}")
    if not target.exists():
        subprocess.run([str(base), "-m", "venv", "--without-pip", str(target)], check=True, env=environment)
        own = json.loads(subprocess.check_output([str(python), "-c", probe], text=True, env=environment))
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
            subprocess.run([uv, "pip", "install", "--python", str(python), "--no-deps",
                            "numpy==1.26.4", "scipy==1.15.3"], check=True, env=environment)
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
    subprocess.run([str(python), "-c", script], check=True, env=environment)
    print(f"Generation runtime ready: {python}")


if __name__ == "__main__":
    main()
