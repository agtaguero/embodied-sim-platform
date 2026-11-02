"""Synthetic small-file recovery fixtures; these are not native model acceptance."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import threading
import textwrap

import pytest

from scripts.setup import resume_robotwin_pi05 as resume


PIECE = 32768


def bits(count, indices):
    result = bytearray((count + 7) // 8)
    for index in indices:
        result[index // 8] |= 128 >> (index % 8)
    return bytes(result)


def control(size, completed=(0, 2, 8), inflight=((1, b"\x80"),), piece=PIECE):
    count = (size + piece - 1) // piece
    bitmap = bits(count, completed)
    result = struct.pack(">HIIIQQI", 1, 0, 0, piece, size, 0, len(bitmap)) + bitmap
    result += struct.pack(">I", len(inflight))
    for index, inflight_bits in inflight:
        length = min(piece, size - index * piece)
        result += struct.pack(">III", index, length, len(inflight_bits)) + inflight_bits
    return result


@pytest.fixture
def smallfixture(tmp_path):
    data = bytes((index * 17 + index // 4096) % 251 for index in range(9 * PIECE + 123))
    spec = resume.TransferSpec("https://small-fixture.invalid/archive", len(data), hashlib.sha256(data).hexdigest())
    archive = tmp_path / "synthetic-archive.tar.gz"
    with archive.open("wb") as output:
        output.truncate(len(data))
        for index in (0, 2, 8):
            output.seek(index * PIECE)
            output.write(data[index * PIECE:(index + 1) * PIECE])
    Path(str(archive) + ".aria2").write_bytes(control(len(data)))
    return archive, data, spec


class SyntheticTransport:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def fetch(self, spec, start, end, timeout, directory):
        self.calls.append((start, end))
        body = self.data[start:end + 1]
        header = (f"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {start}-{end}/{spec.size}\r\n"
                  f"Content-Length: {len(body)}\r\n\r\n").encode()
        return header, body


def limits(**kwargs):
    return replace(resume.Limits(segment_bytes=2 * PIECE, concurrency=1), **kwargs)


def ledger(archive):
    return json.loads(Path(str(archive) + ".resume.json").read_text())


def test_control_msb_first_and_partial_last_piece():
    size = 9 * PIECE + 123
    raw = control(size, completed=(0, 7, 9), inflight=())
    # Fixed literal prevents the fixture builder and parser sharing a bit-order bug.
    assert raw[34:36] == b"\x81\x40"
    parsed = resume.parse_control(raw, size)
    assert parsed.completed == (0, 7, 9)
    assert parsed.sha256 == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("mutation", [
    lambda raw: b"\x00\x00" + raw[2:],
    lambda raw: raw[:2] + struct.pack(">I", 1) + raw[6:],
    lambda raw: raw[:6] + struct.pack(">I", 20) + raw[10:],
    lambda raw: raw[:10] + struct.pack(">I", 0) + raw[14:],
    lambda raw: raw[:14] + struct.pack(">Q", 1) + raw[22:],
    lambda raw: raw[:22] + struct.pack(">Q", 1) + raw[30:],
    lambda raw: raw[:30] + struct.pack(">I", 1000000) + raw[34:],
    lambda raw: raw[:35] + bytes([raw[35] | 1]) + raw[36:],
    lambda raw: raw[:-1],
    lambda raw: raw + b"foreign",
])
def test_malformed_control_is_rejected(mutation):
    size = 9 * PIECE + 123
    with pytest.raises(resume.ResumeError):
        resume.parse_control(mutation(control(size)), size)


@pytest.mark.parametrize("inflight", [((0, b"\x80"),), ((1, b"\x80"), (1, b"\x80")),
                                       ((1, b"\x00"),), ((1, b"\x81"),), ((1, b"\x80\x00"),)])
def test_malformed_inflight_is_rejected(inflight):
    size = 9 * PIECE + 123
    with pytest.raises(resume.ResumeError):
        resume.parse_control(control(size, inflight=inflight), size)


def test_dry_run_counts_pieces_not_sparse_eof_and_writes_no_ledger(smallfixture):
    archive, data, spec = smallfixture
    before = archive.read_bytes()
    result = resume.run(archive, spec=spec)
    assert archive.stat().st_size == len(data)
    assert result["covered_bytes"] == 3 * PIECE
    assert result["remaining_bytes"] == len(data) - 3 * PIECE
    assert result["ignored_inflight_pieces"] == 1
    assert result["archive_verified"] is False
    assert not Path(str(archive) + ".resume.json").exists()
    assert archive.read_bytes() == before


def test_execute_preserves_completed_pieces_and_requires_full_sha(smallfixture):
    archive, data, spec = smallfixture
    original_control = Path(str(archive) + ".aria2").read_bytes()
    transport = SyntheticTransport(data)
    result = resume.run(archive, execute=True, spec=spec, limits=limits(), transport=transport)
    assert result["status"] == "archive_verified"
    assert result["model_ready"] is False
    assert archive.read_bytes() == data
    assert transport.calls[0] == (PIECE, 2 * PIECE - 1)
    for start, end in transport.calls:
        assert all(end < index * PIECE or start >= (index + 1) * PIECE for index in (0, 2, 8))
    assert Path(str(archive) + ".aria2").read_bytes() == original_control
    saved = ledger(archive)
    assert saved["archive_sha256"] == spec.sha256
    assert saved["verification"] == "whole_archive_sha256"
    assert not list(archive.parent.glob("*READY*"))
    second = SyntheticTransport(data)
    assert resume.run(archive, execute=True, spec=spec, transport=second)["archive_verified"]
    assert second.calls == []


@pytest.mark.parametrize("bad", ["status", "range", "total", "length", "missing_length", "duplicate", "encoding", "chunked", "partial"])
def test_bad_http_response_never_changes_archive(smallfixture, bad):
    archive, data, spec = smallfixture
    before = archive.read_bytes()

    class Broken(SyntheticTransport):
        def fetch(self, *args):
            header, body = super().fetch(*args)
            if bad == "status":
                header = header.replace(b"206 Partial Content", b"200 OK")
            elif bad == "range":
                header = header.replace(f"bytes {PIECE}-".encode(), b"bytes 0-")
            elif bad == "total":
                header = header.replace(f"/{spec.size}".encode(), b"/123")
            elif bad == "length":
                header = header.replace(f"Content-Length: {len(body)}".encode(), b"Content-Length: 1")
            elif bad == "missing_length":
                header = header.replace(f"Content-Length: {len(body)}\r\n".encode(), b"")
            elif bad == "duplicate":
                header = header.replace(b"\r\n\r\n", b"\r\nContent-Length: 1\r\n\r\n")
            elif bad == "encoding":
                header = header.replace(b"\r\n\r\n", b"\r\nContent-Encoding: gzip\r\n\r\n")
            elif bad == "chunked":
                header = header.replace(b"\r\n\r\n", b"\r\nTransfer-Encoding: chunked\r\n\r\n")
            else:
                body = body[:-1]
            return header, body

    with pytest.raises(resume.ResumeError):
        resume.run(archive, execute=True, spec=spec, limits=limits(), transport=Broken(data))
    assert archive.read_bytes() == before
    assert ledger(archive)["status"] == "partial"


def test_retry_is_bounded_and_valid_retry_is_durable(smallfixture):
    archive, data, spec = smallfixture

    class Flaky(SyntheticTransport):
        failures = 0

        def fetch(self, *args):
            if self.failures < 2:
                self.failures += 1
                raise resume.TransportError("synthetic TLS interruption")
            return super().fetch(*args)

    transport = Flaky(data)
    result = resume.run(archive, execute=True, spec=spec, limits=limits(), transport=transport, sleep=lambda _: None)
    assert result["archive_verified"]
    assert result["requests"] == len(transport.calls) + 2


def test_exhausted_retry_preserves_unverified_ledger(smallfixture):
    archive, data, spec = smallfixture

    class Failing(SyntheticTransport):
        def fetch(self, *args):
            self.calls.append(args)
            raise resume.TransportError("synthetic interruption")

    transport = Failing(data)
    with pytest.raises(resume.TransportError):
        resume.run(archive, execute=True, spec=spec, limits=limits(max_attempts=2), transport=transport, sleep=lambda _: None)
    assert len(transport.calls) == 2
    assert ledger(archive)["status"] == "partial"


def test_temporary_http_service_error_is_retried(smallfixture):
    archive, data, spec = smallfixture

    class ServiceFailure(SyntheticTransport):
        def fetch(self, *args):
            header, body = super().fetch(*args)
            if len(self.calls) == 1:
                return b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n", b""
            return header, body

    transport = ServiceFailure(data)
    assert resume.run(archive, execute=True, spec=spec, limits=limits(), transport=transport, sleep=lambda _: None)["archive_verified"]
    assert transport.calls[0] == transport.calls[1]


def test_request_budget_and_restart_reuse_durable_ranges(smallfixture):
    archive, data, spec = smallfixture
    first = SyntheticTransport(data)
    result = resume.run(archive, execute=True, spec=spec, limits=limits(max_requests=1), transport=first)
    assert result["status"] == "partial"
    assert result["requests"] == 1
    assert result["request_count_kind"] == "range_attempts_including_retries"
    assert result["origin_http_requests_upper_bound"] == 6
    assert result["max_origin_http_requests_upper_bound"] == 6
    assert result["covered_bytes"] == 4 * PIECE
    second = SyntheticTransport(data)
    assert resume.run(archive, execute=True, spec=spec, limits=limits(), transport=second)["archive_verified"]
    assert not set(first.calls) & set(second.calls)


def test_byte_budget_prevents_network(smallfixture):
    archive, data, spec = smallfixture
    transport = SyntheticTransport(data)
    result = resume.run(archive, execute=True, spec=spec, limits=limits(max_bytes=PIECE - 1), transport=transport)
    assert result["status"] == "partial"
    assert transport.calls == []


def test_total_time_budget_prevents_receipting_late_result(smallfixture):
    archive, data, spec = smallfixture
    now = [0.0]

    class Late(SyntheticTransport):
        def fetch(self, *args):
            now[0] = 10.0
            return super().fetch(*args)

    result = resume.run(archive, execute=True, spec=spec, limits=limits(max_seconds=5), transport=Late(data), clock=lambda: now[0])
    assert result["status"] == "partial"
    assert result["covered_bytes"] == 3 * PIECE


def test_crash_after_data_fsync_before_receipt_redownloads(smallfixture, monkeypatch):
    archive, data, spec = smallfixture
    real_save = resume.atomic_ledger
    calls = []

    def crash(path, value):
        calls.append(value)
        if len(calls) == 2:
            raise RuntimeError("synthetic crash before atomic receipt")
        real_save(path, value)

    monkeypatch.setattr(resume, "atomic_ledger", crash)
    first = SyntheticTransport(data)
    with pytest.raises(RuntimeError, match="synthetic crash"):
        resume.run(archive, execute=True, spec=spec, limits=limits(), transport=first)
    assert len(ledger(archive)["segments"]) == 3
    monkeypatch.setattr(resume, "atomic_ledger", real_save)
    second = SyntheticTransport(data)
    assert resume.run(archive, execute=True, spec=spec, limits=limits(), transport=second)["archive_verified"]
    assert second.calls[0] == first.calls[0]


@pytest.mark.parametrize("foreign", ["source", "control", "inode", "segment", "overlap"])
def test_foreign_or_corrupt_resume_is_rejected(smallfixture, foreign):
    archive, data, spec = smallfixture
    resume.run(archive, execute=True, spec=spec, limits=limits(max_requests=1), transport=SyntheticTransport(data))
    path = Path(str(archive) + ".resume.json")
    value = ledger(archive)
    if foreign == "source":
        value["binding"]["source"]["url"] += "?other"
        path.write_text(json.dumps(value))
    elif foreign == "control":
        Path(str(archive) + ".aria2").write_bytes(control(spec.size, inflight=()))
    elif foreign == "inode":
        other = archive.with_suffix(".other")
        other.write_bytes(archive.read_bytes())
        other.replace(archive)
    elif foreign == "segment":
        with archive.open("r+b") as output:
            output.write(b"corrupt")
    else:
        value["segments"][1]["offset"] = 0
        path.write_text(json.dumps(value))
    with pytest.raises(resume.ResumeError):
        resume.run(archive, execute=True, spec=spec, transport=SyntheticTransport(data))


def test_whole_archive_hash_failure_never_produces_verified_receipt(smallfixture):
    archive, data, spec = smallfixture
    bad_spec = replace(spec, sha256="0" * 64)
    with pytest.raises(resume.ResumeError, match="whole archive SHA-256 mismatch"):
        resume.run(archive, execute=True, spec=bad_spec, limits=limits(), transport=SyntheticTransport(data))
    assert ledger(archive)["status"] == "archive_hash_mismatch"
    assert ledger(archive)["model_ready"] is False


@pytest.mark.parametrize("target", ["archive", "control"])
def test_concurrent_foreign_changes_stop_before_range_commit(smallfixture, target):
    archive, data, spec = smallfixture

    class ForeignWrite(SyntheticTransport):
        def fetch(self, *args):
            if target == "archive":
                with archive.open("r+b") as output:
                    output.write(b"foreign")
            else:
                Path(str(archive) + ".aria2").write_bytes(control(spec.size, inflight=()))
            return super().fetch(*args)

    with pytest.raises(resume.ResumeError, match="changed concurrently"):
        resume.run(archive, execute=True, spec=spec, limits=limits(), transport=ForeignWrite(data))
    assert len(ledger(archive)["segments"]) == 3


@pytest.mark.parametrize("invalid", ["duplicate", "status", "ready", "unknown"])
def test_abnormal_ledger_fields_are_rejected(smallfixture, invalid):
    archive, data, spec = smallfixture
    resume.run(archive, execute=True, spec=spec, limits=limits(max_requests=1), transport=SyntheticTransport(data))
    path = Path(str(archive) + ".resume.json")
    value = ledger(archive)
    if invalid == "duplicate":
        path.write_text(path.read_text().replace('"schema":', '"schema":"foreign","schema":'))
    else:
        if invalid == "status":
            value["status"] = []
        elif invalid == "ready":
            value["model_ready"] = True
        else:
            value["unknown"] = 1
        path.write_text(json.dumps(value))
    with pytest.raises(resume.ResumeError):
        resume.run(archive, spec=spec)


def test_lock_is_nonblocking_and_symlinks_rejected(smallfixture):
    archive, data, spec = smallfixture
    with resume.archive_lock(archive):
        with pytest.raises(resume.ResumeError, match="lock is held"):
            resume.run(archive, execute=True, spec=spec)
    link = archive.parent / "link"
    link.symlink_to(archive)
    with pytest.raises(resume.ResumeError, match="symlink"):
        resume.run(link, spec=spec)
    Path(str(archive) + ".resume.json").symlink_to(archive)
    with pytest.raises(resume.ResumeError, match="symlink"):
        resume.run(archive, spec=spec)


def test_concurrency_and_global_request_budget_are_bounded(smallfixture):
    archive, data, spec = smallfixture
    barrier = threading.Barrier(4)
    mutex = threading.Lock()
    active = maximum = 0

    class Parallel(SyntheticTransport):
        def fetch(self, *args):
            nonlocal active, maximum
            with mutex:
                active += 1
                maximum = max(active, maximum)
            barrier.wait(timeout=5)
            result = super().fetch(*args)
            with mutex:
                active -= 1
            return result

    transport = Parallel(data)
    result = resume.run(archive, execute=True, spec=spec,
                        limits=limits(segment_bytes=PIECE, concurrency=4, max_requests=4), transport=transport)
    assert result["status"] == "partial"
    assert result["requests"] == len(transport.calls) == 4
    assert maximum == 4
    assert len(set(transport.calls)) == 4
    assert len(ledger(archive)["segments"]) == 7


def test_curl_openssl_tls_range_and_file_limit_arguments(tmp_path, monkeypatch):
    invocations = []

    def invoke(command, **kwargs):
        invocations.append((command, kwargs))
        if command[-1] == "--version":
            return subprocess.CompletedProcess(command, 0, "curl 7.81.0 OpenSSL/3.0.2\n", "")
        output = int(command[command.index("--output") + 1].split("/")[-1])
        headers = int(command[command.index("--dump-header") + 1].split("/")[-1])
        os.write(output, b"test")
        os.write(headers, b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-3/4\r\nContent-Length: 4\r\n\r\n")
        return subprocess.CompletedProcess(command, 0, None, b"")

    monkeypatch.setattr(subprocess, "run", invoke)
    transport = resume.CurlTransport()
    spec = resume.TransferSpec("https://small-fixture.invalid/archive", 4, hashlib.sha256(b"test").hexdigest())
    headers, body = transport.fetch(spec, 0, 3, 2.5, tmp_path)
    resume.verify_response(headers, body, 0, 3, 4)
    command, kwargs = invocations[-1]
    assert "resource.setrlimit" in command[2]
    assert command[command.index("curl") + 1] == "--disable"
    assert command[command.index("--proto") + 1] == "=https"
    assert command[command.index("--proto-redir") + 1] == "=https"
    assert command[command.index("--max-time") + 1] == "2.5"
    assert command[command.index("--range") + 1] == "0-3"
    assert "--insecure" not in command and "-k" not in command
    assert kwargs["timeout"] == 2.5 and "preexec_fn" not in kwargs
    assert list(tmp_path.iterdir()) == []


def test_gnutls_curl_and_unbounded_limits_are_rejected(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "curl GnuTLS/3\n", ""))
    with pytest.raises(resume.ResumeError, match="OpenSSL"):
        resume.CurlTransport()
    for value in (replace(limits(), max_seconds=float("inf")), replace(limits(), concurrency=5),
                  replace(limits(), max_attempts=0), replace(limits(), max_requests=10001)):
        with pytest.raises(resume.ResumeError):
            value.validate()


@pytest.mark.parametrize("oversized", [False, True])
def test_real_subprocess_wrapper_uses_anonymous_files_and_caps_output(tmp_path, oversized):
    # An executable synthetic curl stub tests actual fd inheritance and RLIMIT,
    # without network access, certificates or any official archive data.
    stub = tmp_path / "synthetic-curl"
    stub.write_text(textwrap.dedent(f'''\
        #!/usr/bin/python3
        import sys
        if "--version" in sys.argv:
            print("curl synthetic-small-fixture OpenSSL/3")
            raise SystemExit(0)
        args = sys.argv
        with open(args[args.index("--dump-header") + 1], "wb") as out:
            out.write(b"HTTP/1.1 206 Partial Content\\r\\nContent-Range: bytes 0-3/4\\r\\nContent-Length: 4\\r\\n\\r\\n")
        with open(args[args.index("--output") + 1], "wb") as out:
            out.write({"b'x' * 200000" if oversized else "b'test'"})
    '''))
    stub.chmod(0o700)
    transport = resume.CurlTransport(str(stub))
    spec = resume.TransferSpec("https://small-fixture.invalid/archive", 4, hashlib.sha256(b"test").hexdigest())
    if oversized:
        with pytest.raises(resume.TransportError):
            transport.fetch(spec, 0, 3, 5, tmp_path)
    else:
        headers, body = transport.fetch(spec, 0, 3, 5, tmp_path)
        resume.verify_response(headers, body, 0, 3, 4)
    assert list(tmp_path.iterdir()) == [stub]
