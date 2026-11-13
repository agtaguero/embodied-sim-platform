"""Bind four legacy demonstration objects to their current native task names.

These pinned LIBERO demonstrations contain the original salad-dressing body,
while the current task declares new_salad_dressing_1. Replay already restores
the recorded MJCF physics. Keep that body, its assets, joints and transforms;
only bind its native lookup names. In particular, do not substitute the newer
object XML, whose body hierarchy and placement differ.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET


TASKS = frozenset(
    "libero_90/LIVING_ROOM_SCENE4_" + suffix
    for suffix in (
        "pick_up_the_black_bowl_on_the_left_and_put_it_in_the_tray",
        "pick_up_the_chocolate_pudding_and_put_it_in_the_tray",
        "stack_the_left_bowl_on_the_right_bowl_and_place_them_in_the_tray",
        "stack_the_right_bowl_on_the_left_bowl_and_place_them_in_the_tray",
    )
)
OLD = "salad_dressing_1_"
NEW = "new_salad_dressing_1_"
EXPECTED = {("body", OLD + "main"), ("joint", OLD + "joint0"),
            ("site", OLD + "default_site")} | {("geom", OLD + f"g{i}") for i in range(16)}


def bind_recorded_model_names(xml: str, task_id: str):
    """Return the model and explicit provenance for the verified legacy layout.

The caller verifies the registered source bytes and current BDDL identity first.
Unrelated tasks and already current models remain byte-for-byte unchanged.
Reject partial layouts, collisions and unexpected references rather than guess
how another source version should be translated.
"""
    if task_id not in TASKS:
        return xml, None
    tree = ET.fromstring(xml)
    physical = [node for node in tree.iter() if node.tag in {"body", "joint", "geom", "site"}]
    selected = [node for node in physical if node.get("name", "").startswith(OLD)]
    if not selected:
        return xml, None
    if len(selected) != len(EXPECTED) or {(node.tag, node.get("name")) for node in selected} != EXPECTED:
        raise ValueError("Legacy LIBERO object name layout differs from the verified source")
    if any(node.get("name", "").startswith(NEW) for node in physical):
        raise ValueError("Legacy LIBERO object name binding would collide")
    names = {name: NEW + name[len(OLD):] for _, name in EXPECTED}
    for node in tree.iter():
        for key, value in node.attrib.items():
            if node in selected and key == "name":
                continue
            if any(token in names for token in value.split()):
                raise ValueError("Unexpected reference to a legacy LIBERO object name")
    for node in selected:
        node.set("name", names[node.get("name")])
    return ET.tostring(tree, encoding="unicode"), {
        "policy": "libero-scene4-recorded-object-names.v1",
        "names": dict(sorted(names.items())),
        "scope": "native lookup names only; recorded body hierarchy, physics and asset references retained",
    }
