"""Stage pinned PyPI wheels, or explicitly reviewed source and vendor batches. Review by default. No resolver, install, or catalog mutation."""

import argparse
from contextlib import contextmanager
import csv
import fcntl
from datetime import datetime, timezone
from hashlib import sha256
from http.client import IncompleteRead
from io import StringIO
import json
import os
from pathlib import Path
import re
import socket
import sys
from ssl import SSLEOFError
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .image_materials import MaterialCatalog
from .wheel_inputs import verify_existing_wheel


FIELDS = ["filename", "sha256", "bytes", "url", "roles"]
INTERRUPTED = (ConnectionError, IncompleteRead, SSLEOFError, socket.timeout)


def allowed_source(filename, url, kind):
    directory = r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]+", filename):
        return False
    if kind == "vendor" and filename.endswith(".whl"):
        package = filename.split("-", 1)[0].replace("_", "-")
        if package == "jaxlib" and "+cuda12.cudnn89-" in filename:
            return url == "https://storage.googleapis.com/jax-releases/cuda12/" + filename
        if package == "triton":
            return url == "https://download-r2.pytorch.org/whl/" + filename
        if re.fullmatch(r"isaacsim(?:-[a-z0-9-]+)?", package):
            return url == f"https://pypi.nvidia.com/{package}/{filename}"
        return (package in {"torch", "torchvision", "torchaudio"} and "+cu128-" in filename
                and url == "https://download-r2.pytorch.org/whl/cu128/" + filename.replace("+", "%2B"))
    suffix = {"sdist": ".tar.gz", "wheel": ".whl"}.get(kind)
    return suffix and filename.endswith(suffix) and re.fullmatch(directory + re.escape(filename), url)


