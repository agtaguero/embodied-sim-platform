"""Download the pinned public GCS objects; verify bytes before atomic publication."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import time
import urllib.parse
import urllib.request

import google_crc32c


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def inspect(path, item):
    if not path.is_file() or path.stat().st_size != item["size"]:
        return None
    crc, sha, md5 = google_crc32c.Checksum(), hashlib.sha256(), hashlib.md5()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            crc.update(block); sha.update(block); md5.update(block)
    if base64.b64encode(crc.digest()).decode() != item["crc32c"]:
        return None
    if item.get("md5Hash") and base64.b64encode(md5.digest()).decode() != item["md5Hash"]:
        return None
    return {"path": item["relative_path"], "sha256": sha.hexdigest(), "size_bytes": item["size"],
            "gcs_generation": item["generation"], "crc32c": item["crc32c"]}


def fetch(output, item):
    target = output / item["relative_path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    verified = inspect(target, item)
    if verified:
        print(canonical({"event": "verified_existing", "path": item["relative_path"]}), flush=True)
        return verified
    temporary = target.with_name(target.name + ".part")
    url = ("https://storage.googleapis.com/" + item["bucket"] + "/" + urllib.parse.quote(item["name"], safe="/")
           + "?generation=" + item["generation"])
    last_error = None
    for attempt in range(5):
        offset = temporary.stat().st_size if temporary.exists() else 0
        if offset > item["size"]:
            raise ValueError(f"Oversized incomplete checkpoint object: {temporary}")
        try:
            reported = offset
            while offset < item["size"]:
                # Bound each response so interrupted multi-GB transfers can
                # resume promptly and proxies do not hold one response open
                # for the complete shard. GCS supports exact byte ranges.
                end = min(offset + 32 * 1024 * 1024, item["size"]) - 1
                request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-{end}"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    if (response.status != 206 or
                            response.headers.get("Content-Range") != f"bytes {offset}-{end}/{item['size']}"):
                        raise ValueError("GCS did not return the requested frozen object byte range")
                    with temporary.open("ab" if offset else "wb") as stream:
                        while block := response.read(8 * 1024 * 1024):
                            if offset + len(block) > end + 1:
                                raise ValueError("Remote response exceeded its requested byte range")
                            stream.write(block)
                            offset += len(block)
                            if offset - reported >= 128 * 1024 * 1024:
                                print(canonical({"event": "download", "path": item["relative_path"],
                                                 "bytes": offset, "total_bytes": item["size"]}), flush=True)
                                reported = offset
                    if offset != end + 1:
                        raise OSError("Incomplete GCS byte range; retry from the saved prefix")
            verified = inspect(temporary, item)
            if verified is None:
                # Keep an invalid complete object for diagnosis; do not expose it under its official name.
                raise ValueError(f"Checkpoint object size or CRC32C mismatch: {item['relative_path']}")
            temporary.replace(target)
            print(canonical({"event": "verified_download", **verified}), flush=True)
            return verified
        except (OSError, TimeoutError) as exc:
            last_error = exc
            time.sleep(min(8, attempt + 1))
    raise RuntimeError(f"Download failed for {item['relative_path']}: {last_error}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if not 1 <= args.workers <= 8:
        parser.error("workers must be in [1,8]")
    root = Path(__file__).resolve().parent
    manifest, source = (json.loads((root / name).read_text()) for name in ("checkpoint.json", "source.json"))
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        files = list(pool.map(lambda item: fetch(output, item), manifest["files"]))
    installation = {"algorithm": "pi05-libero", "repository": manifest["official_checkpoint"],
                    "revision": hashlib.sha256(canonical(manifest).encode()).hexdigest(),
                    "source_revision": source["revision"], "source_repository": source["repository"],
                    "format": "official-orbax-ocdbt", "files": files,
                    "total_bytes": sum(item["size_bytes"] for item in files),
                    "remote_object_integrity": "pinned GCS generation + size + CRC32C; MD5 when provided"}
    temporary = output / "installation.json.tmp"
    temporary.write_text(json.dumps(installation, indent=2) + "\n")
    temporary.replace(output / "installation.json")
    print(canonical({"event": "installation_complete", "files": len(files),
                     "total_bytes": installation["total_bytes"], "revision": installation["revision"]}), flush=True)


if __name__ == "__main__":
    main()
