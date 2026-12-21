"""Only simulated HTTPS replies. No wheel file is imported, installed or published."""

from email.message import Message
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from scripts.dev import fetch_candidate_wheels as transfer


ORIGIN = "https://files.pythonhosted.org/packages/aa/bb/" + "c" * 60 + "/"
PAYLOAD = b"offline-example"
ROLE = "policy-openvla-oft"


def entry(name="example-1-py3-none-any.whl", data=PAYLOAD):
    return dict(filename=name, sha256=sha256(data).hexdigest(), bytes=len(data), url=ORIGIN + name,
                indexed_size=True, roles=[ROLE])


def approved(*entries):
    body = ["filename,sha256,bytes,url,roles"]
    for item in entries:
        body.append(",".join([item["filename"], item["sha256"], str(item["bytes"]), item["url"], ROLE]))
    return ("\n".join(body) + "\n").encode("utf-8-sig")


def inputs(*rows):
    return {"scope": "missing-pinned-python-files", "files": list(rows)}


def reply(data=PAYLOAD, start=0):
    body = BytesIO(data)
    body.headers = Message()
    body.headers["Content-Length"] = str(len(PAYLOAD) - start)
    body.status = 206 if start else 200
    if start:
        body.headers["Content-Range"] = f"bytes {start}-{len(PAYLOAD)-1}/{len(PAYLOAD)}"
    body.geturl = lambda: entry()["url"]
    return body


def sequence(*items):
    calls = []
    def get(request, timeout):
        assert request.full_url == entry()["url"] and timeout > 0
        assert request.get_header("Accept-encoding") == "identity"
        calls.append(request.get_header("Range"))
        result = items[len(calls) - 1]
        if isinstance(result, Exception):
            raise result
        return result
    return SimpleNamespace(open=get, calls=calls)


def prepare(tmp_path):
    stage = tmp_path / "private"
    stage.mkdir(mode=0o700)
    row = entry()
    plan, manifest = tmp_path / "plan.json", tmp_path / "approval.csv"
    plan.write_text(json.dumps(inputs(row)))
    manifest.write_bytes(approved(row))
    argv = ["--plan", str(plan), sha256(plan.read_bytes()).hexdigest(),
            "--approval", str(manifest), sha256(manifest.read_bytes()).hexdigest(), "--stage", str(stage)]
    return stage, argv


def test_no_implicit_fetch_reuse_requires_unchanged_bytes_and_receipt(tmp_path, monkeypatch, capsys):
    stage, argv = prepare(tmp_path)
    transport = sequence(reply(PAYLOAD[:6]), reply(PAYLOAD[6:], 6))
    monkeypatch.setattr(transfer, "build_opener", lambda handler: transport)
    transfer.main(argv)
    assert not transport.calls and not list(stage.iterdir())
    assert json.loads(capsys.readouterr().out)["fetched"] == 0
    with pytest.raises(SystemExit):
        transfer.main([*argv, "--fetch-bytes", "1"])
    assert not transport.calls
    transfer.main([*argv, "--fetch-bytes", str(len(PAYLOAD)), "--continuations", "1"])
    assert transport.calls == [None, f"bytes=6-{len(PAYLOAD)-1}"]
    target = stage / entry()["filename"]
    control = stage / (target.name + ".json")
    assert target.read_bytes() == PAYLOAD
    record = json.loads(control.read_bytes())
    assert [x["http"] for x in record["responses"]] == [200, 206]
    assert record["source_csv_sha256"] == sha256(approved(entry())).hexdigest()
    transfer.main(argv)
    with pytest.raises(SystemExit):
        transfer.main([*argv, "--fetch-bytes", str(len(PAYLOAD))])
    control.write_text(json.dumps({**record, "url": "https://example.invalid/other"}))
    with pytest.raises(SystemExit):
        transfer.main(argv)
    control.write_text(json.dumps(record))
    target.write_bytes(b"!"+PAYLOAD[1:])
    with pytest.raises(SystemExit):
        transfer.main(argv)
    assert len(transport.calls) == 2


@pytest.mark.parametrize("case", ["host", "suffix", "credentials", "traversal", "sdist", "size", "digest",
                                  "unlisted", "duplicate", "roles", "unindexed"])
