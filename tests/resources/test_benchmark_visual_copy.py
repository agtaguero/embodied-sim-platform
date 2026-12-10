import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from local_platform.benchmark_resources.files import MAX_BUNDLE
from scripts.setup.benchmark_preview_mesh import collada_input
from scripts.setup.benchmark_preview_revision import append_previews
from scripts.setup.benchmark_visual_copy import mujoco_copy, urdf_copy


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def test_mujoco_filters_collision_and_applies_mesh_reference_pose():
    model = b"""<mujoco><asset><mesh name="v" file="visual.obj" scale="2 2 2" refquat="0 1 0 0"/>
        <mesh name="hull" file="hull.obj"/><texture name="t" file="missing.png"/>
        <material name="m" texture="t"/></asset><worldbody><body>
        <geom type="mesh" mesh="v" material="m" pos="1 2 3" group="1" contype="0"/>
        <geom type="mesh" group="0" mesh="hull"/></body></worldbody></mujoco>"""
    requested = []

    def stage(ref, directory, kind):
        requested.append(ref)
        return "shape.glb" if kind == "mesh" else None

    raw, count = mujoco_copy(model, stage)
    doc = ET.fromstring(raw)
    assert count == 1 and set(requested) == {"visual.obj", "missing.png"}
    assert doc.find("./worldbody/body/body").get("pos") == "1 2 3"
    assert [float(v) for v in doc.find(".//worldbody//geom").get("quat").split()] == [0, -1, 0, 0]
    assert doc.find("./asset/mesh").attrib == {"name": "v", "file": "shape.glb", "scale": "2 2 2"}
    assert doc.find("./asset/material").get("texture") is None


def test_template_with_only_invisible_region_remains_unavailable():
    xml = b"""<mujoco><default><default class="region"><geom rgba="0 1 0 0"/></default></default>
    <worldbody><body><geom type="box" class="region"/></body></worldbody></mujoco>"""
    with pytest.raises(ValueError, match="上游模板"):
        mujoco_copy(xml, None)


def test_urdf_keeps_visual_and_fixed_joints_without_loading_plugins():
    model = b"""<robot><link name="base"><visual><geometry><mesh filename="piece.stl"/></geometry>
    </visual><collision><geometry><mesh filename="hull.stl"/></geometry></collision></link>
    <link name="finger"><visual><geometry><capsule radius=".1" length=".2"/></geometry></visual></link>
    <joint name="j" type="fixed"><parent link="base"/><child link="finger"/></joint>
    <gazebo><plugin filename="controller.so"/></gazebo></robot>"""
    refs = []

    def stage(ref, directory, kind):
        refs.append(ref)
        return "piece.glb"

    raw, count = urdf_copy(model, stage)
    assert refs == ["piece.stl"] and count == 2
    assert ET.fromstring(raw).find("./joint/child").get("link") == "finger"
    assert b"controller.so" not in raw and b"capsule" in raw


@pytest.mark.parametrize("binding", [True, False])
def test_collada_uses_only_declared_uv_coordinates(tmp_path, binding):
    path = tmp_path / "source.dae"
    uv = '<bind_vertex_input semantic="UVMap" input_semantic="TEXCOORD" input_set="0"/>' if binding else ""
    path.write_text(f'<COLLADA xmlns="urn:test"><diffuse><texture texture="a"/></diffuse>{uv}</COLLADA>')
    scratch = tmp_path / "converted"
    scratch.mkdir()
    result, count = collada_input(path, scratch)
    doc = ET.parse(result)
    assert count == 1 and "texcoord" not in path.read_text()
    if binding:
        assert doc.find(".//{urn:test}texture").get("texcoord") == "UVMap"
    else:
        assert doc.find(".//{urn:test}color") is not None


@pytest.mark.parametrize("inline", [True, False])
def test_revision_preserves_existing_bytes_and_excludes_oversize(tmp_path, inline):
    base, additions, dest = (tmp_path / name for name in ("base", "add", "out"))
    for p in (base, additions / "blobs", dest):
        p.mkdir(parents=True)
    pack = b"existing"
    old_key = "packages" if inline else "package_index"
    original = {"bundle": {"files": []}} if inline else [0, len(pack), digest(pack)]
    index = {
        "schema": "benchmark-asset-catalog.v2",
        "assets": [
            {"id": "old"},
            {"id": "new", "preview_unavailable": "limit"},
            {"id": "large", "preview_unavailable": "limit"},
        ],
        old_key: {"old": original},
        "blob_offsets": {digest(pack): 0},
    }
    raw = json.dumps(index).encode()
    (base / "catalog.json").write_bytes(raw)
    (base / "geometry.pack").write_bytes(pack)
    member = {"path": "preview.glb", "size_bytes": len(pack), "sha256": digest(pack)}
    package = {
        "bundle": {
            "entrypoint": "preview.glb", "format": "glb",
            "files": [member],
            "total_bytes": len(pack),
            "limitations": ["static"],
            "preview_source": {"entrypoint_sha256": digest(b"source")},
        }
    }
    (additions / "blobs" / digest(pack)).write_bytes(pack)
    for name in ("new", "large"):
        (additions / name).mkdir()
        (additions / name / "package.json").write_text(json.dumps(package))
    count = append_previews(
        base, digest(raw), digest(pack), additions, dest, original_sizes={"new": MAX_BUNDLE, "large": MAX_BUNDLE + 1}
    )
    new = json.loads((dest / "catalog.json").read_bytes())
    assert count == 1 and new[old_key]["old"] == original
    assert set(new[old_key]) == {"new", "old"} and (dest / "geometry.pack").read_bytes().startswith(pack)
    assert new["blob_offsets"] == index["blob_offsets"] and new["assets"][1]["reference_unavailable"]
    assert "128 MiB" in new["assets"][2]["preview_unavailable"]


