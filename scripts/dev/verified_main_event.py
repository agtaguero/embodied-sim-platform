"""Check one trusted main notification locally. No listener, publication or deployment."""

import argparse
import json
import os
from pathlib import Path
import subprocess

from . import local_main_event as events, offline_regression as runner

single = events.single


def _test_request(root, args, tree):
    directory = args.test_root
    if (directory is None or directory.resolve() != directory or not directory.is_dir()
            or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077):
        raise ValueError("Select an owned, private test directory without symlinks")
    if not args.maniskill_wheel or not (args.panda_repository or args.panda_from_catalog):
        raise ValueError("Provide both fixture sources")
    if not args.test_peak_bytes or not args.test_cache_limit_bytes or min(
            args.test_peak_bytes, args.test_cache_limit_bytes) < 1:
        raise ValueError("Set positive test peak and cache budgets")

    test = argparse.Namespace(commit=args.commit, inputs=args.test_inputs or args.inputs,
                              catalog_chain=args.test_catalog_chain, extend_catalog=[],
                              panda_repository=args.panda_repository, maniskill_wheel=args.maniskill_wheel,
                              reserve_bytes=args.scratch_free_bytes,
                              peak_bytes=args.test_peak_bytes, cache_limit_bytes=args.test_cache_limit_bytes,
                              cpus=8, memory_mib=16384, timeout_seconds=5400, services_only=None, native_only=None,
                              include_tools=args.include_tools, panda_from_catalog=args.panda_from_catalog)
    # A test transfer can be complete at its initial catalog. Never inherit image extensions.
    path, pin = test.inputs
    if pin != args.inputs[1]:
        raise ValueError("Both transfers must start at the same pinned inputs")
    spec, store = single.offline.open_inputs(Path(path), pin)
    build_root = Path(args.inputs[0]).absolute().parents[2]
    if store.root == build_root and not args.test_catalog_chain:
        raise ValueError("Provide the pinned test catalog chain for a shared material store")
    if any(folder.is_relative_to(store.root / part) for folder in (args.scratch_directory, args.state.parent)
           for part in ("blobs", "manifests")):
        raise ValueError("Keep event files outside sealed test materials")
    archive = args.prepare_release
    if archive and (archive.is_relative_to(store.root) or store.root.is_relative_to(archive)):
        raise ValueError("Keep the candidate store separate from test materials")

    extensions = single.offline.catalog_extensions(test, path, pin)
    manifest, store, chain = single.offline.extended_catalog(store.root / spec["material_catalog"], store, extensions)
    test.catalog_path = str(manifest.relative_to(store.root))
    selection = dict(source_commit=args.commit, source_tree=tree, inputs_sha256=pin, catalog_chain=chain)
    if test.panda_from_catalog:
        selection["panda_materials"] = runner.regression_fixtures.panda_materials(root, test.commit, store)
    if test.include_tools:
        selection["tools"] = runner.regression_tools.identity(root, test.commit)
    test.output = directory / single.release.fingerprint(selection)
    if test.output.is_relative_to(build_root):
        raise ValueError("Keep test outputs outside the build material store")
    runner.check_location(root, test, store)
    return test, selection


def _verified_gate(root, test, selection, completion):
    output = test.output
    if output.resolve() != output or not output.is_dir():
        raise ValueError("Invalid prior offline test directory")
    fields = {"selection", "runner_sha256", "receipt_sha256"}
    if set(completion) != fields:
        raise ValueError("Expected a completed local test run")
    same = events.evidence._same
    same(completion["selection"], selection, "offline regression inputs")
    result = single.pinned(output / "runner.json", completion["runner_sha256"])
    receipt = output / "results/suite" / runner.suite.RECEIPT
    checked = runner.suite.verify(root, test.commit, receipt, completion["receipt_sha256"])
    if (result["schema"] != "sim-platform-offline-regression.v1" or result["image_retired"] is not True
            or result["deployed"] is not False or result["qualified"] is not False
            or result["test_network"] != "none" or single._cache_drift(result["images_before"], result["images_after"])):
        raise ValueError("Incomplete offline runner verification")
    same(result["receipt_sha256"], completion["receipt_sha256"], "regression digest")
    for key in ("passed", "skipped", "source_tree", "source_commit"):
        same(result[key], checked[key], "regression " + key)
    inputs = single.pinned(output / "inputs.json", result["inputs_sha256"])
    if test.panda_from_catalog:
        same(inputs["fixtures"].get("panda_materials"), selection["panda_materials"], "locked Panda pack")
        same(inputs["fixtures"].get("panda_revision"), selection["panda_materials"]["revision"], "Panda revision")
    elif "panda_materials" in inputs["fixtures"]:
        raise ValueError("Unexpected Panda pack in the original offline test run")
    if test.include_tools:
        same(inputs.get("tools"), selection["tools"], "locked regression tools")
    elif "tools" in inputs:
        raise ValueError("Unexpected tools in the original offline test run")
    materials = inputs["materials"]
    same(materials["catalog_path"], test.catalog_path, "tool catalog path")
    same(materials["catalog_chain"], selection["catalog_chain"], "tool catalog")
    same(materials["local_bases"]["inputs_sha256"], selection["inputs_sha256"], "tool inputs")
    same(inputs["source"]["tree"], selection["source_tree"], "test tree")
    for source in (materials["source_commit"], inputs["source"]["commit"], inputs["fixtures"]["source_commit"]):
        same(source, test.commit, "tested source")
    return [str(receipt), completion["receipt_sha256"]]


