"""Download only the three official runtime archives, at an immutable revision."""
import json
import hashlib
import fcntl
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from zipfile import ZipFile

REVISION = "3dc3b798668feb99ac61cc9086d84cbcc3d79186"
ARCHIVES = {
    "embodiments.zip": (219847741, "85ffeff55a5066def5931224a85cfa3f8abaa1fbf779bd17789a7fb3f85bc789"),
    "objects.zip": (3737778549, "6aa56b3cf1e1064f7c809308144da36b00815f8b137fef2d7e4de856f8becf27"),
    "background_texture.zip": (10970687027, "54ede0fb5b783e0faa2bc98720d3affd6ca3bb9280b225b48c1aafaf31473070"),
}
MAX_DOWNLOAD_ATTEMPTS = 8
STALL_TIMEOUT_SECONDS = 180
RECONNECT_DELAY_SECONDS = 5


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sanitized_log(line):
    # aria2 diagnostics can include redirect URLs with temporary signatures.
    line = re.sub(r"(?:https?|ftp)://[^\s]+", "<redacted-url>", line, flags=re.IGNORECASE)
    line = re.sub(r"(?:proxy-authorization|authorization|set-cookie|cookie):.*",
                  "<redacted-header>", line, flags=re.IGNORECASE)
    line = re.sub(r"((?:X-Amz-[\w-]+|Signature|Policy|Key-Pair-Id|token)=)[^&\s]+",
                  r"\1<redacted>", line, flags=re.IGNORECASE)
    return line.strip()[:2048]


def _relay_diagnostics(stream, name):
    for line in stream:
        safe = sanitized_log(line)
        if safe:
            print(f"{name}: aria2: {safe}", flush=True)


def _stop_download(process, name):
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        print(f"{name}: graceful stop timed out; retaining the last autosaved resume file", flush=True)
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def _write_progress(archive):
    try:
        value = archive.stat()
        return value.st_mtime_ns, value.st_blocks * 512
    except FileNotFoundError:
        return 0, 0


def _download_attempt(command, archive, name, size):
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace", bufsize=1) as process:
        reader = threading.Thread(target=_relay_diagnostics, args=(process.stdout, name), daemon=True)
        reader.start()
        last = last_progress = time.monotonic()
        progress = _write_progress(archive)
        previous_bytes = progress[1]
        stalled = False
        try:
            while process.poll() is None:
                now = time.monotonic()
                current = _write_progress(archive)
                if current != progress:
                    last_progress, progress = now, current
                if now - last >= 30:
                    speed = max(0, current[1] - previous_bytes) / (now - last)
                    print(f"{name}: {current[1]}/{size} bytes allocated (unverified), {speed / 1e6:.2f} MB/s", flush=True)
                    last, previous_bytes = now, current[1]
                if now - last_progress >= STALL_TIMEOUT_SECONDS:
                    stalled = True
                    print(f"{name}: no archive writes for {STALL_TIMEOUT_SECONDS}s; saving resume state and reconnecting", flush=True)
                    _stop_download(process, name)
                    break
                time.sleep(1)
        finally:
            _stop_download(process, name)
            reader.join(timeout=5)
        return process.returncode, stalled


