"""Supplement the offline software suite with opt-in, disposable local service tests."""

import argparse
import json
import os
from pathlib import Path
import pwd
import re
from xml.etree import ElementTree

from . import local_regression as suite
from . import regression_service_inputs as inputs
from .regression_checks import PROJECT, WORK, group, initialize
from .regression_persistence import persistence


REGISTRY = [
    "tests/cluster_execution/test_release_images.py::test_distribution_release_rotation_with_shared_child_and_readback",
    "tests/cluster_execution/test_image_promotion.py::test_two_store_copy_and_restore_after_source_removal",
    "tests/cluster_execution/test_image_promotion.py::test_stage_archived_receiver_preserves_its_manifest_and_source",
    "tests/cluster_execution/test_image_promotion.py::test_future_candidates_survive_post_promotion_sweep_until_used_or_abandoned",
]
RECOVERY = "tests/control_plane/isolated_object_recovery.py::test_joint_recovery_without_primary"
INPUTS = Path("/service-inputs")
RESULTS = Path("/results/services")


def groups(mode):
    commands = {}
    if "postgres" in inputs.MODES[mode]:
        commands["s3"] = ["-m", "not postgres", "tests/control_plane/test_postgres_artifacts.py"]
        commands["postgres"] = ["-m", "postgres", "tests"]
        commands["recovery"] = [RECOVERY]
    if "distribution" in inputs.MODES[mode]:
        commands["registry"] = REGISTRY
    return commands


def _recovery_count(path):
    session, = ElementTree.parse(path).getroot()
    cases = session.findall("testcase")
    properties = session.findall("./properties/property[@name='independent_revisions']")
    value = properties[0].get("value", "") if len(properties) == 1 else ""
    if (len(cases) != 1 or cases[0].get("name") != RECOVERY.split("::")[1]
            or not re.fullmatch(r"[1-9][0-9]{0,8}", value) or int(value) < 2):
        raise ValueError("Expected joint recovery with independently verified object revisions")
    return int(value)


def evidence(results, mode, commit, tree):
    reports = {}
    for name, selection in groups(mode).items():
        xml = results / (name + ".xml")
        digests = {p.name: suite._digest(p) for p in (xml, results / (name + ".log"))}
        counts = suite._counts(xml)
        if counts["skipped"] or name == "registry" and counts["passed"] != len(REGISTRY):
            raise ValueError("Missing or skipped service regression tests")
        reports[name] = dict(selection=selection, files=digests, passed=counts["passed"])
        if name == "recovery":
            reports[name]["independent_revisions"] = _recovery_count(xml)
    restart = None
    if "postgres" in reports:
        path = results / "restart.json"
        digest = suite._digest(path)
        restart = json.loads(path.read_bytes())
        if not isinstance(restart, dict):
            raise ValueError("Missing restart evidence")
        before, after = restart.get("previous_start_us"), restart.get("postgres_start_us")
        pin = restart.get("probe_sha256")
        expected = dict(postgres_marker=1729, versions=2, missing_status=404, remaining_databases=0, storage_rechecked=True,
                        previous_start_us=before, postgres_start_us=after, probe_sha256=pin, independent_reader=True)
        if (type(before) is not int or type(after) is not int or not 0 < before < after
                or not isinstance(pin, str) or not re.fullmatch("[0-9a-f]{64}", pin)
                or suite.encode(restart) != suite.encode(expected)):
            raise ValueError("Unexpected persistence check after restart")
        restart["sha256"] = digest
    return dict(schema="sim-platform-service-checks.v1", mode=mode, source_commit=commit, source_tree=tree,
                groups=reports, restart=restart, passed=sum(r["passed"] for r in reports.values()), skipped=0,
                qualified=False, deployed=False)


def run(mode, commit):
    tree = initialize(RESULTS, commit, INPUTS)
    inputs.unpack(PROJECT, INPUTS, WORK, mode)
    commands = groups(mode)
    if "registry" in commands:
        group(RESULTS, "registry", commands.pop("registry"), dict(
            DISTRIBUTION_BIN=str(WORK / "registry"),
            SIM_PLATFORM_TEST_ARCHIVE_RECIPE=str(INPUTS / "oidc-recovery.Dockerfile")))
    if commands:
        pwd.getpwuid(os.getuid())  # Peer authentication must resolve the current UID in this image.
        recovery = commands.pop("recovery")
        with persistence(WORK) as (extra, redact, proof, online):
            with online:
                for name, selection in commands.items():
                    group(RESULTS, name, selection, extra, redact)
            group(RESULTS, "recovery", recovery, extra, redact)
        with (RESULTS / "restart.json").open("xb") as out:
            out.write(suite.encode(proof))
    if suite._tree(PROJECT, commit, checkout=True) != tree:
        raise ValueError("Test checkout changed")
    return evidence(RESULTS, mode, commit, tree)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", choices=inputs.MODES, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.mode, args.commit), sort_keys=True))