def add_source_arguments(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--source-archives", action="store_true", help="Only pinned PyPI source tarballs")
    group.add_argument("--vendor-sizes", nargs=2, metavar=("JSONL", "SHA256"),
                       help="Only official vendor wheels with reviewed HTTP size receipts")


def source_options(args):
    if args.vendor_sizes:
        path, pin = args.vendor_sizes
        rows = [json.loads(line) for line in reviewed(Path(path), pin).splitlines()]
        by_pin = {row["pin"]: row for row in rows}
        if not rows or len(by_pin) != len(rows):
            raise ValueError("Expected unique vendor size receipts")
        return "vendor", by_pin
    return ("sdist" if args.source_archives else "wheel"), {}


def verified_length(item, kind, sizes):
    if kind != "vendor":
        return item["indexed_size"] is True
    receipt = sizes.get(item["sha256"])
    return (item["indexed_size"] is False and receipt is not None and receipt["filename"] == item["filename"]
            and type(receipt["size"]) is int and receipt["size"] == receipt["estimate"] == item["bytes"]
            and receipt["status"] == 200 and receipt["range"] == "bytes"
            and receipt["encoding"] in (None, "identity") and receipt["transfer"] is None)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("Wheel source redirected")


def reviewed(path, digest):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("Input digest mismatch")
    return raw


def approved_rows(plan, raw, kind="wheel", sizes=None):
    """Bind every requested file to its reviewed release record before any network call."""
    entries = plan["files"]
    inventory = {r["sha256"]: r for r in entries}
    if plan["scope"] != "missing-pinned-python-files" or len(inventory) != len(entries):
        raise ValueError("Invalid candidate plan")
    table = csv.DictReader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    rows = list(table)
    if not rows or table.fieldnames != FIELDS:
        raise ValueError("Expected a nonempty wheel approval CSV")
    seen = set()
    for row in rows:
        name, pin = row["filename"], row["sha256"]
        item = inventory.get(pin)
        if (None in row or None in row.values() or item is None or name in seen or item.get("yanked", False) is not False
                or not re.fullmatch(r"[0-9a-f]{64}", pin)
                or not allowed_source(name, row["url"], kind)
                or type(item["bytes"]) is not int or item["bytes"] <= 0 or not verified_length(item, kind, sizes or {})
                or str(item["bytes"]) != row["bytes"] or item["filename"] != name or item["url"] != row["url"]
                or not isinstance(item["roles"], list) or not item["roles"]
                or not set(item["roles"]).issubset(row["roles"].split())):
            raise ValueError("Unverified or conflicting distribution approval")
        seen.add(name)
        row["bytes"] = item["bytes"]
    return rows


@contextmanager
def reserve(root):
    """Do not race another reader or pay twice for the same batch."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(fd), root.stat()):
            raise ValueError("Staging directory changed")
        yield
    finally:
        os.close(fd)


def pending(root, rows, approval, *, catalog=None, catalog_names=None):
    """Match receipts to staged bytes or an explicitly pinned catalog. Never repair a broken pair."""
    if root != root.resolve() or not root.is_dir() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Use a private, ordinary staging directory")
    unknown = {p.name for p in root.iterdir()}
    missing, archived = [], {}
    for row in rows:
        name = row["filename"]
        wheel = root / name
        receipt = root / (name + ".json")
        catalog_name = (catalog_names or {}).get(name, name)
        stored = None
        if catalog is not None:
            registry = catalog.sdists if name.endswith(".tar.gz") else catalog.wheels
            stored = registry.get(catalog_name)
        if catalog is not None and name != catalog_name and name in catalog.wheels:
            raise ValueError("Original and local wheel names conflict")
        if stored is not None and stored != row["sha256"]:
            raise ValueError("Reuse catalog disagrees with approval")
        if name not in unknown:
            if stored is not None:
                wheel = archived[name] = catalog.blob(stored)
            elif receipt.name not in unknown:
                missing.append(row)
                continue
        if (not receipt.is_file() or receipt.is_symlink() or receipt.stat().st_size > 65536
                or wheel.is_symlink() or not wheel.is_file() or wheel.stat().st_size != row["bytes"]):
            raise ValueError("Missing or invalid wheel/receipt pair")
        record = json.loads(receipt.read_bytes())
        expected = {**row, "source_csv_sha256": approval, "http": 200, "redirects": 0}
        del expected["roles"]
        if not isinstance(record, dict) or not all(record.get(k) == v for k, v in expected.items()):
            raise ValueError("Receipt differs from approval")
        verify_existing_wheel(wheel, row["sha256"])
        unknown.difference_update([name, receipt.name])
    if unknown:
        raise ValueError("Unexpected files or an earlier stop in staging")
    return missing, archived


def validate_response(response, row, start):
    size = row["bytes"]
    checks = {
        "Content-Length": [str(size - start)],
        "Content-Range": [f"bytes {start}-{size - 1}/{size}"] if start else [],
        "Transfer-Encoding": [],
    }
    if (response.status != (206 if start else 200) or response.geturl() != row["url"]
            or response.headers.get_all("Content-Encoding", []) not in ([], ["identity"])
            or any(response.headers.get_all(k, []) != v for k, v in checks.items())):
        raise ValueError("Unexpected wheel response source, encoding, range or length")


def receive(opener, row, stream, continuations, *, kind="wheel"):
    """Append only missing bytes in this call. Never restart a partial reply at zero."""
    if not allowed_source(row["filename"], row["url"], kind):
        raise ValueError("Expected the exact approved distribution source")
    size, offset, digest, segments = row["bytes"], 0, sha256(), []
    for attempt in range(continuations + 1):
        start = offset
        headers = {"Accept-Encoding": "identity"}
        if start:
            headers["Range"] = f"bytes={start}-{size - 1}"
        request = Request(row["url"], headers=headers)
        status = None
        try:
            with opener.open(request, timeout=100) as response:
                validate_response(response, row, start)
                status = response.status
                while offset < size:
                    chunk = response.read1(min(1 << 20, size - offset))
                    if not chunk:
                        break
                    if len(chunk) > size - offset:
                        raise ValueError("Wheel exceeds the approved size")
                    stream.write(chunk)
                    digest.update(chunk)
                    offset += len(chunk)
        except HTTPError:
            raise
        except URLError as exc:
            if not isinstance(exc.reason, INTERRUPTED):
                raise
        except INTERRUPTED:
            pass
        segments.append({"start": start, "end_exclusive": offset, "http": status})
        if offset == size:
            if digest.hexdigest() != row["sha256"]:
                raise ValueError("Wheel SHA-256 mismatch")
            return segments
        if attempt == continuations:
            raise ValueError(f"Wheel transfer stopped after {offset} of {size} bytes")
    raise ValueError("Invalid continuation count")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def write_once(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def fetch(root, rows, approval, *, budget, continuations, opener, kind="wheel"):
    if type(continuations) is not int or not 0 <= continuations <= 5:
        raise ValueError("Choose zero to five explicit continuations per wheel")
    if type(budget) is not int or budget != sum(r["bytes"] for r in rows):
        raise ValueError("Budget must equal the reviewed missing byte count")
    for row in rows:
        filename = row["filename"]
        started = timestamp()
        print("Receiving", filename, flush=True, file=sys.stderr)
        try:
            with NamedTemporaryFile(dir=root) as temporary:
                segments = receive(opener, row, temporary, continuations, kind=kind)
                temporary.flush()
                os.fsync(temporary.fileno())
                verify_existing_wheel(Path(temporary.name), row["sha256"])
                os.link(temporary.name, root / filename)
            receipt = {k: row[k] for k in FIELDS if k != "roles"}
            receipt.update(source_csv_sha256=approval, http=200, redirects=0, started=started,
                           ended=timestamp(), responses=segments)
            write_once(root / (filename + ".json"), receipt)
        except (OSError, ValueError) as exc:
            write_once(root / "stopped.json", {"filename": filename, "source_csv_sha256": approval,
                                               "error": type(exc).__name__, "time": timestamp()})
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--approval", nargs=2, required=True, metavar=("CSV", "SHA256"))
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--reuse-catalog", nargs=2, metavar=("FILE", "SHA256"),
                        help="Use pinned catalog bytes with the original transfer receipts in this stage")
    parser.add_argument("--fetch-bytes", type=int, help="Transfer only a separately authorized exact byte count")
    parser.add_argument("--continuations", type=int, default=0, help="Authorized continuations per interrupted stream")
    add_source_arguments(parser)
    args = parser.parse_args(argv)
    try:
        plan = json.loads(reviewed(Path(args.plan[0]), args.plan[1]))
        approval = args.approval[1]
        kind, sizes = source_options(args)
        rows = approved_rows(plan, reviewed(Path(args.approval[0]), approval), kind, sizes)
        with reserve(args.stage):
            catalog = MaterialCatalog(*args.reuse_catalog, None) if args.reuse_catalog else None
            missing, archived = pending(args.stage, rows, approval, catalog=catalog)
            amount = sum(r["bytes"] for r in missing)
            if args.fetch_bytes is not None:
                fetch(args.stage, missing, approval, budget=args.fetch_bytes,
                      continuations=args.continuations, opener=build_opener(NoRedirects()), kind=kind)
            elif args.continuations:
                raise ValueError("Review does not resume transfers")
        print(json.dumps({"approved_csv_sha256": approval, "files": len(rows), "existing": len(rows) - len(missing),
                          "catalog_sha256": catalog.checksum if catalog else None, "from_catalog": len(archived),
                          "pending_before_bytes": amount, "fetched": len(missing) if args.fetch_bytes is not None else 0,
                          "catalog_updated": False, "installed": False}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
