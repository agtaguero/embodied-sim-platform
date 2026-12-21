"""Inside the disposable CPython worker, build only the three selected LIBERO sdists."""

import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile


INPUT = Path("/input")
# Use a fresh interpreter, without site packages, for every upstream setup.py.
BUILD = """
import importlib.metadata, json, sys
sys.path.insert(0, "/input/backend")
import setuptools.build_meta as backend
if any(importlib.metadata.version(k) != v for k, v in json.loads(sys.argv[1]).items()):
    raise ValueError("Wrong wheel backend")
backend.__legacy__.build_wheel(sys.argv[2])
"""


def extract(pin, source, target, limit):
    if sha256(source.read_bytes()).hexdigest() != pin["sha256"]:
        raise ValueError("Changed source archive")
    prefix = pin["filename"].removesuffix(".tar.gz") + "/"
    with tarfile.open(source, "r:gz") as archive:
        for member in archive:
            if member.isdir():
                continue
            key = member.name.removeprefix(prefix)
            relative = Path(key)
            limit -= member.size
            if (not member.name.startswith(prefix) or not member.isfile() or member.sparse is not None
                    or not relative.parts or relative.is_absolute() or ".." in relative.parts
                    or relative.as_posix() != key or member.size < 0 or limit < 0):
                raise ValueError("Unexpected source archive member")
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as stream, path.open("xb") as out:
                out.write(stream.read())
            if member.mode & 0o111:
                path.chmod(0o755)


def build(base, name, config):
    row = config["sources"][name]
    source, wheels = base / "source", base / "wheels"
    wheels.mkdir(parents=True)
    extract(row, INPUT / row["filename"], source, config["wheel_limit"])
    flags = "--sysroot=/input/gcc -ffile-prefix-map=" + str(base) + "=."
    env = dict(PATH="/input/bin:/input/backend/cmake/data/bin:/input/gcc/usr/bin:/usr/bin:/bin",
               LD_LIBRARY_PATH="/input/gcc/support", HOME=str(base), TMPDIR=str(base), TZ="UTC", LC_ALL="C.UTF-8",
               PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1", PYTHONHASHSEED="0",
               SOURCE_DATE_EPOCH=str(config["source_date_epoch"]), CMAKE_POLICY_VERSION_MINIMUM="3.5",
               CC="gcc-11", CXX="g++-11", CFLAGS=flags, CXXFLAGS=flags, LDFLAGS="--sysroot=/input/gcc")
    subprocess.run([sys.executable, "-sSB", "-c", BUILD, json.dumps(config["backend"]), str(wheels)],
                   cwd=source, env=env, stdout=sys.stderr, check=True, timeout=55, umask=int(config["wheel_umask"], 8))
    wheel, = wheels.iterdir()
    if wheel.is_symlink() or not wheel.is_file() or wheel.name != row["wheel"]:
        raise ValueError("Unexpected source build output")
    with wheel.open("rb") as stream:
        data = stream.read(config["wheel_limit"] + 1)
    if not 0 < len(data) <= config["wheel_limit"]:
        raise ValueError("Invalid wheel size")
    return base64.b64encode(data).decode("ascii")


def main():
    _, run, checksum = sys.argv
    if (run not in ("first", "repeat") or not sys.flags.isolated or not sys.flags.no_site
            or sys.executable != "/usr/local/bin/python3.10" or platform.python_version() != "3.10.12"
            or (os.getuid(), os.getgid()) != (1000, 1000) or set(os.listdir("/sys/class/net")) != {"lo"}
            or not all(os.statvfs(path).f_flag & os.ST_RDONLY for path in ("/", INPUT))
            or Path("/dev/dri").exists() or any(Path("/dev").glob("nvidia*"))):
        raise ValueError("Expected the offline, read-only, unprivileged CPU build container")
    raw = (INPUT / "build.json").read_bytes()
    if sha256(raw).hexdigest() != checksum:
        raise ValueError("Changed build settings")
    config = json.loads(raw)
    base = Path("/tmp") / run
    base.mkdir()
    print(json.dumps({k: build(base / k, k, config) for k in sorted(config["sources"])}))


if __name__ == "__main__":
    main()
