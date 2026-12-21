"""Supplement the offline software suite with opt-in, disposable local service tests."""

import argparse
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
from xml.etree import ElementTree

from . import local_regression as suite
from . import regression_service_inputs as inputs
from .regression_persistence import persistence


REGISTRY = [
    "tests/cluster_execution/test_release_images.py::test_distribution_release_rotation_with_shared_child_and_readback",
    "tests/cluster_execution/test_image_promotion.py::test_two_store_copy_and_restore_after_source_removal",
    "tests/cluster_execution/test_image_promotion.py::test_stage_archived_receiver_preserves_its_manifest_and_source",
    "tests/cluster_execution/test_image_promotion.py::test_future_candidates_survive_post_promotion_sweep_until_used_or_abandoned",
]
RECOVERY = "tests/control_plane/isolated_object_recovery.py::test_joint_recovery_without_primary"
PROJECT = Path("/project")
INPUTS = Path("/service-inputs")
RESULTS = Path("/results/services")
WORK = Path("/tmp/site")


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
        expected = dict(postgres_marker=1729, versions=2, missing_status=404, remaining_databases=0,
                        previous_start_us=before, postgres_start_us=after, probe_sha256=pin, independent_reader=True)
        if (type(before) is not int or type(after) is not int or not 0 < before < after
                or not isinstance(pin, str) or not re.fullmatch("[0-9a-f]{64}", pin)
                or suite.encode(restart) != suite.encode(expected)):
            raise ValueError("Unexpected persistence check after restart")
        restart["sha256"] = digest
    return dict(schema="sim-platform-service-checks.v1", mode=mode, source_commit=commit, source_tree=tree,
                groups=reports, restart=restart, passed=sum(r["passed"] for r in reports.values()), skipped=0,
                qualified=False, deployed=False)


def _isolated(*, initialized=False):
    status = Path("/proc/self/status").read_text()
    mounts = [line.split() for line in Path("/proc/mounts").read_text().splitlines()]
    if (not os.getuid() or os.getuid() != os.geteuid() or not os.getgid()
            or set(os.getgroups()) - {os.getgid()} or set(os.listdir("/sys/class/net")) != {"lo"}
            or not re.search(r"^CapEff:\s*0+$", status, re.MULTILINE)
            or not re.search(r"^NoNewPrivs:\s*1$", status, re.MULTILINE)
            or not any(row[1:3] == ["/tmp", "tmpfs"] for row in mounts)
            or any(not os.statvfs(p).f_flag & os.ST_RDONLY for p in ("/", PROJECT, INPUTS, "/fixtures"))
            or Path("/var/run/docker.sock").exists() or Path.cwd() != PROJECT
            or (not initialized and any(Path("/results").iterdir()))):
        raise ValueError("Use the non-root, loopback-only offline test container with an empty results directory")


def _environment():
    keep = ("PATH", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT",
            "SIM_PLATFORM_TEST_EVALUATOR_ROOT", "SIM_PLATFORM_TEST_PANDA_ASSETS")
    env = {k: os.environ[k] for k in keep}
    env.update(HOME=str(WORK), TMPDIR="/tmp", LC_ALL="C", TZ="UTC", LANG="C", KUBECONFIG=os.devnull,
               AWS_EC2_METADATA_DISABLED="true", OTEL_SDK_DISABLED="true",
               OTEL_TRACES_EXPORTER="none", OTEL_METRICS_EXPORTER="none",
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PIP_NO_INDEX="1", NPM_CONFIG_OFFLINE="true",
               PYTHONDONTWRITEBYTECODE="1", UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never")
    return env


def _group(name, selection, extra, redact=()):
    work = WORK / ("check-" + name)
    work.mkdir()
    env = dict(os.environ, **extra, SIM_PLATFORM_DATA=str(work / "data"),
               SIM_PLATFORM_RUNTIME_HOME=str(work / "runtimes"), XDG_CACHE_HOME=str(work / "cache"))
    cmd = [sys.executable, "-B", "-m", "pytest", "-q", "-rs", "--tb=short", "-p", "no:cacheprovider",
           "--basetemp", str(work / "tests"), "--junitxml", str(work / "pytest.xml"), *selection]
    print("Testing", name, file=sys.stderr, flush=True)
    with (work / "pytest.log").open("xb") as log:
        run = subprocess.run(cmd, cwd=PROJECT, env=env, stdout=log, stderr=subprocess.STDOUT)
    for ext in ("log", "xml"):
        path = work / ("pytest." + ext)
        if not path.exists():
            continue
        if path.stat().st_size > 32 * 1024**2:
            raise ValueError("Oversized service report")
        data = path.read_bytes()
        for token in redact:
            data = data.replace(token.encode(), b"[redacted]")
        with (RESULTS / f"{name}.{ext}").open("xb") as out:
            out.write(data)
    run.check_returncode()
    if suite._counts(RESULTS / (name + ".xml"))["skipped"]:
        raise ValueError(f"Skipped tests in {name}")


def run(mode, commit):
    _isolated()
    os.umask(0o077)
    env = _environment()
    os.environ.clear()
    os.environ.update(env)
    tree = suite._tree(PROJECT, commit, checkout=True)
    WORK.mkdir()
    RESULTS.mkdir()
    os.chdir(WORK)
    inputs.unpack(PROJECT, INPUTS, WORK, mode)
    commands = groups(mode)
    if "registry" in commands:
        _group("registry", commands.pop("registry"), dict(
            DISTRIBUTION_BIN=str(WORK / "registry"),
            SIM_PLATFORM_TEST_ARCHIVE_RECIPE=str(INPUTS / "oidc-recovery.Dockerfile")))
    if commands:
        pwd.getpwuid(os.getuid())  # Peer authentication must resolve the current UID in this image.
        recovery = commands.pop("recovery")
        with persistence(WORK) as (extra, redact, proof, online):
            with online:
                for name, selection in commands.items():
                    _group(name, selection, extra, redact)
            _group("recovery", recovery, extra, redact)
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
