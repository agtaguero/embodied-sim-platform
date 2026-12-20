"""Use the committed chart bytes for a local site event without checking out a branch."""

from hashlib import sha256
from pathlib import Path, PurePosixPath
import re

if __package__:
    from . import plan_image_updates as updates
else:
    import plan_image_updates as updates


CHART = "config/kubernetes/chart"


def _files(root, commit):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("An exact build commit is required for the chart")
    tree = updates.git(root, "ls-tree", "-r", "-z", commit + ":" + CHART)
    files = {}
    for item in tree.split(b"\0"):
        if not item:
            continue
        header, name = item.split(b"\t", 1)
        path = PurePosixPath(name.decode())
        mode, kind, oid = header.decode("ascii").split()
        if (mode not in {"100644", "100755"} or kind != "blob" or path.is_absolute() or ".." in path.parts
                or path.as_posix().encode() != name or not path.parts or path in files
                or not re.fullmatch(r"[a-f0-9]{40}", oid)):
            raise ValueError("Expected only ordinary source files in the committed Helm chart")
        files[path] = oid
    if (not {PurePosixPath("Chart.yaml"), PurePosixPath("values.yaml")} <= files.keys()
            or not any(name.parts[0] == "templates" and name.suffix in {".yaml", ".yml"} for name in files)):
        raise ValueError("Incomplete committed Helm chart")
    return sha256(tree).hexdigest(), files


def identity(root, commit, site):
    for consumer in site.get("releaseHelm", []):
        # An external chart can change independently. It needs its own verification in a manual release.
        path = Path(consumer["chart"])
        if path not in (Path(CHART), root / CHART):
            raise ValueError("The auxiliary Helm chart is not covered by the site build commit")
    return _files(root, commit)[0]


def snapshot(root, commit, expected, destination):
    """Write to a fresh child of the publisher's private scratch directory, never modify the worktree."""
    digest, files = _files(root, commit)
    if digest != expected or destination != destination.resolve():
        raise ValueError("The committed Helm tree or chart destination changed")
    destination.mkdir()
    for path, oid in files.items():
        output = destination / path
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as stream:
            stream.write(updates.git(root, "cat-file", "blob", oid))
    return destination


def consumer_site(site, chart):
    if not site.get("releaseHelm"):
        return site
    return dict(site, releaseHelm=[dict(item, chart=str(chart)) for item in site["releaseHelm"]])
