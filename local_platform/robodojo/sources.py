"""Read pinned Git blobs without running content filters or modifying sources."""
import hashlib
from pathlib import Path
import subprocess

from .contracts import digest, regular_bytes
from local_platform.native.environment import allowed_environment


def _git(source: Path, *args):
    return subprocess.check_output(["git", "-C", str(source), *args], text=True,
                                   stderr=subprocess.PIPE, timeout=60, env=allowed_environment()).strip()


def _selected_source(name, path):
    suffixes = {".py", ".yml", ".yaml", ".json", ".toml", ".kit", ".ini", ".cfg",
                ".xml", ".urdf", ".srdf", ".cu", ".cuh", ".cpp", ".h", ".hpp", ".cc", ".c"}
    if Path(path).suffix not in suffixes:
        return False
    if name == "XPolicyLab":
        return path.startswith("client_server/") or path in {
            "policy/Pi_05/deploy.py", "policy/Pi_05/deploy.yml", "policy/Pi_05/__init__.py",
            "policy/__init__.py", "__init__.py"}
    if name == "third_party/IsaacLab":
        return path.startswith(("source/isaaclab/", "source/isaaclab_tasks/", "apps/"))
    if name == "third_party/curobo":
        return path.startswith(("curobo/", "robot/")) or path in {"setup.py", "pyproject.toml"}
    return path.startswith(("env/", "env_cfg/", "task/", "utils/", "src/eval_client/"))


def _verify_source_files(checkout, name):
    """Read Git objects/index names only; never run LFS clean/smudge filters."""
    files = {}
    for record in _git(checkout, "ls-tree", "-rz", "HEAD").split("\0"):
        if not record:
            continue
        metadata, path = record.split("\t", 1)
        mode, kind, expected_blob = metadata.split()
        if kind != "blob" or not _selected_source(name, path):
            continue
        if mode not in {"100644", "100755"}:
            raise ValueError(f"Native import source must be a regular tracked file: {name}/{path}")
        data = regular_bytes(checkout / path)
        actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if actual != expected_blob:
            raise ValueError(f"Native source bytes differ from Git pin: {name}/{path}")
        files[path] = hashlib.sha256(data).hexdigest()
    if not files:
        raise ValueError(f"Fixed native source closure is empty: {name}")
    unexpected = _git(checkout, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    if any(_selected_source(name, p) for p in unexpected if p):
        raise ValueError(f"Untracked import/config sources in native closure: {name}")
    return {"file_count": len(files), "files_sha256": digest(files)}



def verify_sources(source):
    """Verify source closures and every catalog task without importing Isaac."""
    from .contracts import SPEC, SOURCE_REVISION, read_json, sealed

    source = Path(source).resolve(strict=True)
    manifest = read_json(SPEC / 'source.json')
    if manifest['revision'] != SOURCE_REVISION:
        raise ValueError('RoboDojo source pin changed')
    expected = {'.': SOURCE_REVISION, **{name: item['revision'] for name, item in manifest['submodules'].items()}}
    closures = {}
    for name, revision in expected.items():
        checkout = source / name
        if _git(checkout, 'rev-parse', 'HEAD') != revision:
            raise ValueError(f'Fixed source revision differs: {name}')
        closures[name] = _verify_source_files(checkout, name)
    for row in read_json(SPEC / 'tasks.json')['tasks']:
        for field in ('source', 'config'):
            actual = hashlib.sha256(regular_bytes(source / row[field + '_path'])).hexdigest()
            if actual != row[field + '_sha256']:
                raise ValueError(f'Native task {field} differs: {row["configuration_id"]}')
    # The official shell supplies Kit extensions, device selection and restart
    # semantics, so it is part of the admitted execution closure as well.
    shell = 'scripts/eval_policy.sh'
    data = regular_bytes(source / shell)
    blob = _git(source, 'rev-parse', 'HEAD:' + shell)
    if hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest() != blob:
        raise ValueError('Native evaluation shell differs from Git pin')
    return sealed({'source_path': str(source), 'revisions': expected, 'closures': closures,
                   'evaluation_shell_sha256': hashlib.sha256(data).hexdigest()})
