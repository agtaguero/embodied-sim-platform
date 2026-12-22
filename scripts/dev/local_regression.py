"""Run the workstation's software suite at a clean commit and bind its private evidence."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

if __package__:
    from . import build_staged_image as single
else:
    import build_staged_image as single


SCHEMA = "sim-platform-local-regression.v1"
SELECTION = "not native and not gpu and not egl"
RECEIPT = "regression.json"
COLLECTION = "collection.json"


def _tree(root, commit, *, checkout=False):
    git = single.updates.git
    if not re.fullmatch("[0-9a-f]{40}", commit) or single.updates.revision(root, commit) != commit:
        raise ValueError("Expected an exact local commit for the regression")
    if checkout and (single.updates.revision(root, "HEAD") != commit
                     or git(root, "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("Regression needs the same clean checkout before and after the run")
    return git(root, "rev-parse", "--verify", commit + "^{tree}").decode().strip()


def _digest(path):
    if path.resolve() != path or not path.is_file() or not path.stat().st_size:
        raise ValueError("Expected a regular nonempty local test report")
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _counts(xml):
    # Only the single local pytest session is admissible, never a pasted summary or subset.
    try:
        (suite,) = ElementTree.parse(xml).getroot()
        count, skipped, failures, errors = (int(suite.attrib[k]) for k in ("tests", "skipped", "failures", "errors"))
    except (ElementTree.ParseError, KeyError, ValueError) as exc:
        raise ValueError("Invalid local pytest session") from exc
    cases = suite.findall("testcase")
    if (suite.tag != "testsuite" or count != len(cases) or failures or errors or not 0 <= skipped < count
            or sum(case.find("skipped") is not None for case in cases) != skipped
            or any(case.find("failure") is not None or case.find("error") is not None for case in cases)):
        raise ValueError("Expected a complete software regression with passing tests and no failures")
    return {"passed": count - skipped, "skipped": skipped}


def _evidence(directory, commit, tree):
    names = ("pytest.log", "pytest.xml")
    if os.path.lexists(directory / COLLECTION):
        names += (COLLECTION,)
    reports = {name: _digest(directory / name) for name in names}
    return dict(schema=SCHEMA, source_commit=commit, source_tree=tree, selection=SELECTION,
                reports=reports, **_counts(directory / "pytest.xml"))


def verify(root, commit, path, checksum):
    """The local runner must transmit the receipt pin separately. A hash is not a signature."""
    path = Path(path)
    record = single.pinned(path, checksum)
    if (path.name != RECEIPT or single.release.fingerprint(record) != single.release.fingerprint(
            _evidence(path.parent, commit, _tree(root, commit)))):
        raise ValueError("Regression differs from the target commit or test reports")
    return record


def encode(payload):
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()


def run(root, commit, directory, *, reports_only=False):
    tree = _tree(root, commit, checkout=True)
    if directory.resolve() != directory or directory.is_relative_to(root) or not directory.parent.is_dir():
        raise ValueError("Choose a new absolute directory outside the checkout for private evidence")
    directory.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="sim-reg-") as temporary:
        work = Path(temporary)
        # Only forward explicit software fixtures. Other SIM_PLATFORM_TEST_* settings can open live stores.
        keep = ("HOME", "PATH", "LANG", "LC_ALL", "TZ", "TMPDIR", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                "SIM_PLATFORM_TEST_PANDA_ASSETS", "SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT",
                "SIM_PLATFORM_TEST_EVALUATOR_ROOT", "SIM_PLATFORM_TEST_NGINX", "SIM_PLATFORM_TEST_NGINX_IMAGE")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        # Chart tests render locally, even when the developer has a real kubeconfig and plugins.
        helm = work / "helm"
        (helm / "plugins").mkdir(parents=True)
        (helm / "empty.yaml").write_text("[]\n")
        env.update(KUBECONFIG=os.devnull, HELM_DRIVER="memory", HELM_MEMORY_DRIVER_DATA=str(helm / "empty.yaml"),
                   HELM_PLUGINS=str(helm / "plugins"), HELM_CONFIG_HOME=str(helm / "config"),
                   HELM_DATA_HOME=str(helm / "data"), HELM_CACHE_HOME=str(helm / "cache"))
        if env.get("SIM_PLATFORM_TEST_NGINX_IMAGE"):
            # A saved Docker context may point elsewhere. Use a fresh client directory
            # and only the default local socket or one explicitly selected on this host.
            endpoint = os.environ.get("DOCKER_HOST")
            if endpoint:
                if not re.fullmatch(r"unix:///[^\s?#]+", endpoint):
                    raise ValueError("The Nginx image test requires a local Docker socket")
                env["DOCKER_HOST"] = endpoint
            client = work / "docker"
            client.mkdir()
            env["DOCKER_CONFIG"] = str(client)
        env.update(SIM_PLATFORM_DATA=str(work / "data"), SIM_PLATFORM_RUNTIME_HOME=str(work / "runtime"),
                   PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never",
                   NPM_CONFIG_OFFLINE="true", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
        args = [sys.executable, "-B", "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "-m", SELECTION,
                "tests", "--basetemp", str(work / "tests"), "--junitxml", str(directory / "pytest.xml")]
        if reports_only:
            args.extend(["-p", "scripts.dev.regression_collection",
                         "--regression-collection", str(directory / COLLECTION)])
        with (directory / "pytest.log").open("xb") as log:
            subprocess.run(args, cwd=root, env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
            os.fsync(log.fileno())
    payload = _evidence(directory, commit, tree)
    if reports_only and COLLECTION not in payload["reports"]:
        raise ValueError("Missing offline pytest collection")
    _tree(root, commit, checkout=True)
    raw = encode(payload)
    if not reports_only:
        single._write_new(directory / RECEIPT, raw)
    return dict(payload, receipt_sha256=sha256(raw).hexdigest())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--reports-only", action="store_true",
                        help="Leave the gate receipt to the caller after test image retirement")
    args = parser.parse_args(argv)
    try:
        result = run(single.build.ROOT, args.commit, args.output, reports_only=args.reports_only)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
