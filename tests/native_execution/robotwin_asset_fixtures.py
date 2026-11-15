"""Shared tiny RoboTwin asset trees; no native environment or GPU imports.

Fixture functions are reused from G2 commit 32cc429 without importing its
provider integration tests into the evaluation-only candidate.
"""
import os

import pytest
import yaml

from local_platform.generation import robotwin_generation_assets as assets


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    robot = root / assets.ROBOT
    files = {
        "urdf/robot.urdf": '<robot name="r"><link name="base"><inertial><mass value="1.0"/></inertial>'
                           '<visual><geometry><mesh filename="../meshes/robot.stl"/></geometry></visual></link></robot>',
        "meshes/robot.stl": "fixture-mesh-alpha",
        "robot.srdf": '<robot name="r"/>',
        "left.yml": "spheres: []\n",
        "right.yml": "spheres: []\n",
    }
    for name, value in files.items():
        path = robot / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    (robot / "config.yml").write_text(yaml.safe_dump({"urdf_path": "urdf/robot.urdf", "srdf_path": "robot.srdf"}))
    for arm in ("left", "right"):
        (robot / f"curobo_{arm}.yml").write_text(yaml.safe_dump({"robot_cfg": {"kinematics": {
            "urdf_path": str(robot / "urdf/robot.urdf"), "asset_root_path": None,
            "use_usd_kinematics": False, "collision_spheres": str(robot / f"{arm}.yml")}}}))
    objects = root / "assets/objects/bottle"
    objects.mkdir(parents=True)
    (objects / "model.obj").write_text("mtllib model.mtl\nv 0 0 0\n")
    (objects / "model.mtl").write_text("newmtl material\nmap_Kd texture.png\n")
    (objects / "texture.png").write_bytes(b"fixture-image-alpha")
    (objects / "model_data.json").write_text('{"mass":1.0}')
    background = root / "assets/background_texture/seen"
    background.mkdir(parents=True)
    (background / "0.png").write_bytes(b"fixture-background-alpha")
    return root


def mutate(path):
    before = path.stat()
    raw = path.read_bytes()
    changed = raw.replace(b"alpha", b"bravo").replace(b'"1.0"', b'"2.0"').replace(b'":1.0', b'":2.0')
    assert raw != changed and len(raw) == len(changed)
    path.write_bytes(changed)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns
