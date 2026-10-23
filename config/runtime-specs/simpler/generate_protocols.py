"""Capture exact environment protocols from the pinned upstream shell recipes.

The shell expands loops/variables, but the Python executable is replaced by a
shell function that only emits argv. No model, checkpoint or simulator is run.
PATH is empty, and clean pinned sources are required before any shell is read.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from generate_catalog import REVISION, REPOSITORY


def argument_parser(source):
    # Extract only the upstream DictAction class and add_argument declarations;
    # this preserves exact parsing (including literal "None" string behavior).
    tree = ast.parse((source / "simpler_env/utils/io.py").read_text())
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "DictAction")
    namespace = {"argparse": argparse}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "upstream-DictAction", "exec"), namespace)
    parser = argparse.ArgumentParser()
    tree = ast.parse((source / "simpler_env/evaluation/argparse.py").read_text())
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            continue
        kwargs = {}
        for kw in node.keywords:
            kwargs[kw.arg] = ({"str": str, "int": int, "float": float, "DictAction": namespace["DictAction"]}[kw.value.id]
                              if isinstance(kw.value, ast.Name) else ast.literal_eval(kw.value))
        parser.add_argument(*(ast.literal_eval(a) for a in node.args), **kwargs)
    return parser


def generate(source):
    source = Path(source).resolve()
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"], text=True)
    if revision != REVISION or dirty:
        raise ValueError("Protocol generation requires clean pinned official source")
    parser = argument_parser(source)
    scripts = sorted((source / "scripts").glob("*.sh")) + sorted((source / "scripts/misc").glob("*variant_agg_alt_urdf.sh"))
    presets, files = {}, {}
    for script in scripts:
        relative = str(script.relative_to(source))
        files[relative] = hashlib.sha256(script.read_bytes()).hexdigest()
        output = subprocess.check_output(["/bin/bash", "--noprofile", "--norc", "-c",
            "python() { builtin printf '%s\\0' \"$@\"; builtin printf '\\0'; }; echo() { :; }; source \"$1\"",
            "capture-protocol", str(script)], cwd=source, env={"PATH": "/nonexistent", "LC_ALL": "C"}, timeout=30)
        for invocation in output.split(b"\0\0"):
            if not invocation:
                continue
            argv = invocation.decode().split("\0")
            if argv[0] != "simpler_env/main_inference.py":
                raise ValueError(f"Unexpected executable captured from {relative}: {argv[0]}")
            a = parser.parse_args(argv[1:])
            kwargs = dict(a.additional_env_build_kwargs or {})
            kwargs.update(robot=a.robot, scene_name=a.scene_name, control_freq=a.control_freq,
                          sim_freq=a.sim_freq, camera_cfgs={"add_segmentation": True})
            if a.enable_raytracing:
                kwargs.setdefault("shader_dir", "rt")
            if a.rgb_overlay_path:
                kwargs["rgb_overlay_path"] = a.rgb_overlay_path
                kwargs.setdefault("rgb_overlay_cameras", ["overhead_camera" if "google_robot" in a.robot else "3rd_view_camera"])
            grid = {key: getattr(a, key) for key in ("robot_init_x_range", "robot_init_y_range",
                    "robot_init_rot_quat_center", "robot_init_rot_rpy_range", "obj_variation_mode",
                    "obj_episode_range", "obj_init_x_range", "obj_init_y_range")}
            suite = "variant_aggregation" if "variant_agg" in relative else "bridge" if "bridge" in relative else "visual_matching"
            payload = {"native_id": a.env_name, "suite": suite, "env_kwargs": kwargs,
                       "reset_grid": grid, "max_episode_steps": a.max_episode_steps,
                       "observation_camera": a.obs_camera_name}
            key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
            identity = f"{suite}-{key}"
            if identity not in presets:
                presets[identity] = {"id": identity, "task_id": a.env_name,
                    "name": f"{a.env_name} / {a.scene_name} / {key[:6]}", **payload, "source_scripts": []}
            if relative not in presets[identity]["source_scripts"]:
                presets[identity]["source_scripts"].append(relative)
    return {"benchmark_id": "simpler", "source": {"repository": REPOSITORY, "revision": REVISION,
            "script_sha256": files}, "counting_note": "Deduplicated environment parameter presets; policy/checkpoint/RNG variants are excluded. Each preset retains its full reset grid.",
            "presets": sorted(presets.values(), key=lambda p: (p["suite"], p["native_id"], p["id"]))}


if __name__ == "__main__":
    destination = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("protocol-presets.json")
    destination.write_text(json.dumps(generate(sys.argv[1]), indent=2) + "\n")
