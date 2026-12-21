"""Build locked sdists only inside a disposable, read-only CPU worker."""

import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

INPUT = Path("/input")
BUILD = """
import importlib.metadata, json, sys
name, tools, target = sys.argv[1:]
sys.path.insert(0, "/input/backend")
if name == "toppra":
    sys.path.insert(0, "/input/toppra-tools")
if any(importlib.metadata.version(k) != v for k, v in json.loads(tools).items()):
    raise ValueError("Unexpected build tool version")
import setuptools.build_meta as backend
if name not in {"evdev", "toppra"}:
    backend = backend.__legacy__
settings = {}
if name == "evdev":
    headers = ":".join("/input/gcc/usr/include/linux/" + h for h in ("input.h", "input-event-codes.h", "uinput.h"))
    settings["--global-option"] = ["build_ecodes", "--evdev-headers=" + headers, "--reproducible"]
backend.build_wheel(target, config_settings=settings)
"""


def build(base, name, config, extract):
    row = config["sources"][name]
    source, wheels = base / "source", base / "wheels"
    wheels.mkdir(parents=True)
    extract(row, INPUT / row["filename"], source, config["source_limit"])
    flags = "--sysroot=/input/gcc -g0 -ffile-prefix-map=" + str(base) + "=."
    env = dict(PATH="/input/gcc/usr/bin:/usr/bin:/bin", LD_LIBRARY_PATH="/input/gcc/support",
               HOME=str(base), TMPDIR=str(base), TZ="UTC", LC_ALL="C.UTF-8", PIP_CONFIG_FILE=os.devnull,
               PIP_NO_INDEX="1", PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1",
               OPENBLAS_NUM_THREADS="1", SOURCE_DATE_EPOCH=str(config["source_date_epoch"]),
               CC="gcc-11", CXX="g++-11", CFLAGS=flags, CXXFLAGS=flags, LDFLAGS="--sysroot=/input/gcc")
    tools = config["backend"].copy()
    if name == "toppra":
        # Regenerate both Cython modules regardless of archive order and timestamp precision.
        env["CYTHON_FORCE_REGEN"] = "1"
        tools.update(config["toppra_tools"])
    subprocess.run([sys.executable, "-sSB", "-c", BUILD, name, json.dumps(tools), str(wheels)], cwd=source,
                   env=env, stdout=sys.stderr, check=True, timeout=75, umask=int(config["wheel_umask"], 8))
    wheel, = wheels.iterdir()
    if wheel.is_symlink() or not wheel.is_file() or wheel.name != row["wheel"]:
        raise ValueError("Unexpected wheel output for " + name)
    with wheel.open("rb") as stream:
        data = stream.read(config["wheel_limit"] + 1)
    if not 0 < len(data) <= config["wheel_limit"]:
        raise ValueError("Invalid wheel size")
    return base64.b64encode(data).decode("ascii")


def main():
    _, run, python, checksum = sys.argv
    if (run not in {"first", "repeat"} or not sys.flags.isolated or not sys.flags.no_site
            or python not in {"3.10", "3.11"} or sys.executable != "/usr/local/bin/python" + python
            or (os.getuid(), os.getgid()) != (1000, 1000) or set(os.listdir("/sys/class/net")) != {"lo"}
            or not all(os.statvfs(path).f_flag & os.ST_RDONLY for path in ("/", INPUT))
            or not os.statvfs("/tmp").f_flag & os.ST_NOEXEC
            or Path("/dev/dri").exists() or any(Path("/dev").glob("nvidia*"))):
        raise ValueError("Expected an isolated, unprivileged offline CPU worker")
    raw = (INPUT / "build.json").read_bytes()
    if sha256(raw).hexdigest() != checksum:
        raise ValueError("Changed worker settings")
    config = json.loads(raw)
    if platform.python_version() != config["python_versions"][python]:
        raise ValueError("Wrong CPython release")
    sys.path.insert(0, str(INPUT))
    from libero_wheel_worker import extract

    base = Path("/tmp") / run
    base.mkdir()
    names = sorted(name for name, row in config["sources"].items() if row["python"] == python)
    print(json.dumps({name: build(base / name, name, config, extract) for name in names}))


if __name__ == "__main__":
    main()
