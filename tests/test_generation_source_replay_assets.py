import json
import struct

import pytest

from local_platform.generation.source_replay_assets import validate_asset_references
from local_platform.generation.source_replay_maniskill_layouts import robot_asset_identity, verify_robot_assets


def write_gltf(path, uri):
    model = {"asset": {"version": "2.0"}, "images": [{"uri": uri}]}
    if path.suffix == ".gltf":
        path.write_text(json.dumps(model))
    else:
        content = json.dumps(model).encode()
        content += b" " * (-len(content) % 4)
        path.write_bytes(struct.pack("<4sII", b"glTF", 2, 20 + len(content)) +
                         struct.pack("<II", len(content), 0x4E4F534A) + content)


@pytest.mark.parametrize("suffix", [".dae", ".obj", ".gltf", ".glb"])
def test_mesh_cannot_reference_external_texture_even_when_urdf_is_internal(tmp_path, suffix):
    root = tmp_path / "package/robots/panda"
    root.mkdir(parents=True)
    texture = tmp_path / "outside image.png"
    texture.write_bytes(b"outside texture")
    mesh = root / ("mesh" + suffix)
    if suffix == ".dae":
        mesh.write_text(f'<COLLADA xmlns="urn:collada"><library_images><image><init_from>{texture}</init_from></image></library_images></COLLADA>')
    elif suffix == ".obj":
        mesh.write_text('mtllib material.mtl\n')
        (root / "material.mtl").write_text(f'newmtl demo\nmap_Kd -s 1 1 1 {texture}\n')
        # An existing last-token filename must not hide a different external path.
        (root / "image.png").write_bytes(b"decoy")
    else:
        write_gltf(mesh, str(texture))
    (root / "panda_stick.urdf").write_text(f'<robot><mesh filename="{mesh.name}"/></robot>')
    source = {"task_id": "PushT-v1", "robot_id": "panda_stick", "control_mode": "pd_joint_delta_pos",
              "action_layout": "panda-stick-joint-delta.v1"}
    with pytest.raises(ValueError, match="reference escapes"):
        robot_asset_identity(source, tmp_path / "assets", tmp_path / "package")


def test_indirect_internal_texture_is_part_of_the_frozen_robot_identity(tmp_path):
    root = tmp_path / "package/robots/panda"
    root.mkdir(parents=True)
    (root / "panda_stick.urdf").write_text('<robot><mesh filename="mesh.obj"/></robot>')
    (root / "mesh.obj").write_text('mtllib material.mtl\n')
    (root / "material.mtl").write_text('map_Kd -o 0 0 0 "inside image.png"\n')
    texture = root / "inside image.png"
    texture.write_bytes(b"original")
    source = {"task_id": "PushT-v1", "robot_id": "panda_stick", "control_mode": "pd_joint_delta_pos",
              "action_layout": "panda-stick-joint-delta.v1"}
    fixed = robot_asset_identity(source, tmp_path / "assets", tmp_path / "package")
    assert verify_robot_assets(source, fixed) == fixed
    texture.write_bytes(b"modified")
    with pytest.raises(ValueError, match="assets differ"):
        verify_robot_assets(source, fixed)


@pytest.mark.parametrize("uri", ["https://example.test/texture.png", "file:///tmp/texture.png", "../outside.png", "%2e%2e/outside.png"])
def test_gltf_external_uri_and_path_encodings_fail_closed(tmp_path, uri):
    root = tmp_path / "assets"
    root.mkdir()
    path = root / "mesh.glb"
    write_gltf(path, uri)
    with pytest.raises(ValueError, match="reference escapes"):
        validate_asset_references([path], root)


def test_embedded_glb_image_bytes_need_no_external_files(tmp_path):
    path = tmp_path / "mesh.glb"
    write_gltf(path, "data:image/png;base64,aW5saW5l")
    validate_asset_references([path], tmp_path)
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ValueError, match="incomplete"):
        validate_asset_references([path], tmp_path)