def test_collada_resolves_nested_texture_within_the_asset_root(tmp_path):
    asset = tmp_path / "asset"
    mesh = asset / "meshes" / "model.dae"
    mesh.parent.mkdir(parents=True)
    texture = asset / "tex" / "a.png"
    texture.parent.mkdir()
    texture.write_bytes(b"texture")
    mesh.write_text('<COLLADA><image><init_from>../tex/a.png</init_from></image>'
                    '<diffuse><texture/></diffuse></COLLADA>')
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    normalized, repairs = collada_input(mesh, scratch, asset)
    assert repairs == 1
    assert (scratch / ET.parse(normalized).findtext(".//init_from")).read_bytes() == b"texture"
    normalized, _ = collada_input(mesh, scratch, mesh.parent)
    assert ET.parse(normalized).find(".//image") is None


def test_collada_default_sibling_textures_decode_uri_and_drop_only_missing_maps(tmp_path):
    mesh = tmp_path / "meshes" / "robot.dae"
    mesh.parent.mkdir()
    textures = tmp_path / "textures"
    textures.mkdir()
    (textures / "side panel.png").write_bytes(b"image")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    mesh.write_text("""<COLLADA><library_images>
      <image id="side"><init_from>../textures/side%20panel.png</init_from></image>
      <image id="missing"><init_from>../textures/missing.png</init_from></image></library_images>
      <effect><profile_COMMON>
      <newparam sid="surface"><surface><init_from>missing</init_from></surface></newparam>
      <newparam sid="sampler"><sampler2D><source>surface</source></sampler2D></newparam>
      <technique><phong><diffuse><texture texture="sampler" texcoord="UV"/></diffuse>
      <ambient><texture texture="side" texcoord="UV"/></ambient></phong></technique>
      </profile_COMMON></effect></COLLADA>""")
    normalized, _ = collada_input(mesh, scratch)
    doc = ET.parse(normalized)
    assert (scratch / doc.findtext(".//image/init_from")).read_bytes() == b"image"
    assert [img.get("id") for img in doc.iter("image")] == ["side"]
    assert doc.find(".//newparam") is None and doc.find(".//diffuse/color") is not None
    assert doc.find(".//ambient/texture").get("texture") == "side"
    assert "missing.png" in mesh.read_text()


@pytest.mark.parametrize("reference", ["../textures/%2e%2e/private.png", "%2Fetc/absent", "file%3A///absent",
                                       "../textures/link/missing.png"])
def test_collada_omits_out_of_scope_optional_images(tmp_path, reference):
    mesh = tmp_path / "meshes" / "model.dae"
    mesh.parent.mkdir()
    textures = tmp_path / "textures"
    textures.mkdir()
    (textures / "link").symlink_to(tmp_path.parent, target_is_directory=True)
    mesh.write_text(f"<COLLADA><image><init_from>{reference}</init_from></image></COLLADA>")
    normalized, _ = collada_input(mesh, tmp_path)
    assert ET.parse(normalized).find(".//image") is None
    assert not list(tmp_path.glob("texture-*"))


def test_mujoco_frame_applies_nested_defaults_and_removes_inherited_collision():
    model = b"""<mujoco><default><mesh scale="2 2 2"/><material rgba="0 1 0 1"/>
      <default class="collision"><geom group="0"/></default></default><asset>
      <mesh name="shape" file="shape.obj"/><material name="green"/></asset>
      <worldbody><frame pos="1 0 0"><geom mesh="shape" material="green"/>
      <body childclass="collision"><geom type="box"/></body></frame></worldbody></mujoco>"""
    raw, count = mujoco_copy(model, lambda path, directory, kind: path)
    output = ET.fromstring(raw)
    assert count == 1 and output.find(".//frame").get("pos") == "1 0 0"
    assert len(output.findall(".//worldbody//geom")) == 1
    assert output.find("./asset/mesh").get("scale") == "2 2 2"
    assert output.find("./asset/material").get("rgba") == "0 1 0 1"
