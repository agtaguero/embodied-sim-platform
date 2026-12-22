"""Container entry point for the three CPU-only role checks. Stdout carries only pytest XML."""

from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys


PLATFORM = "/app/.venv/bin/python"
LIBERO = "/app/.runtimes/envs/libero/bin/python"
READER = "/app/.runtimes/envs/lerobot-export/bin/python"
EXPORT = "tests/generation/test_generation_lerobot.py::"
VALIDATION = "tests/generation/test_generation_native_validation.py::"
METRIC = "tests/native_execution/test_libero_metric_reference.py::"
TESTS = {
    "worker-lerobot-export": (
        EXPORT + "test_cpu_worker_uses_pinned_writer_and_reader",
        EXPORT + "test_export_capabilities_load_official_reader_in_target_runtime",
        EXPORT + "test_official_export_keeps_successful_partial_dataset_and_quantity_shortfall",
        EXPORT + "test_official_multi_episode_tasks_precision_and_irregular_time",
        EXPORT + "test_official_v3_export_reads_all_frames_and_preserves_native_contract[False]",
        EXPORT + "test_official_v3_export_reads_all_frames_and_preserves_native_contract[True]",
        VALIDATION + "test_native_job_official_readback_admits_current_catalog_and_preserves_outcome[False]",
        VALIDATION + "test_native_job_official_readback_admits_current_catalog_and_preserves_outcome[True]",
        VALIDATION + "test_published_evidence_survives_a_different_release_without_granting_it_access",
    ),
    "bench-libero": (
        METRIC + "test_original_parallel_batches_keep_extra_lanes_and_native_done_rules[False]",
        METRIC + "test_original_parallel_batches_keep_extra_lanes_and_native_done_rules[True]",
    ),
    "gen-maniskill": (
        "tests/generation/test_generation_source_replay_layouts.py::"
        "test_pinned_upstream_flatten_wrapper_preserves_all_16_commands",
    ),
}
TEST_FILES = ("tests", "pytest.ini", ".sim-platform-root")
LOCK = Path("/kit/requirements.txt")
REPORT = Path("/tmp/pytest.xml")


def _isolated():
    status = Path("/proc/self/status").read_text()
    mounts = [line.split() for line in Path("/proc/mounts").read_text().splitlines()]
    paths = ("/", "/app", "/app/.venv", "/app/.runtimes", "/app/config", "/app/local_platform",
             "/runner.py", "/kit", *TEST_FILES)
    if (not __debug__ or Path.cwd() != Path("/app") or not os.getuid() or not os.getgid()
            or os.getuid() != os.geteuid() or set(os.getgroups()) - {os.getgid()}
            or not re.search(r"^CapEff:\s*0+$", status, re.MULTILINE)
            or not re.search(r"^NoNewPrivs:\s*1$", status, re.MULTILINE)
            or set(os.listdir("/sys/class/net")) != {"lo"} or Path("/var/run/docker.sock").exists()
            or any(Path("/dev").glob("nvidia*")) or os.getenv("CUDA_VISIBLE_DEVICES")
            or not any(row[1:3] == ["/tmp", "tmpfs"] for row in mounts)
            or any(not os.statvfs(path).f_flag & os.ST_RDONLY for path in paths)):
        raise ValueError("Expected an isolated, non-root CPU container with read-only role and test inputs")
    os.umask(0o077)


def run(role, cpus, lock_sha256):
    tests = TESTS[role]
    _isolated()
    if sha256(LOCK.read_bytes()).hexdigest() != lock_sha256:
        raise ValueError("Unexpected pytest lock")
    env = dict(PATH="/app/.venv/bin:/usr/local/bin:/usr/bin:/bin", HOME="/tmp", TMPDIR="/tmp",
               XDG_CACHE_HOME="/tmp/cache", XDG_CONFIG_HOME="/tmp/config", MPLCONFIGDIR="/tmp/mpl",
               SIM_PLATFORM_RUNTIME_ROOT="/app", SIM_PLATFORM_RUNTIME_HOME="/tmp/runtime",
               SIM_PLATFORM_DATA="/tmp/data",
               SIM_PLATFORM_CPU_THREADS=cpus, SIM_PLATFORM_CPU_SLOTS=cpus, OMP_NUM_THREADS=cpus, MKL_NUM_THREADS=cpus,
               OPENBLAS_NUM_THREADS="1", NVIDIA_VISIBLE_DEVICES="void", CUDA_VISIBLE_DEVICES="",
               PYTHONPATH="/app", PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PIP_NO_INDEX="1",
               GIT_ALLOW_PROTOCOL="file", GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")

    def execute(*command):
        subprocess.run(command, check=True, env=env, stdout=sys.stderr)

    execute(PLATFORM, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
            "--no-index", "--no-cache-dir", "--no-deps", "--no-compile", "--only-binary=:all:", "--require-hashes",
            "--target=/tmp/testlib", "--find-links=/kit", "-r", str(LOCK))
    if role == "worker-lerobot-export":
        execute(READER, "-B", "-m", "local_platform.generation.lerobot_export", "--check-runtime")
    env["PYTHONPATH"] = "/tmp/testlib:/app"
    python, options = (LIBERO, ["--noconftest"]) if role == "bench-libero" else (PLATFORM, [])
    execute(python, "-B", "-m", "pytest", "-q", "-rs", "--tb=short", "-p", "no:cacheprovider", "-m", "native",
            "--basetemp=/tmp/tests", "--junitxml=" + str(REPORT), *options, *tests)
    if REPORT.resolve() != REPORT or not REPORT.is_file() or REPORT.stat().st_size > 2**20:
        raise ValueError("Invalid or oversized pytest report")
    sys.stdout.buffer.write(REPORT.read_bytes())


if __name__ == "__main__":
    run(*sys.argv[1:])