def _obtain_gate(root, test, selection, *, claimed):
    # A trusted local directory holds the runner's original pins. A partial directory
    # must never cause an implicit rerun or be accepted from the inner JUnit alone.
    marker = test.output / "completed.json"
    reused = os.path.lexists(test.output)
    if reused:
        if not marker.is_file():
            raise ValueError("Offline tests busy or interrupted. Inspect the original test directory")
        completion = events._read(marker)
    else:
        if claimed:
            raise ValueError("Existing main event requires its original offline regression")
        fresh = runner.run(root, test)
        completion = dict(selection=selection, runner_sha256=fresh["runner_sha256"],
                          receipt_sha256=fresh["receipt_sha256"])
    pair = _verified_gate(root, test, selection, completion)
    if not reused:
        events._write(marker, completion)
    return pair, reused


def _checkout_main(root, expected=None):
    """Bind this invocation to one clean, checked-out local branch."""
    try:
        ref = single.updates.git(root, "symbolic-ref", "-q", "HEAD").decode().strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError("Use a checked-out local main branch") from exc
    if ref != events.site.MAIN:
        raise ValueError("Use a checked-out local main branch")
    commit = expected or single.updates.revision(root, events.site.MAIN)
    runner.suite._tree(root, commit, checkout=True)
    return events.site.current_main(root, commit)


def run(root, args):
    if getattr(args, "from_local_main", False):
        if args.commit or args.resume:
            raise ValueError("Resuming a claimed event requires --expect-main and its original checkpoint")
        # Work with a copy. The next notification must sample its own commit.
        args = argparse.Namespace(**dict(vars(args), commit=_checkout_main(root)))
        result = _process(root, args)
        _checkout_main(root, args.commit)
        return result
    return _process(root, args)


def _process(root, args):
    bases = {key: getattr(args, key.lower()) for key in single.offline.DEFAULTS}
    event = events._review(root, args, bases)
    events.check_resume(args, event)
    if event["decision"] != "build" or not (args.build or args.cache_only is not None):
        return dict(event, regression="not-run")
    if args.cache_only is not None and (args.cache_only <= 0 or args.existing):
        raise ValueError("A cache check needs a positive limit without existing images")

    request = events._request(args, event, bases)
    tree = runner.suite._tree(root, args.commit, checkout=True)
    test, selection = _test_request(root, args, tree)
    claimed = False
    if args.build:
        anchor = args.state.parent / "main-events"
        # Never start a new suite if the original claim disappears during review.
        claimed = bool(getattr(args, "resume", None)) or os.path.lexists(anchor / event["event_id"])
        if not claimed:
            prior = events._prior_catalog(anchor, event)
            claimed = prior is not None and events._same_materials(root, args, event, prior[0])
    pair, reused = _obtain_gate(root, test, selection, claimed=claimed)
    events.evidence._same(events._request(args, event, bases), request, "build policy after regression")
    if getattr(args, "from_local_main", False):
        _checkout_main(root, args.commit)
    else:
        runner.suite._tree(root, args.commit, checkout=True)
    verified = argparse.Namespace(**vars(args), regression=pair)
    result = events.run(root, verified, expected_event_id=event["event_id"])
    return dict(result, regression="reused" if reused else "passed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    events.arguments(parser, regression=False)
    parser.add_argument("--test-root", type=Path)
    parser.add_argument("--include-tools", action="store_true", help="Use the locked Helm, Node and Nginx fixtures")
    parser.add_argument("--test-inputs", nargs=2, metavar=("FILE", "SHA256"),
                        help="Optional copy of the same pinned inputs in a separate test store")
    parser.add_argument("--test-catalog-chain", action="append", nargs=2, metavar=("FILE", "SHA256"),
                        help="Pinned test additions, required for a shared store")
    runner.regression_fixtures.panda_arguments(parser, required=False)
    parser.add_argument("--maniskill-wheel", type=Path)
    parser.add_argument("--test-peak-bytes", type=int)
    parser.add_argument("--test-cache-limit-bytes", type=int)
    args = parser.parse_args(argv)
    try:
        args.extend_catalog = single.offline.catalog_extensions(args, *args.inputs)
        events.main_release.validate(args)
        result = run(single.build.ROOT, args)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OSError, RuntimeError,
            subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return int(result["decision"] in {"hold", "deployment-review"})


if __name__ == "__main__":
    raise SystemExit(main())
