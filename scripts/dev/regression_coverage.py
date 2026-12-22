"""Read back one commit's offline pytest coverage. No test, native qualification or release is run."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree

from . import local_regression as suite, regression_native as native, regression_roles as roles
from . import regression_services as services


single = suite.single
SUPPLEMENTS = {"services", *native.SELECTIONS, *roles.runner.TESTS}


def _identity(nodeid):
    # pytest's JUnit classname includes nested classes. Parameters may themselves contain ::, / or dots.
    address, bracket, params = nodeid.partition("[")
    path, *names = address.split("::")
    if not path.startswith("tests/") or not path.endswith(".py") or not names or not all(names):
        raise ValueError(f"Invalid collected pytest node ID: {nodeid!r}")
    return ".".join([path[:-3].replace("/", "."), *names[:-1]]), names[-1] + bracket + params


def _collection(directory, files):
    if suite.COLLECTION not in files:
        raise ValueError("Missing pinned collection. Run the offline software suite with collection recording.")
    data = single.pinned(directory / suite.COLLECTION, files[suite.COLLECTION])
    selected, deselected = data["selected"], data["deselected"]
    if data["selection"] != suite.SELECTION or not isinstance(selected, list) or not isinstance(deselected, list):
        raise ValueError("Unexpected collection or marker selection")
    index = {_identity(node): node for node in selected}
    excluded = {_identity(node): node for node in deselected}
    index.update(excluded)
    if len(index) != len(selected) + len(deselected):
        raise ValueError("Duplicate or ambiguous JUnit identity in collection")
    return index, set(excluded)


def _junit(path, files):
    # Parse the pinned bytes, even if a report changes between this read and the runner's own checks.
    raw = single._read(path)
    if sha256(raw).hexdigest() != files[path.name]:
        raise ValueError(f"JUnit report changed: {path}")
    root = ElementTree.fromstring(raw)
    if root.tag != "testsuites" or len(root) != 1 or root[0].tag != "testsuite":
        raise ValueError(f"Expected one pytest session in {path}")
    results = {}
    for case in root[0].findall("testcase"):
        key = case.get("classname"), case.get("name")
        outcomes = [item.tag for item in case if item.tag not in {"properties", "system-out", "system-err"}]
        if (not all(key) or key in results or len(outcomes) > 1
                or set(outcomes) - {"failure", "error", "skipped"}):
            raise ValueError(f"Missing, duplicate or ambiguous testcase in {path}: {key!r}")
        results[key] = outcomes[0] if outcomes else "passed"
    failures, errors = len(root.findall(".//failure")), len(root.findall(".//error"))
    if failures or errors:
        failed = [key for key, status in results.items() if status in {"failure", "error"}]
        raise ValueError(f"{path}: {failures} failures, {errors} errors in {failed!r}")
    if (any(child.tag not in {"testcase", "properties"} for child in root[0])
            or len(results) != len(root.findall(".//testcase"))
            or sum(v == "skipped" for v in results.values()) != len(root.findall(".//skipped"))):
        raise ValueError(f"Unexpected JUnit structure in {path}")
    return results


def _match(record, expected, label="regression evidence"):
    # Compare JSON types as well as values, particularly counts and booleans.
    for key, value in expected.items():
        if key not in record or suite.encode(record[key]) != suite.encode(value):
            raise ValueError(f"Inconsistent {key} in {label}")


def _receipt(pair, commit, tree):
    filename, checksum = pair
    path = Path(filename)
    record = single.pinned(path, checksum)
    if path.name == "runner.json":
        group, schema = "suite", "sim-platform-offline-regression.v1"
    elif path.name == "service-checks.json" and record["mode"] == "all":
        group, schema = "services", "sim-platform-service-checks.v1"
    elif path.name == "native-checks.json" and record["mode"] in native.SELECTIONS:
        group, schema = record["mode"], "sim-platform-native-checks.v1"
    elif path.name == "role-checks.json" and record["role"] in roles.runner.TESTS:
        group, schema = record["role"], "sim-platform-role-checks.v1"
    else:
        raise ValueError(f"Unexpected regression receipt or group: {path}")
    _match(record, dict(schema=schema, source_commit=commit, source_tree=tree, test_network="none",
                        qualified=False, deployed=False), path)
    return group, path.parent, record


def _offline_inputs(directory, record):
    if record["image_retired"] is not True or single._cache_drift(record["images_before"], record["images_after"]):
        raise ValueError("Incomplete offline image retirement")
    inputs = single.pinned(directory / "inputs.json", record["inputs_sha256"])
    commit = record["source_commit"]
    _match(inputs["source"], dict(commit=commit, tree=record["source_tree"]))
    for name in ("materials", "fixtures"):
        _match(inputs[name], dict(source_commit=commit))
    if record.get("mode") == "sources":
        _match(inputs["native_sources"], dict(source_commit=commit))
    if record.get("mode") == "all":
        _match(inputs["services"], dict(mode="all"))


def _software(root, directory, record):
    _offline_inputs(directory, record)
    path = directory / "results/suite" / suite.RECEIPT
    pin = record["receipt_sha256"]
    report = single.pinned(path, pin)
    index, deselected = _collection(path.parent, report["reports"])
    results = _junit(path.parent / "pytest.xml", report["reports"])
    checked = suite.verify(root, record["source_commit"], path, pin)
    _match(record, {key: checked[key] for key in ("passed", "skipped")})
    if results.keys() != index.keys() - deselected:
        raise ValueError("Software JUnit cases differ from the selected collection")
    skipped = {key for key, status in results.items() if status == "skipped"}
    return index, deselected, skipped


def _supplement(root, group, directory, record):
    # Each original evidence builder rejects skips. Only return identities after that check.
    commit, tree = record["source_commit"], record["source_tree"]
    if group in roles.runner.TESTS:
        results = _junit(directory / "pytest.xml", record["reports"])
        runner = single.updates.git(root, "cat-file", "blob", commit + ":" + roles.RUNNER)
        expected = dict(roles._reports(directory, group), published=False, runner_sha256=sha256(runner).hexdigest())
        _match(record, expected, directory)
        return {group: set(results)}
    _offline_inputs(directory, record)
    if group == "services":
        folder = directory / "results/services"
        checks = {name: set(_junit(folder / f"{name}.xml", record["groups"][name]["files"]))
                  for name in services.groups("all")}
        _match(record, services.evidence(folder, "all", commit, tree))
        if (checks["registry"] != {_identity(node) for node in services.REGISTRY}
                or checks["recovery"] != {_identity(services.RECOVERY)}):
            raise ValueError("Unexpected registry or recovery test identities")
        return checks
    folder = directory / "results/native"
    results = _junit(folder / f"{group}.xml", record["files"])
    _match(record, native.evidence(folder, group, commit, tree))
    return {group: set(results)}


def run(root, commit, runner, checks):
    tree = suite._tree(root, commit)
    group, directory, record = _receipt(runner, commit, tree)
    if group != "suite":
        raise ValueError("Expected runner.json for the software suite")
    pins = {group: runner[1]}
    supplements = {}
    for pair in checks:
        name, folder, receipt = _receipt(pair, commit, tree)
        if name in pins:
            raise ValueError(f"Duplicate regression group: {name}")
        pins[name] = pair[1]
        supplements[name] = folder, receipt

    index, deselected, skipped = _software(root, directory, record)
    initial = index.keys() - skipped - deselected
    passed = initial.copy()
    additions = {}
    for name, (folder, receipt) in supplements.items():
        for session, cases in _supplement(root, name, folder, receipt).items():
            additions[session] = dict(passed=len(cases), from_skipped=len(cases & skipped),
                                      from_deselected=len(cases & deselected), already_passed=len(cases & initial),
                                      extra=len(cases - index.keys()))
            passed.update(cases)
    missing = SUPPLEMENTS - pins.keys()
    uncovered = index.keys() - passed
    extra = passed - index.keys()
    return dict(schema="sim-platform-regression-coverage.v1", source_commit=commit, source_tree=tree,
                receipt_digests=pins, selection=suite.SELECTION,
                collected=len(index), passed=len(index) - len(uncovered),
                suite=dict(selected=len(index) - len(deselected), passed=len(initial), skipped=len(skipped),
                           deselected=len(deselected)), supplements=additions, failures=0, errors=0,
                repeated_passes=len(initial) + sum(s["passed"] for s in additions.values()) - len(passed),
                extra=len(extra), extra_cases=[dict(classname=c, name=n) for c, n in sorted(extra)],
                uncovered=len(uncovered), missing_groups=sorted(missing),
                uncovered_skipped=sorted(index[k] for k in skipped - passed),
                uncovered_deselected=sorted(index[k] for k in deselected - passed),
                complete=not (missing or uncovered), qualified=False, published=False, deployed=False)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Use independent digests from trusted runners. Exit 0 for full coverage of the recorded pytest "
               "collection, 1 for missing cases or groups and 2 for invalid evidence.")
    parser.add_argument("--commit", required=True)
    parser.add_argument("--runner", required=True, nargs=2, action="append", metavar=("FILE", "SHA256"),
                        help="Absolute path to the offline runner.json and its independent digest.")
    parser.add_argument("--checks", action="append", nargs=2, metavar=("FILE", "SHA256"), default=[],
                        help="Repeat for service-checks.json (all), both native and all three role receipts.")
    args = parser.parse_args(argv)
    if len(args.runner) != 1:
        parser.error("Provide exactly one offline runner")
    try:
        result = run(single.build.ROOT, args.commit, args.runner[0], args.checks)
    except (AttributeError, LookupError, OSError, RuntimeError, TypeError, ValueError, ElementTree.ParseError,
            subprocess.SubprocessError) as exc:
        print("Invalid regression evidence:", exc, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