def test_refuse_unapproved_file_or_source_before_connection(case):
    item = entry()
    plan = inputs(item.copy())
    if case == "host":
        item["url"] = item["url"].replace(".org/", ".org.example.invalid/")
    if case == "suffix":
        item["url"] += "?other"
    if case == "credentials":
        item["url"] = item["url"].replace("https://", "https://somebody@")
    if case == "traversal":
        item["filename"] = "../" + item["filename"]
    if case == "sdist":
        item["filename"] = "sample-1.tar.gz"
    if case in {"traversal", "sdist"}:
        item["url"] = ORIGIN + item["filename"]
    if case in {"host", "suffix", "credentials", "traversal", "sdist"}:
        plan = inputs(item)
    if case == "size":
        item["bytes"] += 1
    if case == "digest":
        item["sha256"] = "0" * 64
    if case == "unlisted":
        plan = inputs()
    if case == "roles":
        plan["files"][0]["roles"] = ["policy-octo"]
    if case == "unindexed":
        plan["files"][0]["indexed_size"] = False
    with pytest.raises(ValueError):
        transfer.approved_rows(plan, approved(item, item) if case == "duplicate" else approved(item))


@pytest.mark.parametrize("fault", ["short", "ignored", "wrong-start", "wrong-total", "wrong-length",
                                   "encoding", "extra-length", "moved", "digest", "partial-again"])
def test_failed_range_never_exposes_a_wheel_or_starts_the_next_file(tmp_path, fault):
    row = entry()
    second = entry("next-1-py3-none-any.whl", b"x")
    body = reply(PAYLOAD[4:], 4)
    if fault == "ignored":
        body = reply()
    if fault == "wrong-start":
        body = reply(PAYLOAD[4:], 3)
    if fault == "wrong-total":
        body.headers.replace_header("Content-Range", "bytes 4-14/16")
    if fault == "wrong-length":
        body.headers.replace_header("Content-Length", "12")
    if fault == "encoding":
        body.headers["Content-Encoding"] = "gzip"
    if fault == "extra-length":
        body.headers["Content-Length"] = "11"
    if fault == "moved":
        body.geturl = lambda: ORIGIN + "other.whl"
    if fault == "digest":
        body = reply(b"!" + PAYLOAD[5:], 4)
    if fault == "partial-again":
        body = reply(PAYLOAD[4:8], 4)
    transport = sequence(reply(PAYLOAD[:4]), body)
    with pytest.raises(ValueError):
        transfer.fetch(tmp_path, [row, second], "b" * 64, budget=len(PAYLOAD) + 1,
                       continuations=0 if fault == "short" else 1, opener=transport)
    assert len(transport.calls) == (1 if fault == "short" else 2)
    assert [p.name for p in tmp_path.iterdir()] == ["stopped.json"]
    with pytest.raises(ValueError, match="earlier stop"):
        transfer.pending(tmp_path, [row, second], "b" * 64)


def test_response_errors_do_not_increase_the_allowed_range():
    transport = sequence(reply(PAYLOAD[:4]), URLError(ConnectionResetError()), reply(PAYLOAD[4:], 4))
    out = BytesIO()
    chunks = transfer.receive(transport, entry(), out, 2)
    assert transport.calls == [None, "bytes=4-14", "bytes=4-14"]
    assert chunks[1] == {"start": 4, "end_exclusive": 4, "http": None}
    assert out.getvalue() == PAYLOAD
    with pytest.raises(ValueError, match="redirected"):
        transfer.NoRedirects().redirect_request(None)


@pytest.mark.parametrize("case", ["plan", "approval", "receipt", "symlink", "unrelated"])
def test_reject_changed_files_before_any_transfer(tmp_path, monkeypatch, case):
    stage, argv = prepare(tmp_path)
    monkeypatch.setattr(transfer, "build_opener", lambda *_: pytest.fail("Network invoked"))
    target = stage / entry()["filename"]
    if case == "plan":
        argv[2] = "0" * 64
    if case == "approval":
        argv[5] = "f" * 64
    if case == "receipt":
        target.write_bytes(PAYLOAD)
    if case == "symlink":
        target.symlink_to(tmp_path / "missing")
    if case == "unrelated":
        (stage / "previous").touch()
    with pytest.raises(SystemExit):
        transfer.main([*argv, "--fetch-bytes", str(len(PAYLOAD))])


def test_second_transfer_cannot_race_locked_batch(tmp_path, monkeypatch):
    stage, argv = prepare(tmp_path)
    monkeypatch.setattr(transfer, "build_opener", lambda *_: pytest.fail("Network invoked"))
    with transfer.reserve(stage):
        with pytest.raises(SystemExit):
            transfer.main([*argv, "--fetch-bytes", str(len(PAYLOAD))])
    transfer.main(argv)
    assert not list(stage.iterdir())