def download_archive(destination, name):
    size, checksum = ARCHIVES[name]
    archive = destination / name
    original = original_directory() / name
    if original != archive and original.is_file():
        if original.stat().st_size != size or sha256(original) != checksum:
            raise ValueError(f"Retained RoboTwin archive differs from the release: {original}")
        return original
    if archive.is_file() and archive.stat().st_size == size and sha256(archive) == checksum:
        return archive
    if not shutil.which("aria2c"):
        from scripts.setup.bootstrap_tools import download
        return download(f"https://huggingface.co/datasets/TianxingChen/RoboTwin2.0/resolve/{REVISION}/{name}", archive, checksum, size=size)
    old = list((destination / ".cache/huggingface/download").glob(f"*.{checksum}.incomplete"))
    if not archive.exists() and len(old) == 1:
        old[0].replace(archive)
    command = ["aria2c", "--no-conf=true", "--no-netrc=true", "--enable-rpc=false", "--continue=true",
        "--max-connection-per-server=16", "--split=16", "--min-split-size=4M", "--file-allocation=none",
        "--auto-file-renaming=false", "--allow-overwrite=false", "--check-integrity=true",
        f"--checksum=sha-256={checksum}", "--timeout=45", "--connect-timeout=20", "--max-tries=3",
        "--lowest-speed-limit=16K", "--retry-wait=5", "--auto-save-interval=10", "--summary-interval=0",
        "--quiet=false", "--console-log-level=warn", "--enable-color=false", "--show-console-readout=false",
        "--dir", str(destination), "--out", name,
        f"https://huggingface.co/datasets/TianxingChen/RoboTwin2.0/resolve/{REVISION}/{name}"]
    for attempt in range(1, MAX_DOWNLOAD_ATTEMPTS + 1):
        print(f"Downloading {name}: attempt {attempt}/{MAX_DOWNLOAD_ATTEMPTS}; {size} bytes; "
              f"16 connections; official SHA256 {checksum}", flush=True)
        code, stalled = _download_attempt(command, archive, name, size)
        if code == 0 and not stalled:
            break
        print(f"{name}: attempt {attempt} ended, exit={code}, stalled={stalled}; partial and resume control retained", flush=True)
        if attempt == MAX_DOWNLOAD_ATTEMPTS:
            raise RuntimeError(f"{name}: exhausted {MAX_DOWNLOAD_ATTEMPTS} download attempts; resumable partial retained")
        time.sleep(RECONNECT_DELAY_SECONDS)
    if archive.stat().st_size != size or sha256(archive) != checksum:
        raise ValueError(f"Asset archive does not match official size/SHA256: {name}")
    return archive


def install_archive(destination, name):
    # One writer per archive, including checksum verification and extraction.
    # Locks are released by the OS after exit; no stale-lock deletion is needed.
    with (destination / (name + ".install.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stamp = destination / (name + ".revision")
        if not (stamp.is_file() and stamp.read_text().strip() == REVISION and (destination / name[:-4]).is_dir()):
            archive = download_archive(destination, name)
            with ZipFile(archive) as zipped:
                for info in zipped.infolist():
                    target = (destination / info.filename).resolve()
                    if not target.is_relative_to(destination):
                        raise ValueError(f"Unsafe archive member: {info.filename}")
                zipped.extractall(destination)
            stamp.write_text(REVISION + "\n")
            print(f"{name}: official size/SHA256 verified, ZIP extracted, completion recorded", flush=True)
        if name == "embodiments.zip":
            # Native setup resolves checked-in asset templates to this checkout.
            subprocess.run([sys.executable, "scripts/update_embodiment_config_path.py"],
                           cwd=destination.parent, check=True)


def write_status(destination):
    completed = {name: (destination / (name + ".revision")).is_file()
                 and (destination / (name + ".revision")).read_text().strip() == REVISION
                 and (destination / name[:-4]).is_dir() for name in ARCHIVES}
    (destination / "runtime-assets.json").write_text(json.dumps({"repository": "TianxingChen/RoboTwin2.0",
        "revision": REVISION, "archives": ARCHIVES, "completed": completed}, indent=2) + "\n")


def original_directory():
    default = Path(__file__).resolve().parents[3] / ".cache/downloads/robotwin" / REVISION
    return Path(os.environ.get("SIM_PLATFORM_ROBOTWIN_ARCHIVE_DIR", default))


def download(destination, geometry_only=False):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    from download_metadata import download as download_metadata
    objects = original_directory() / "objects.zip"
    download_metadata(destination, objects if objects.is_file() else destination / "objects.zip")
    # Robot configuration is ready before either larger archive finishes.
    install_archive(destination, "embodiments.zip")
    write_status(destination)
    if geometry_only:
        return
    errors = []
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {executor.submit(install_archive, destination, name): name
                   for name in ("objects.zip", "background_texture.zip")}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                errors.append(f"{futures[future]}: {type(exc).__name__}: {exc}")
                print(errors[-1], flush=True)
            write_status(destination)
    if errors:
        raise RuntimeError("; ".join(errors))
    print("All RoboTwin runtime archives verified and installed.", flush=True)


if __name__ == "__main__":
    download(sys.argv[1], geometry_only="--geometry" in sys.argv[2:])
