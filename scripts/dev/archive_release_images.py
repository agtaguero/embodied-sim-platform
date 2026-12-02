"""Capture a Distribution filesystem store on a backup volume and restore exact repository pins."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile

if __package__:
    from .release_registry import DIGEST, REPO, split_ref
else:
    from release_registry import DIGEST, REPO, split_ref


def blob_path(pool, digest):
    if not DIGEST.fullmatch(digest):
        raise ValueError(f"Unsupported blob digest {digest}")
    hex_digest = digest[7:]
    return pool / "sha256" / hex_digest[:2] / hex_digest / "data"


def verify_blob(path, digest):
    hasher = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            hasher.update(block)
    if hasher.hexdigest() != digest[7:]:
        raise ValueError(f"Corrupt backup blob {digest}")


def descriptors(doc):
    return doc.get("manifests", []) if "manifests" in doc else [doc["config"], *doc["layers"]]


def capture(source, archive, index):
    if index.exists():
        raise ValueError("Use a new index for each recovery point")
    base = source / "docker/registry/v2"
    pool = archive / "blobs"
    pool.mkdir(parents=True, exist_ok=True)
    if (base / "blobs").resolve() == pool.resolve():
        raise ValueError("A recovery archive requires its own copy of the blobs")
    repos = {}
    sizes = {}
    for directory in sorted((base / "repositories").rglob("_manifests")):
        name = directory.parent.relative_to(base / "repositories").as_posix()
        if not REPO.fullmatch(name):
            raise ValueError(f"Invalid repository {name}")
        manifests = sorted({p.read_text().strip() for p in directory.glob("revisions/sha256/*/link")})
        tags = {p.parents[1].name: p.read_text().strip() for p in directory.glob("tags/*/current/link")}
        if not set(tags.values()).issubset(manifests):
            raise ValueError(f"Tags changed during capture of {name}, retry with writes stopped")
        if not manifests:
            continue
        repos[name] = {"manifests": manifests, "tags": tags}
        for digest in manifests:
            path = blob_path(base / "blobs", digest)
            sizes[digest] = path.stat().st_size
            raw = path.read_bytes()
            if "sha256:" + sha256(raw).hexdigest() != digest:
                raise ValueError(f"Corrupt source manifest {name}@{digest}")
            doc = json.loads(raw)
            for child in descriptors(doc):
                key, size = child["digest"], child["size"]
                if sizes.setdefault(key, size) != size or ("manifests" in doc and key not in manifests):
                    raise ValueError(f"Incomplete descriptor in {name}@{digest}")
    if not repos:
        raise ValueError("The source contains no images")
    for digest, size in sizes.items():
        dest = blob_path(pool, digest)
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
                tmp_name = Path(tmp.name)
            try:
                shutil.copyfile(blob_path(base / "blobs", digest), tmp_name)
                verify_blob(tmp_name, digest)
                os.replace(tmp_name, dest)
            finally:
                tmp_name.unlink(missing_ok=True)
        else:
            verify_blob(dest, digest)
        if dest.stat().st_size != size:
            raise ValueError(f"Backup size differs for {digest}")
    # Link, rather than overwrite, the complete immutable index after all disk readbacks.
    with tempfile.NamedTemporaryFile(mode="w", dir=index.parent, delete=False) as out:
        temp_index = Path(out.name)
        json.dump({"schema": 1, "repositories": repos}, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.link(temp_index, index)
    finally:
        temp_index.unlink()
    return {"repositories": len(repos), "blobs": len(sizes), "bytes": sum(sizes.values())}


def restore(archive, index, target, refs=()):
    """Create a runnable, independent Distribution store with original names and tags."""
    repos = json.loads(index.read_bytes())["repositories"]
    wanted = {}
    for ref in refs:
        name, digest = split_ref(ref)
        if digest not in repos[name]["manifests"]:
            raise ValueError(f"Missing archived reference {ref}")
        wanted.setdefault(name, set()).add(digest)
    if target.exists():
        raise ValueError("Restore to a new directory")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        store = Path(tmp) / "registry"
        base = store / "docker/registry/v2"
        def materialize(digest):
            dest = blob_path(base / "blobs", digest)
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(blob_path(archive / "blobs", digest), dest)
                verify_blob(dest, digest)
            return dest

        def link(path, digest):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(digest)

        for name, row in repos.items():
            if not REPO.fullmatch(name):
                raise ValueError("Invalid archived repository")
            if wanted and name not in wanted:
                continue
            repository = base / "repositories" / name
            pending = list(wanted.get(name, row["manifests"]))
            seen = set()
            while pending:
                digest = pending.pop()
                if digest in seen:
                    continue
                seen.add(digest)
                manifest = json.loads(materialize(digest).read_bytes())
                link(repository / "_manifests/revisions/sha256" / digest[7:] / "link", digest)
                for child in descriptors(manifest):
                    sha = child["digest"]
                    if "manifests" in manifest:
                        pending.append(sha)
                    else:
                        if materialize(sha).stat().st_size != child["size"]:
                            raise ValueError(f"Invalid layer size {sha}")
                        link(repository / "_layers/sha256" / sha[7:] / "link", sha)
            for tag, digest in row["tags"].items():
                if digest in seen:
                    if not tag or "/" in tag or tag in {".", ".."}:
                        raise ValueError("Invalid archived tag")
                    tags = repository / "_manifests/tags" / tag
                    link(tags / "current/link", digest)
                    link(tags / "index/sha256" / digest[7:] / "link", digest)
        store.rename(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("capture")
    save.add_argument("--source", required=True, type=Path)
    load = commands.add_parser("restore")
    load.add_argument("--target", required=True, type=Path)
    load.add_argument("--ref", action="append", default=[])
    for cmd in (save, load):
        cmd.add_argument("--archive", required=True, type=Path)
        cmd.add_argument("--index", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "capture":
        print(json.dumps(capture(args.source, args.archive, args.index)))
    else:
        restore(args.archive, args.index, args.target, args.ref)


if __name__ == "__main__":
    main()
