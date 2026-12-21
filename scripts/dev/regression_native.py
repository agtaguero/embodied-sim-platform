"""Run supplemental native checks in a temporary offline test image. Never issues a release gate."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree

from . import local_regression as suite
from .regression_checks import PROJECT, group, initialize


RESULTS = Path("/results/native")
MESA_VENDOR = Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json")
MESA = {
    "tests.resources.test_benchmark_workflow.test_reference_composition_sample_and_rendered_native_trial",
    "tests.resources.test_composed_demonstrations.test_native_episode_replays_every_recorded_state_contact_and_rgb",
    "tests.resources.test_composed_initial_capture.test_saved_instance_rgb_matches_native_trial_before_for_two_layouts",
    "tests.resources.test_composed_keyboard_control.test_saved_keyboard_push_uses_contact_and_reopens_at_original_rgb",
    "tests.resources.test_composed_task_worker.test_full_native_cli_containment_and_render",
    "tests.resources.test_resource_execution.test_native_api_restore_persistence_and_reference_protection",
    "tests.resources.test_scene_composition_worker.test_full_native_panda_composition",
    "tests.resources.test_scene_composition_worker.test_cli_uses_bounded_worker_contract",
}
SELECTION = ["-m", "native", "tests/resources"]


def evidence(results, mode, commit, tree):
    if mode != "mesa":
        raise ValueError("Unsupported native check")
    xml = results / "mesa.xml"
    files = {p.name: suite._digest(p) for p in (xml, results / "mesa.log")}
    counts = suite._counts(xml)
    session, = ElementTree.parse(xml).getroot()
    names = {c.get("classname", "") + "." + c.get("name", "") for c in session.findall("testcase")}
    if (counts["skipped"] or len(names) != counts["passed"] or not MESA <= names
            or any(not name.startswith("tests.resources.") for name in names)):
        raise ValueError("Missing, skipped, duplicated or unrelated native checks")
    return dict(schema="sim-platform-native-checks.v1", mode=mode, source_commit=commit, source_tree=tree,
                selection=SELECTION, files=files, qualified=False, deployed=False, **counts)


def run(mode, commit):
    tree = initialize(RESULTS, commit)
    if not MESA_VENDOR.is_file() or any(Path("/dev").glob("nvidia*")):
        raise ValueError("Expected software-only Mesa EGL without GPU devices")
    group(RESULTS, mode, SELECTION, dict(
        LIBGL_ALWAYS_SOFTWARE="1", MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl", EGL_PLATFORM="surfaceless",
        __EGL_VENDOR_LIBRARY_FILENAMES=str(MESA_VENDOR), CUDA_VISIBLE_DEVICES=""))
    if suite._tree(PROJECT, commit, checkout=True) != tree:
        raise ValueError("Test checkout changed")
    return evidence(RESULTS, mode, commit, tree)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", choices=["mesa"], required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.mode, args.commit), sort_keys=True))
