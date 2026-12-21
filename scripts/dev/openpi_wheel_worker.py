"""Build only the pinned LeRobot wheel inside the isolated CPython worker."""

from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import sys
from zipfile import ZipFile


def main(python, content, backend, filename):
    if platform.python_version() != python or os.geteuid() == 0 or not sys.flags.isolated:
        raise ValueError("Use the pinned isolated Python as an unprivileged user")
    project = Path("/tmp/project")
    shutil.copytree("/input/project", project)
    rows = []
    for path in sorted(project.rglob("*"), key=lambda p: p.as_posix()):
        if path.is_file():
            data = path.read_bytes()
            rows.append(dict(path=path.relative_to(project).as_posix(), size=len(data), sha256=sha256(data).hexdigest()))
    wheel = Path("/input/backend.whl")
    if (sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != content
            or sha256(wheel.read_bytes()).hexdigest() != backend):
        raise ValueError("Changed worker inputs")
    with ZipFile(wheel) as archive:
        archive.extractall("/tmp/backend")
    sys.path.insert(0, "/tmp/backend")
    os.chdir(project)
    from poetry.core.masonry.api import build_wheel

    if build_wheel("/tmp") != filename:
        raise ValueError("Unexpected LeRobot wheel name")
    sys.stdout.buffer.write((Path("/tmp") / filename).read_bytes())


if __name__ == "__main__":
    main(*sys.argv[1:])