def test_http_reader_sees_real_premature_eof_and_requests_only_the_tail():
    from http.client import HTTPResponse

    def response(data, status, headers):
        raw = b"HTTP/1.1 " + status + b"\r\n" + headers + b"\r\n\r\n" + data
        result = HTTPResponse(SimpleNamespace(makefile=lambda *_: BytesIO(raw)))
        result.url = entry()["url"]
        result.begin()
        return result

    first = response(PAYLOAD[:5], b"200 OK", b"Content-Length: 15")
    last = response(PAYLOAD[5:], b"206 Partial Content", b"Content-Length: 10\r\nContent-Range: bytes 5-14/15")
    stream = BytesIO()
    opener = sequence(first, last)
    transfer.receive(opener, entry(), stream, 1)
    assert opener.calls == [None, "bytes=5-14"]
    assert stream.getvalue() == PAYLOAD


@pytest.mark.parametrize("kind,name,source", [
    ("sdist", "something-1.tar.gz", ORIGIN),
    ("vendor", "jaxlib-0.4.20+cuda12.cudnn89-cp310-cp310-manylinux2014_x86_64.whl",
     "https://storage.googleapis.com/jax-releases/cuda12/"),
    ("vendor", "triton-3.3.0-cp311-cp311-manylinux_2_27_x86_64.whl", "https://download-r2.pytorch.org/whl/"),
    ("vendor", "isaacsim_rl-5-cp311-none-manylinux_2_35_x86_64.whl", "https://pypi.nvidia.com/isaacsim-rl/"),
    ("vendor", "torch-2.7+cu128-cp311-cp311-manylinux_2_28_x86_64.whl", "https://download-r2.pytorch.org/whl/cu128/"),
])
def test_explicit_source_and_vendor_batches(tmp_path, monkeypatch, kind, name, source):
    item = entry(name)
    item.update(url=source + (name if name.startswith("jaxlib-") else name.replace("+", "%2B")), indexed_size=kind == "sdist")
    plan, stage, csv = tmp_path / "plan", tmp_path / "stage", tmp_path / "csv"
    stage.mkdir(mode=0o700)
    plan.write_text(json.dumps(inputs(item)))
    csv.write_bytes(approved(item))

    def digest(p):
        return sha256(p.read_bytes()).hexdigest()

    args = ["--plan", str(plan), digest(plan), "--approval", str(csv), digest(csv), "--stage", str(stage)]
    monkeypatch.setattr(transfer, "build_opener", lambda *_: pytest.fail("Unexpected network request"))
    with pytest.raises(SystemExit):
        transfer.main(args)
    if kind == "vendor":
        sizes = tmp_path / "sizes"
        row = dict(pin=item["sha256"], filename=name, size=len(PAYLOAD), estimate=len(PAYLOAD), status=200,
                   range="bytes", encoding=None, transfer=None)
        for change in ({"size": len(PAYLOAD) + 1}, {"status": 302}, {"range": None}, {"transfer": "chunked"},
                       {"encoding": "gzip"}, {"filename": "different.whl"}, {"pin": "0" * 64}):
            sizes.write_text(json.dumps({**row, **change}))
            with pytest.raises(SystemExit):
                transfer.main([*args, "--vendor-sizes", str(sizes), digest(sizes)])
        sizes.write_text(json.dumps(row))
        args += ["--vendor-sizes", str(sizes), digest(sizes)]
    else:
        args.append("--source-archives")
    transfer.main(args)
    response = reply()
    response.geturl = lambda: item["url"]
    transport = SimpleNamespace(open=lambda request, timeout: response)
    monkeypatch.setattr(transfer, "build_opener", lambda *_: transport)
    transfer.main(args + ["--fetch-bytes", str(len(PAYLOAD))])
    assert (stage / name).read_bytes() == PAYLOAD
    assert json.loads((stage / (name + ".json")).read_bytes())["url"] == item["url"]
    for invalid in (item["url"] + "?download", item["url"].replace("https://", "https://x@"),
                    item["url"].replace("https://", "http://")):
        assert not transfer.allowed_source(name, invalid, kind)


def test_explicit_source_does_not_allow_other_paths():
    for name in ("other-2-cp311-none-any.whl", "torch-2+cu121-cp311-none-any.whl", "isaacsim-5.tar.gz"):
        assert not transfer.allowed_source(name, "https://download-r2.pytorch.org/whl/cu128/" + name, "vendor")
    assert not transfer.allowed_source("isaacsim-5-py3-none-any.whl",
                                       "https://pypi.nvidia.com/wrong/isaacsim-5-py3-none-any.whl", "vendor")
    assert not transfer.allowed_source("../first-1.tar.gz", ORIGIN + "../first-1.tar.gz", "sdist")
