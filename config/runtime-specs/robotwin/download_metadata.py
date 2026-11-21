"""Fetch only native import catalogs from the immutable official object ZIP.

This does not mark the full object archive installed. It enables the five clean
primitive-only tasks while the full archive download is still in progress.
"""
import hashlib
import io
import json
from pathlib import Path
import sys
import time
import urllib.request
import zipfile

REVISION = "3dc3b798668feb99ac61cc9086d84cbcc3d79186"
ARCHIVE_SHA256 = "6aa56b3cf1e1064f7c809308144da36b00815f8b137fef2d7e4de856f8becf27"
FILES = {"objects/objaverse/list.json": "9c33b70f6e91788033d6cc3e1d58fe0ad09ced472679440083b31513f9c4bc6f",
         "objects/same.json": "3bcaa1618ff9d0b50478dd22183f77ca3557d9d5406442b17e39337e68cb5edd"}


class RemoteArchive(io.RawIOBase):
    size = 3737778549
    url = f"https://huggingface.co/datasets/TianxingChen/RoboTwin2.0/resolve/{REVISION}/objects.zip"
    def __init__(self):
        self.pos = 0
    def seekable(self): return True
    def readable(self): return True
    def tell(self): return self.pos
    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.size + offset
        return self.pos
    def read(self, count=-1):
        if count < 0: count = self.size - self.pos
        if not count: return b""
        start, end = self.pos, min(self.size, self.pos + count) - 1
        for attempt in range(5):
            try:
                request = urllib.request.Request(self.url, headers={"Range": f"bytes={start}-{end}"})
                with urllib.request.urlopen(request, timeout=90) as response:
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{self.size}":
                        raise RuntimeError("Asset server did not return the exact requested immutable archive range")
                    data = response.read()
                if len(data) != end - start + 1: raise RuntimeError("Truncated archive range")
                self.pos += len(data)
                return data
            except Exception:
                if attempt == 4: raise
                time.sleep(2)


def download(destination, original=None):
    destination = Path(destination).resolve()
    pending = [name for name, checksum in FILES.items() if not (destination / name).is_file()
               or hashlib.sha256((destination / name).read_bytes()).hexdigest() != checksum]
    if not pending: return
    entries = []
    original = Path(original) if original is not None else destination / "objects.zip"
    complete = (original.is_file() and original.stat().st_size == RemoteArchive.size
                and not original.with_name(original.name + ".aria2").exists())
    with zipfile.ZipFile(original if complete else RemoteArchive()) as archive:
        for name in pending:
            info = archive.getinfo(name)
            data = archive.read(info)  # zipfile also verifies the entry CRC.
            checksum = hashlib.sha256(data).hexdigest()
            if FILES[name] != checksum:
                raise RuntimeError(f"Native import catalog checksum mismatch: {name}")
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            entries.append({"path": name, "sha256": checksum, "size": len(data), "zip_crc32": info.CRC})
    receipt = {"repository": "TianxingChen/RoboTwin2.0", "revision": REVISION,
        "archive": "objects.zip", "archive_expected_sha256": ARCHIVE_SHA256,
        "verification": "Immutable official archive URL and ZIP entry CRC plus pinned per-file SHA256; full archive is still separate",
        "files": entries}
    (destination / "objects-bootstrap.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    download(sys.argv[1])
