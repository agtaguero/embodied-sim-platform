"""Run one supplemental native fixture group in an existing offline image. No build, gate or publication."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

from . import build_staged_image as single, local_image_store, local_regression as suite
from . import regression_materials, regression_roles_runner as runner, regression_source, run_candidate_tool


WHEELS = {"exceptiongroup", "iniconfig", "packaging", "pluggy", "pygments", "pytest", "tomli", "typing-extensions"}
RUNNER = "scripts/dev/regression_roles_runner.py"


def _kit(root, commit, directory, store):
    """Resolve only pytest and its portable dependencies from the committed development locks."""
    def read(name):
        return single.updates.git(root, "cat-file", "blob", commit + ":" + name)

    selected = {}
    for spec, hashes, _ in regression_materials.wheel_constraints(read, store.wheels):
        name, version = spec.split("==")
        if name in WHEELS:
            selected[name.replace("-", "_")] = version, hashes
    if len(selected) != len(WHEELS):
        raise ValueError("Incomplete pytest dependencies in project locks")
    # The shared reader bounds each blob and verifies py3-none-any in its WHEEL metadata.
    directory.mkdir()
    files = run_candidate_tool.prepare(store, directory, selected)
    wheels = {path.name: store.wheels[path.name] for path in files.values()}
    raw = single.build.group_lock(f"{name.replace('_', '-')}=={selected[name][0]} --hash=sha256:{wheels[path.name]}"
                                  for name, path in files.items())
    single._write_new(directory / "requirements.txt", raw)
    return dict(wheels=wheels, lock_sha256=sha256(raw).hexdigest())


def _catalog(args, extensions):
    # A separate test transfer may contain extra batches. Never use its extensions for the image.
    path, pin = args.test_inputs or args.inputs
    if pin != args.inputs[1]:
        raise ValueError("Both transfers must start at the same pinned inputs")
    if args.test_catalog_chain:
        chain = argparse.Namespace(catalog_chain=args.test_catalog_chain)
        extensions = single.offline.catalog_extensions(chain, path, pin)
    elif args.test_inputs:
        extensions = []
    inputs, store = single.offline.open_inputs(Path(path), pin)
    _, store, chain = single.offline.extended_catalog(store.root / inputs["material_catalog"], store, extensions)
    return store, chain


def _image(root, args, stage):
    receipt = single.pinned(*args.existing)
    local_image_store.validate_identity(receipt)
    tag = single.expected_tag(root, stage)
    identity = single.verify_result(root, stage, receipt, single.inventory.snapshot(),
                                    argparse.Namespace(cache_check=None), tag)
    return dict(local_id=identity, local_tag=tag)


def _client(directory):
    # Do not let Docker copy operator proxy credentials from its client configuration.
    endpoint = os.environ.get("DOCKER_HOST")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        endpoint, = single.inventory.docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not re.fullmatch(r"unix:///[^\s?#]+", endpoint):
        raise ValueError("Select a local Docker socket")
    directory.mkdir()
    return dict(PATH=os.environ["PATH"], HOME=str(directory), DOCKER_CONFIG=str(directory), DOCKER_HOST=endpoint)


def _command(work, args, identity, lock):
    memory = str(args.memory_mib) + "m"
    command = ["docker", "run", "--rm", "--init", "--pull=never", "--network=none", "--read-only", "--no-healthcheck",
               "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
               "--cpus", str(args.cpus), "--memory", memory, "--memory-swap", memory, "--pids-limit=512",
               "--tmpfs", f"/tmp:rw,exec,nosuid,nodev,size={args.memory_mib * 512}k", "--shm-size=512m",
               "--log-driver=none", "--workdir=/app", "--env", "CUDA_VISIBLE_DEVICES=",
               "--env", "NVIDIA_VISIBLE_DEVICES=void",
               "--cidfile", str(work / "cid")]
    source = work / "source"
    mounts = [(work / "kit", "/kit"), (source / RUNNER, "/runner.py")]
    mounts.extend((source / name, "/app/" + name) for name in runner.TEST_FILES)
    for path, target in mounts:
        command.extend(["--mount", f"type=bind,src={path},dst={target},readonly"])
    return [*command, "--entrypoint=/usr/bin/timeout", identity, "--kill-after=30s", str(args.timeout_seconds),
            runner.PLATFORM, "-I", "-B", "/runner.py", args.role, str(args.cpus), lock]


def _execute(work, args, image, lock, engine_fd):
    env = _client(work / "client")
    command = _command(work, args, image["local_id"], lock)
    # Only the host can write results. The command inside Docker is timed even if the client disconnects.
    with (args.output / "pytest.xml").open("xb") as xml, (args.output / "pytest.log").open("xb") as log:
        print(f"Running {args.role} fixture checks. Follow {log.name}", file=sys.stderr, flush=True)
        subprocess.run(command, check=True, stdin=subprocess.DEVNULL, stdout=xml, stderr=log, env=env,
                       timeout=args.timeout_seconds + 90, pass_fds=(engine_fd,))
    cid = (work / "cid").read_text().strip()
    if (not re.fullmatch("[0-9a-f]{64}", cid)
            or single.inventory.docker("container", "ls", "-aq", "--no-trunc", "--filter", "id=" + cid)):
        raise ValueError("Could not confirm removal of the role test container")


def _reports(output, role):
    # Inspect exactly the bytes whose digest will be recorded.
    xml = single._read(output / "pytest.xml")
    if len(xml) > 2**20:
        raise ValueError("Oversized role test report")
    counts = suite._counts(BytesIO(xml))
    root = ElementTree.fromstring(xml)
    found = [(case.get("classname", ""), case.get("name", "")) for case in root.iter("testcase")]
    tests = runner.TESTS[role]
    expected = [(path.removesuffix(".py").replace("/", "."), name) for path, name in
                (node.split("::") for node in tests)]
    if (root.tag != "testsuites" or counts != {"passed": len(tests), "skipped": 0}
            or sorted(found) != sorted(expected)):
        raise ValueError(f"Missing, skipped, duplicate or unrelated role tests in {output / 'pytest.xml'}")
    reports = {"pytest.xml": sha256(xml).hexdigest(), "pytest.log": suite._digest(output / "pytest.log")}
    return dict(reports=reports, nodeids=list(tests), **counts)


def run_locked(root, args, *, engine_fd):
    """Reuse the build slot held by single.serial while admitting and checking one immutable image."""
    output = args.output
    if (not os.getuid() or not os.getgid() or not 1 <= args.cpus <= 8 or not 1 <= args.memory_mib <= 16384
            or not 1 <= args.timeout_seconds <= 5400):
        raise ValueError("Use a non-root user, 1-8 CPUs, 1-16384 MiB and 1-5400 seconds")
    if any(single.inventory.pending_receipt(path) for path, _ in (args.staged, args.existing)):
        raise ValueError("Pending build receipts cannot run role checks")
    tree = suite._tree(root, args.commit, checkout=True)
    stage = single.pinned(*args.staged)
    if args.role not in runner.TESTS or stage["role"] != args.role or stage["source_commit"] != args.commit:
        raise ValueError("Wrong staged role or source commit")
    extensions = single.offline.catalog_extensions(args, *args.inputs)
    _, build_root, _ = single.inspect_stage(root, stage, args.inputs, extensions)
    store, chain = _catalog(args, extensions)
    common = single.updates.git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
    if (output != output.resolve() or output.exists() or not output.parent.is_dir()
            or any(c in str(output) for c in ',\r\n"')
            or any(output.is_relative_to(p) for p in (root.resolve(), common, build_root, store.root))):
        raise ValueError("Choose a new absolute private output outside Git, the project and both material stores")
    with single.engine_lock(engine_fd) as fd:
        image = _image(root, args, stage)
        output.mkdir(mode=0o700)
        with tempfile.TemporaryDirectory(dir=output) as temporary:
            work = Path(temporary)
            source = regression_source.prepare(root, args.commit, work / "source")
            script = suite._digest(work / "source" / RUNNER)
            if source["tree"] != tree or script != suite._digest(Path(runner.__file__)):
                raise ValueError("Test sources or runner differ from the requested commit")
            kit = _kit(root, args.commit, work / "kit", store)
            _execute(work, args, image, kit["lock_sha256"], fd)
        if (suite._tree(root, args.commit, checkout=True) != tree
                or _image(root, args, single.pinned(*args.staged)) != image):
            raise ValueError("Source checkout or image changed during role verification")
    outcome = dict(schema="sim-platform-role-checks.v1", role=args.role, source_commit=args.commit, source_tree=tree,
                   inputs_sha256=args.inputs[1], staged_sha256=args.staged[1], local_receipt_sha256=args.existing[1],
                   catalog_sha256=stage["material_catalog"]["sha256"], test_catalog_chain=chain, runner_sha256=script,
                   test_network="none", run_limits=dict(cpus=args.cpus, memory_mib=args.memory_mib,
                                                        timeout_seconds=args.timeout_seconds),
                   qualified=False, published=False, deployed=False, **image, **kit, **_reports(output, args.role))
    raw = suite.encode(outcome)
    single._write_new(output / "role-checks.json", raw)
    return dict(outcome, role_checks_sha256=sha256(raw).hexdigest())


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True, help="Full commit ID of the clean checkout")
    parser.add_argument("--role", choices=runner.TESTS, required=True, action="append")
    for name, label in (("inputs", "Offline inputs.json"), ("staged", "Role staging receipt"),
                        ("existing", "Ordinary local build receipt")):
        parser.add_argument("--" + name, required=True, nargs=2, metavar=("FILE", "SHA256"), help=label)
    single.offline.catalog_arguments(parser)
    parser.add_argument("--test-inputs", nargs=2, metavar=("FILE", "SHA256"),
                        help="Optional second copy of the pinned inputs in a separate test store")
    parser.add_argument("--test-catalog-chain", action="append", nargs=2, metavar=("FILE", "SHA256"),
                        help="Separate pinned test catalog chain for the eight pytest wheels")
    parser.add_argument("--output", type=Path, required=True, help="New private directory outside project and stores")
    parser.add_argument("--cpus", type=int, default=4)
    parser.add_argument("--memory-mib", type=int, default=12288)
    parser.add_argument("--timeout-seconds", type=int, default=1200)
    args = parser.parse_args(argv)
    if len(args.role) != 1:
        parser.error("Select exactly one role per run")
    args.role, = args.role
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        with single.serial(args.output.parent) as fd:
            result = run_locked(single.build.ROOT, args, engine_fd=fd)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print("Role regression failed:", exc, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
