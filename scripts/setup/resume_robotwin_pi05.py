#!/usr/bin/env python3
"""Bounded recovery of the pinned RoboTwin Pi05 archive, never model admission.

The default is a read-only coverage inspection (apart from the coordination lock).
Use --execute only after the previous downloader has stopped. Sparse file size
and allocated blocks are never treated as download progress. The original .aria2
file is kept unchanged; durable progress goes to <archive>.resume.json.

aria2 format: https://aria2.github.io/manual/en/html/technical-notes.html
MSB-first bits (bitfield::test):
https://github.com/aria2/aria2/blob/release-1.37.0/src/bitfield.h#L64-L71
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time


MIB = 1024 * 1024
SCHEMA = "robotwin-pi05-archive-resume.v1"


@dataclass(frozen=True)
class TransferSpec:
    """Internal injection point for explicitly synthetic small-fixture tests."""

    url: str
    size: int
    sha256: str


OFFICIAL = TransferSpec(
    "https://huggingface.co/datasets/TianxingChen/RoboTwin2.0/resolve/"
    "a967b852afa21a9cbf19a198f7e653109042e87c/cotrain_ckpt/Pi_05/"
    "RoboTwin-lerobot_v30-aloha_agilex-joint-0.tar.gz",
    12443100901,
    "957b07d4319746c70ed5173c2b0ae11b96872410d139931de603d9b4c974ee1c",
)


class ResumeError(RuntimeError):
    pass


class TransportError(ResumeError):
    pass


class BudgetExhausted(ResumeError):
    pass


@dataclass(frozen=True)
class Limits:
    segment_bytes: int = 8 * MIB
    max_seconds: float = 3600
    request_seconds: float = 120
    max_attempts: int = 3
    max_requests: int = 4096  # Range attempts including retries; <= 6 origin HTTP hops each.
    max_bytes: int = 16 * 1024 * MIB
    concurrency: int = 4

    def validate(self):
        for name, ceiling in (("segment_bytes", 16 * MIB), ("max_attempts", 5),
                              ("max_requests", 10000), ("max_bytes", 64 * 1024 * MIB),
                              ("concurrency", 4)):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ResumeError(f"invalid {name}: must be in 1..{ceiling}")
        for name, ceiling in (("max_seconds", 7200), ("request_seconds", 300)):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0 < value <= ceiling:
                raise ResumeError(f"invalid {name}")


@dataclass(frozen=True)
class Control:
    piece_length: int
    completed: tuple[int, ...]
    inflight_count: int
    sha256: str


def bitmap_indices(data: bytes, count: int) -> tuple[int, ...]:
    if len(data) != (count + 7) // 8:
        raise ResumeError("invalid bitfield length")
    if count % 8 and data[-1] & ((1 << (8 - count % 8)) - 1):
        raise ResumeError("nonzero bitfield padding")
    return tuple(index for index in range(count) if data[index // 8] & (128 >> (index % 8)))


def parse_control(data: bytes, expected_size: int) -> Control:
    if len(data) > 16 * MIB:
        raise ResumeError("oversized aria2 control")
    cursor = 0

    def take(length):
        nonlocal cursor
        if cursor + length > len(data):
            raise ResumeError("truncated aria2 control")
        result = data[cursor:cursor + length]
        cursor += length
        return result

    def integer(fmt):
        return struct.unpack(">" + fmt, take(struct.calcsize(">" + fmt)))[0]

    version, extension, info_length = integer("H"), integer("I"), integer("I")
    if (version, extension, info_length) != (1, 0, 0):
        raise ResumeError("only version 1, extension-free HTTP aria2 controls are supported")
    piece_length, total, uploaded = integer("I"), integer("Q"), integer("Q")
    if total != expected_size or uploaded != 0 or not 0 < piece_length <= 64 * MIB:
        raise ResumeError("unexpected aria2 size, piece length or uploaded bytes")
    count = (total + piece_length - 1) // piece_length
    if not 0 < count <= 1000000:
        raise ResumeError("invalid aria2 piece count")
    completed = bitmap_indices(take(integer("I")), count)
    completed_set = set(completed)
    inflight_count = integer("I")
    if inflight_count > count:
        raise ResumeError("invalid inflight count")
    seen = set()
    for _ in range(inflight_count):
        index, length, bit_length = integer("I"), integer("I"), integer("I")
        if index >= count or index in seen or index in completed_set:
            raise ResumeError("invalid or duplicate inflight index")
        if length != min(piece_length, total - index * piece_length):
            raise ResumeError("invalid inflight length")
        if not bitmap_indices(take(bit_length), (length + 16383) // 16384):
            raise ResumeError("empty inflight bitfield")
        seen.add(index)
    if cursor != len(data):
        raise ResumeError("trailing aria2 control bytes")
    return Control(piece_length, completed, inflight_count, hashlib.sha256(data).hexdigest())


def safe_path(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for item in (*reversed(path.parents), path):
        try:
            mode = item.lstat().st_mode
        except FileNotFoundError:
            if item != path:
                raise ResumeError(f"missing parent: {item}")
            continue
        if stat.S_ISLNK(mode):
            raise ResumeError(f"symlink is not allowed: {item}")
        if item != path and not stat.S_ISDIR(mode):
            raise ResumeError(f"non-directory parent: {item}")
    return path


def open_regular(path: Path, flags: int):
    path = safe_path(path)
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise ResumeError(f"expected single-link regular file: {path}")
    return fd


def read_regular(path: Path, cap: int) -> bytes:
    fd = open_regular(path, os.O_RDONLY)
    try:
        before = os.fstat(fd)
        if before.st_size > cap:
            raise ResumeError(f"oversized metadata: {path}")
        result = os.read(fd, cap + 1)
        if len(result) != before.st_size or fingerprint(os.fstat(fd)) != fingerprint(before):
            raise ResumeError(f"metadata changed while reading: {path}")
        return result
    finally:
        os.close(fd)


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def archive_lock(archive: Path):
    fd = open_regular(Path(str(archive) + ".lock"), os.O_RDWR | os.O_CREAT)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ResumeError("archive lock is held by another process") from exc
        yield
    finally:
        os.close(fd)


def atomic_ledger(path: Path, value: dict):
    """Only called after fsync(archive); rename plus parent fsync is the receipt."""
    safe_path(path)
    if path.exists():
        fd = open_regular(path, os.O_RDONLY)
        os.close(fd)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, sort_keys=True, separators=(",", ":"), allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sha_range(fd: int, offset: int, length: int, check=lambda: None) -> str:
    digest = hashlib.sha256()
    while length:
        check()
        data = os.pread(fd, min(MIB, length), offset)
        if not data:
            raise ResumeError("archive ends inside a recorded completed range")
        digest.update(data)
        offset += len(data)
        length -= len(data)
    return digest.hexdigest()


def verify_response(headers: bytes, body: bytes, start: int, end: int, total: int):
    if len(headers) > 128 * 1024:
        raise ResumeError("oversized HTTP headers")
    blocks = headers.replace(b"\r\n", b"\n").strip().split(b"\n\n")
    final = blocks[-1].split(b"\n")
    if re.fullmatch(rb"HTTP/(?:1\.[01]|2|3) (?:429|500|502|503|504)(?: .*|)", final[0]):
        raise TransportError("retryable HTTP service response")
    if not re.fullmatch(rb"HTTP/(?:1\.[01]|2|3) 206(?: .*|)", final[0]):
        raise ResumeError("range response must be HTTP 206")
    fields = {}
    for line in final[1:]:
        if b":" not in line or line[:1] in (b" ", b"\t"):
            raise ResumeError("malformed HTTP header")
        key, value = line.split(b":", 1)
        key, value = key.lower(), value.strip()
        if key in fields and key in {b"content-range", b"content-length", b"content-encoding"}:
            raise ResumeError("duplicate range/length/encoding header")
        fields[key] = value
    expected = f"bytes {start}-{end}/{total}".encode()
    if fields.get(b"content-range") != expected:
        raise ResumeError("incorrect Content-Range")
    if fields.get(b"content-length") != str(end - start + 1).encode():
        raise ResumeError("incorrect or missing Content-Length")
    if fields.get(b"content-encoding", b"identity").lower() != b"identity" or b"transfer-encoding" in fields:
        raise ResumeError("encoded or chunked range response is not allowed")
    if len(body) != end - start + 1:
        raise ResumeError("partial or oversized range body")


class CurlTransport:
    """Short HTTPS requests; no curlrc, auto-retry or insecure TLS."""

    def __init__(self, executable="curl", timeout=5):
        self.executable = executable
        version = subprocess.run([executable, "--disable", "--version"], check=True,
                                 capture_output=True, text=True, timeout=timeout).stdout
        if not version.splitlines() or "OpenSSL/" not in version.splitlines()[0]:
            raise ResumeError("curl must use OpenSSL, not the failed GnuTLS transport")

    def fetch(self, spec, start, end, timeout, directory):
        length = end - start + 1
        with tempfile.TemporaryFile(dir=directory) as body, tempfile.TemporaryFile(dir=directory) as headers:
            # Anonymous descriptors disappear on crashes. RLIMIT also bounds a
            # server ignoring Range on older curl versions (including 7.81).
            command = [self.executable, "--disable", "--silent", "--show-error",
                       "--http1.1", "--proto", "=https", "--proto-redir", "=https",
                       "--location", "--max-redirs", "5", "--retry", "0",
                       "--max-time", str(timeout), "--connect-timeout", str(min(15, timeout)),
                       "--header", "Accept-Encoding: identity", "--range", f"{start}-{end}",
                       "--max-filesize", str(length), "--output", f"/proc/self/fd/{body.fileno()}",
                       "--dump-header", f"/proc/self/fd/{headers.fileno()}", "--url", spec.url]
            # A fresh interpreter applies the limit before exec. preexec_fn is
            # unsafe in a multithreaded parent and is deliberately not used.
            command = [sys.executable, "-c",
                       "import os,resource,sys; n=int(sys.argv[1]); "
                       "resource.setrlimit(resource.RLIMIT_FSIZE,(n,n)); "
                       "os.execvp(sys.argv[2],sys.argv[2:])",
                       str(max(length, 128 * 1024)), *command]
            try:
                result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                        timeout=timeout, pass_fds=(body.fileno(), headers.fileno()))
            except subprocess.TimeoutExpired as exc:
                raise TransportError("curl request timed out") from exc
            if result.returncode:
                # Do not log redirect URLs or tokens from curl's stderr.
                raise TransportError(f"curl request failed with exit code {result.returncode}")
            body.seek(0)
            headers.seek(0)
            return headers.read(128 * 1024 + 1), body.read(length + 1)


def missing_ranges(entries, size, segment_bytes):
    cursor = 0
    for entry in sorted(entries, key=lambda entry: entry["offset"]) + [{"offset": size, "length": 0}]:
        while cursor < entry["offset"]:
            length = min(segment_bytes, entry["offset"] - cursor)
            yield cursor, length
            cursor += length
        cursor = entry["offset"] + entry["length"]


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ResumeError("duplicate JSON field in resume ledger")
        result[key] = value
    return result


def run(archive: Path, *, execute=False, spec=OFFICIAL, limits=Limits(), transport=None,
        clock=time.monotonic, sleep=time.sleep, progress=None) -> dict:
    limits.validate()
    if not spec.url.startswith("https://") or spec.size <= 0 or not re.fullmatch("[0-9a-f]{64}", spec.sha256):
        raise ResumeError("invalid transfer specification")
    started = clock()
    deadline = started + limits.max_seconds
    requests = requested_bytes = 0
    request_lock = threading.Lock()

    def check_time():
        if clock() >= deadline:
            raise BudgetExhausted("total time budget exhausted")

    archive = safe_path(archive)
    control_path = Path(str(archive) + ".aria2")
    ledger_path = Path(str(archive) + ".resume.json")
    with archive_lock(archive):
        fd = open_regular(archive, os.O_RDWR if execute else os.O_RDONLY)
        try:
            initial = os.fstat(fd)
            if initial.st_size > spec.size:
                raise ResumeError("archive exceeds pinned size")
            control_data = read_regular(control_path, 16 * MIB)
            control = parse_control(control_data, spec.size)
            identity = {"path": str(archive), "device": initial.st_dev, "inode": initial.st_ino}
            binding = {"source": asdict(spec), "archive": identity,
                       "control_sha256": control.sha256, "piece_length": control.piece_length}
            entries = []
            status = "partial"
            safe_path(ledger_path)
            if ledger_path.exists():
                try:
                    ledger = json.loads(read_regular(ledger_path, 32 * MIB), object_pairs_hook=unique_object)
                except (ValueError, UnicodeError) as exc:
                    raise ResumeError("invalid resume ledger JSON") from exc
                if not isinstance(ledger, dict) or set(ledger) != {"schema", "binding", "status", "segments", "archive_sha256", "verification", "model_ready"}:
                    raise ResumeError("invalid resume ledger fields")
                if ledger.get("schema") != SCHEMA or ledger.get("binding") != binding:
                    raise ResumeError("resume ledger binding does not match source/control/local file")
                entries = ledger.get("segments")
                status = ledger.get("status")
                if not isinstance(status, str) or status not in {"partial", "archive_verified", "archive_hash_mismatch"} or not isinstance(entries, list):
                    raise ResumeError("invalid resume ledger status/segments")
                expected_verification = "whole_archive_sha256" if status == "archive_verified" else "local_segment_digests_only"
                if ledger["model_ready"] is not False or ledger["verification"] != expected_verification:
                    raise ResumeError("invalid resume ledger verification state")
                previous_end = 0
                imported = set()
                for entry in entries:
                    if not isinstance(entry, dict) or set(entry) != {"offset", "length", "sha256", "origin"}:
                        raise ResumeError("invalid resume segment fields")
                    start, length = entry["offset"], entry["length"]
                    if type(start) is not int or type(length) is not int or start < previous_end or not 0 < length <= 64 * MIB or start + length > spec.size:
                        raise ResumeError("out-of-bounds or overlapping resume segment")
                    if not isinstance(entry["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", entry["sha256"]):
                        raise ResumeError("invalid segment digest")
                    if entry["origin"] == "aria2_complete_unverified":
                        index = start // control.piece_length
                        if start % control.piece_length or index not in control.completed or length != min(control.piece_length, spec.size - start):
                            raise ResumeError("invalid imported aria2 segment")
                        imported.add(index)
                    elif entry["origin"] != "https_range_unverified" or length > 16 * MIB:
                        raise ResumeError("invalid segment origin/length")
                    if sha_range(fd, start, length, check_time) != entry["sha256"]:
                        raise ResumeError(f"recorded segment digest mismatch at {start}")
                    previous_end = start + length
                if imported != set(control.completed):
                    raise ResumeError("resume ledger is missing original aria2 pieces")
                if status == "archive_verified" and (sum(e["length"] for e in entries) != spec.size or ledger.get("archive_sha256") != spec.sha256):
                    raise ResumeError("invalid archive_verified receipt")
            else:
                for index in control.completed:
                    start = index * control.piece_length
                    length = min(control.piece_length, spec.size - start)
                    if start + length > initial.st_size:
                        raise ResumeError("aria2 completed piece exceeds local archive")
                    entries.append({"offset": start, "length": length,
                                    "sha256": sha_range(fd, start, length, check_time),
                                    "origin": "aria2_complete_unverified"})

            expected_file = fingerprint(initial)

            def unchanged():
                safe_path(archive)
                if fingerprint(os.fstat(fd)) != expected_file or fingerprint(archive.stat()) != expected_file:
                    raise ResumeError("archive changed concurrently")
                if read_regular(control_path, 16 * MIB) != control_data:
                    raise ResumeError("aria2 control changed concurrently")

            def save(state="partial", actual_sha=None):
                unchanged()
                os.fsync(fd)
                value = {"schema": SCHEMA, "binding": binding, "status": state,
                         "segments": sorted(entries, key=lambda entry: entry["offset"]),
                         "archive_sha256": actual_sha,
                         "verification": "whole_archive_sha256" if state == "archive_verified" else "local_segment_digests_only",
                         "model_ready": False}
                atomic_ledger(ledger_path, value)

            def report(state, reason=None):
                covered = sum(entry["length"] for entry in entries)
                return {"status": state, "archive": str(archive), "source": asdict(spec),
                        "control_sha256": control.sha256, "aria2_complete_pieces": len(control.completed),
                        "aria2_complete_bytes": sum(min(control.piece_length, spec.size - index * control.piece_length) for index in control.completed),
                        "ignored_inflight_pieces": control.inflight_count, "covered_bytes": covered,
                        "remaining_bytes": spec.size - covered, "archive_verified": state == "archive_verified",
                        "model_ready": False, "requests": requests, "requested_bytes": requested_bytes,
                        "request_count_kind": "range_attempts_including_retries",
                        "origin_http_requests_upper_bound": requests * 6,
                        "max_origin_http_requests_upper_bound": limits.max_requests * 6,
                        "elapsed_seconds": round(clock() - started, 3), "stop_reason": reason,
                        "concurrency": limits.concurrency, "limits": asdict(limits), "ledger": str(ledger_path)}

            unchanged()
            if not execute:
                return report("dry_run")
            save(status, spec.sha256 if status == "archive_verified" else None)
            if progress:
                progress(report("partial"))

            def fetch_segment(start, length):
                nonlocal requests, requested_bytes
                for attempt in range(limits.max_attempts):
                    check_time()
                    with request_lock:
                        if requests >= limits.max_requests or requested_bytes + length > limits.max_bytes:
                            raise BudgetExhausted("Range-attempt or requested-byte budget exhausted")
                        requests += 1
                        requested_bytes += length
                    try:
                        headers, body = transport.fetch(spec, start, start + length - 1,
                                                        min(limits.request_seconds, deadline - clock()), archive.parent)
                        check_time()
                        verify_response(headers, body, start, start + length - 1, spec.size)
                        return body
                    except TransportError:
                        if attempt + 1 == limits.max_attempts:
                            raise
                        check_time()
                        sleep(min(attempt + 1, max(0, deadline - clock())))

            def commit_segment(start, length, body):
                nonlocal expected_file
                unchanged()
                offset = 0
                while offset < length:
                    written = os.pwrite(fd, body[offset:], start + offset)
                    if written <= 0:
                        raise ResumeError("short archive write")
                    offset += written
                expected_file = fingerprint(os.fstat(fd))
                os.fsync(fd)
                digest = hashlib.sha256(body).hexdigest()
                if sha_range(fd, start, length) != digest:
                    raise ResumeError("range digest differs after durable archive write")
                entries.append({"offset": start, "length": length, "sha256": digest,
                                "origin": "https_range_unverified"})
                save()
                if progress:
                    progress(report("partial"))

            try:
                ranges = iter(missing_ranges(entries, spec.size, limits.segment_bytes))
                with ThreadPoolExecutor(max_workers=limits.concurrency) as executor:
                    while True:
                        check_time()
                        batch = []
                        for _ in range(limits.concurrency):
                            segment = next(ranges, None)
                            if segment is None:
                                break
                            batch.append(segment)
                        if not batch:
                            break
                        if transport is None:
                            check_time()
                            transport = CurlTransport(timeout=min(5, deadline - clock()))
                        unchanged()
                        futures = {executor.submit(fetch_segment, start, length): (start, length)
                                   for start, length in batch}
                        failure = None
                        for future in as_completed(futures):
                            try:
                                body = future.result()
                            except ResumeError as exc:
                                failure = failure or exc
                                continue
                            if clock() < deadline:
                                commit_segment(*futures[future], body)
                            else:
                                failure = failure or BudgetExhausted("total time budget exhausted")
                        if failure:
                            raise failure
                check_time()
                unchanged()
                if os.fstat(fd).st_size != spec.size:
                    raise ResumeError("completed archive size mismatch")
                actual = sha_range(fd, 0, spec.size, check_time)
                unchanged()
                if actual != spec.sha256:
                    save("archive_hash_mismatch", actual)
                    raise ResumeError("whole archive SHA-256 mismatch; no verified receipt was issued")
                save("archive_verified", actual)
                return report("archive_verified")
            except BudgetExhausted as exc:
                return report("partial", str(exc))
        finally:
            os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="existing sparse archive with its original .aria2 control")
    parser.add_argument("--execute", action="store_true", help="resume the pinned official archive; default only inspects")
    parser.add_argument("--segment-mib", type=int, choices=(8, 16), default=8)
    parser.add_argument("--max-seconds", type=float, default=3600)
    parser.add_argument("--request-seconds", type=float, default=120)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--max-requests", type=int, default=4096,
                        help="maximum Range attempts including retries; each permits at most 5 HTTPS redirects")
    parser.add_argument("--max-bytes", type=int, default=16 * 1024 * MIB)
    parser.add_argument("--concurrency", type=int, choices=(1, 2, 3, 4), default=4)
    args = parser.parse_args(argv)
    try:
        result = run(args.archive, execute=args.execute,
                     limits=Limits(args.segment_mib * MIB, args.max_seconds, args.request_seconds,
                                   args.max_attempts, args.max_requests, args.max_bytes, args.concurrency),
                     progress=lambda item: print(json.dumps(item, sort_keys=True), flush=True))
    except (ResumeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "error", "error": str(exc), "model_ready": False}), file=sys.stderr, flush=True)
        return 2
    print(json.dumps(result, sort_keys=True), flush=True)
    return 3 if result["status"] == "partial" else 0


if __name__ == "__main__":
    raise SystemExit(main())
