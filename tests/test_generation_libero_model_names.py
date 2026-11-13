import copy
import shutil
import xml.etree.ElementTree as ET

import pytest

from local_platform.generation.libero_model_names import (
    EXPECTED, NEW, OLD, TASKS, bind_recorded_model_names,
)


@pytest.fixture
def model():
    root = ET.Element("mujoco")
    asset = ET.SubElement(root, "asset")
    ET.SubElement(asset, "mesh", name=OLD + "textured_vis", file="/pinned/salad_dressing/visual.msh")
    world = ET.SubElement(root, "worldbody")
    body = ET.SubElement(world, "body", name=OLD + "main", pos="0.1 -0.2 0.3", quat="1 0 0 0")
    ET.SubElement(body, "joint", name=OLD + "joint0", type="free", damping="0.0005")
    ET.SubElement(body, "site", name=OLD + "default_site", pos="0 0 0", size="0.005")
    for i in range(16):
        ET.SubElement(body, "geom", name=OLD + f"g{i}", mesh=OLD + "textured_vis", friction="1 0.005 0.0001")
    ET.SubElement(world, "body", name="wooden_tray_1_main", pos="0 0 0")
    return root


@pytest.mark.parametrize("task", sorted(TASKS))
def test_binding_changes_only_lookup_names_and_records_exact_mapping(model, task):
    before = copy.deepcopy(model)
    output, evidence = bind_recorded_model_names(ET.tostring(model, encoding="unicode"), task)
    after = ET.fromstring(output)
    assert evidence["names"] == {name: NEW + name[len(OLD):] for _, name in EXPECTED}
    assert evidence["policy"] == "libero-scene4-recorded-object-names.v1"
    assert len(list(after.iter())) == len(list(before.iter()))
    for original, adapted in zip(before.iter(), after.iter()):
        assert original.tag == adapted.tag
        attributes = dict(original.attrib)
        if (original.tag, original.get("name")) in EXPECTED:
            attributes["name"] = evidence["names"][original.get("name")]
        assert adapted.attrib == attributes
    assert bind_recorded_model_names(output, task) == (output, None)


def test_unrelated_task_is_unchanged_even_with_old_names(model):
    xml = ET.tostring(model, encoding="unicode")
    task = "libero_90/LIVING_ROOM_SCENE4_pick_up_the_salad_dressing_and_put_it_in_the_tray"
    assert bind_recorded_model_names(xml, task) == (xml, None)


@pytest.mark.parametrize("mutation,message", [
    ("missing", "layout differs"), ("duplicate", "layout differs"),
    ("extra", "layout differs"), ("collision", "would collide"),
    ("reference", "Unexpected reference"),
])
def test_unverified_layout_is_rejected_without_mutating_source(model, mutation, message):
    body = model.find("worldbody/body")
    if mutation == "missing":
        body.remove(body.find("geom"))
    elif mutation == "duplicate":
        body.append(copy.deepcopy(body.find("geom")))
    elif mutation == "extra":
        ET.SubElement(body, "body", name=OLD + "unverified")
    elif mutation == "collision":
        ET.SubElement(body, "body", name=NEW + "main")
    else:
        ET.SubElement(model, "exclude", body1=OLD + "main", body2="wooden_tray_1_main")
    xml = ET.tostring(model, encoding="unicode")
    with pytest.raises(ValueError, match=message):
        bind_recorded_model_names(xml, next(iter(TASKS)))
    assert ET.tostring(model, encoding="unicode") == xml


def test_binding_code_change_invalidates_provider_acceptance_identity(tmp_path):
    from local_platform.generation import provider_registry

    provider = "libero_registry_source_replay"
    registration = provider_registry.registration(provider)
    binding = "local_platform/generation/libero_model_names.py"
    assert binding in registration["sources"]
    paths = [*provider_registry.COMMON_SOURCES, *registration["sources"],
             f"local_platform/generation/providers/{provider}.json",
             f"local_platform/generation/{registration['module']}.py"]
    for relative in paths:
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(provider_registry.ROOT / relative, destination)
    before = provider_registry.code_identity(provider, tmp_path)
    path = tmp_path / binding
    path.write_text(path.read_text() + "\n# changed execution binding\n")
    assert provider_registry.code_identity(provider, tmp_path) != before
