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
SOURCES = {
    "tests.models.test_checkpoint_bridge.test_actual_frozen_libero_fixture_is_exact_when_installed",
    "tests.models.test_pi05_reference_qa.test_frozen_official_args_class_compiles_in_real_module",
    "tests.native_execution.test_libero_native_contract.test_descriptor_matches_locked_environment_and_all_task_files",
    "tests.native_execution.test_libero_suites.test_catalog_matches_pinned_native_task_map_and_all_official_assets",
    "tests.native_execution.test_new_benchmarks.test_frozen_catalog_matches_complete_pinned_source[robocasa-365]",
    "tests.native_execution.test_new_benchmarks.test_frozen_catalog_matches_complete_pinned_source[robotwin-50]",
    "tests.native_execution.test_new_benchmarks.test_frozen_catalog_matches_complete_pinned_source[simpler-72]",
}
SELECTIONS = {
    "mesa": ["-m", "native", "tests/resources"],
    "sources": ["-m", "native", *sorted({n.rsplit(".", 1)[0].replace(".", "/") + ".py" for n in SOURCES})],
}


def evidence(results, mode, commit, tree):
    if mode not in SELECTIONS:
        raise ValueError("Unsupported native check")
    xml = results / f"{mode}.xml"
    files = {p.name: suite._digest(p) for p in (xml, results / f"{mode}.log")}
    counts = suite._counts(xml)
    session, = ElementTree.parse(xml).getroot()
    names = {c.get("classname", "") + "." + c.get("name", "") for c in session.findall("testcase")}
    complete = (names == SOURCES if mode == "sources"
                else MESA <= names and all(name.startswith("tests.resources.") for name in names))
    if counts["skipped"] or len(names) != counts["passed"] or not complete:
        raise ValueError("Missing, skipped, duplicated or unrelated native checks")
    return dict(schema="sim-platform-native-checks.v1", mode=mode, source_commit=commit, source_tree=tree,
                selection=SELECTIONS[mode], files=files, qualified=False, deployed=False, **counts)


def run(mode, commit):
    tree = initialize(RESULTS, commit)
    if any(Path("/dev").glob("nvidia*")):
        raise ValueError("Native fixture checks do not use GPU devices")
    env = dict(CUDA_VISIBLE_DEVICES="", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="file", GIT_OPTIONAL_LOCKS="0")
    if mode == "mesa":
        if not MESA_VENDOR.is_file():
            raise ValueError("Expected software-only Mesa EGL")
        env.update(LIBGL_ALWAYS_SOFTWARE="1", MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl", EGL_PLATFORM="surfaceless",
                   __EGL_VENDOR_LIBRARY_FILENAMES=str(MESA_VENDOR))
    group(RESULTS, mode, SELECTIONS[mode], env)
    if suite._tree(PROJECT, commit, checkout=True) != tree:
        raise ValueError("Test checkout changed")
    return evidence(RESULTS, mode, commit, tree)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", choices=SELECTIONS, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.mode, args.commit), sort_keys=True))
