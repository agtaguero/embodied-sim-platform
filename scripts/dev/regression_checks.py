"""Shared container checks and pytest isolation for optional offline regression groups."""

import os
from pathlib import Path
import re
import subprocess
import sys

from . import local_regression as suite


PROJECT = Path("/project")
WORK = Path("/tmp/site")


def isolated(*inputs, initialized=False):
    status = Path("/proc/self/status").read_text()
    mounts = [line.split() for line in Path("/proc/mounts").read_text().splitlines()]
    if (not os.getuid() or os.getuid() != os.geteuid() or not os.getgid()
            or set(os.getgroups()) - {os.getgid()} or set(os.listdir("/sys/class/net")) != {"lo"}
            or not re.search(r"^CapEff:\s*0+$", status, re.MULTILINE)
            or not re.search(r"^NoNewPrivs:\s*1$", status, re.MULTILINE)
            or not any(row[1:3] == ["/tmp", "tmpfs"] for row in mounts)
            or any(not os.statvfs(p).f_flag & os.ST_RDONLY for p in ("/", PROJECT, *inputs, "/fixtures"))
            or Path("/var/run/docker.sock").exists() or Path.cwd() != PROJECT
            or (not initialized and any(Path("/results").iterdir()))):
        raise ValueError("Use the non-root, loopback-only offline test container with an empty results directory")


def environment():
    keep = ("PATH", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT",
            "SIM_PLATFORM_TEST_EVALUATOR_ROOT", "SIM_PLATFORM_TEST_PANDA_ASSETS")
    env = {k: os.environ[k] for k in keep}
    env.update(HOME=str(WORK), TMPDIR="/tmp", LC_ALL="C", TZ="UTC", LANG="C", KUBECONFIG=os.devnull,
               AWS_EC2_METADATA_DISABLED="true", OTEL_SDK_DISABLED="true",
               OTEL_TRACES_EXPORTER="none", OTEL_METRICS_EXPORTER="none",
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PIP_NO_INDEX="1", NPM_CONFIG_OFFLINE="true",
               PYTHONDONTWRITEBYTECODE="1", UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never")
    return env


def group(results, name, selection, extra, redact=()):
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
            raise ValueError("Oversized regression report")
        data = path.read_bytes()
        for token in redact:
            data = data.replace(token.encode(), b"[redacted]")
        with (results / f"{name}.{ext}").open("xb") as out:
            out.write(data)
    run.check_returncode()
    if suite._counts(results / (name + ".xml"))["skipped"]:
        raise ValueError(f"Skipped tests in {name}")


def initialize(results, commit, *inputs):
    isolated(*inputs)
    os.umask(0o077)
    env = environment()
    os.environ.clear()
    os.environ.update(env)
    tree = suite._tree(PROJECT, commit, checkout=True)
    WORK.mkdir()
    results.mkdir()
    os.chdir(WORK)
    return tree
