"""Turn a classic Docker build into a verified local OCI layout. Never contact a registry."""

import argparse
from contextlib import contextmanager
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

if __package__:
    from . import candidate_store_budget as budget, local_build_inventory, offline_docker, offline_oci, release_oci
    from .release_registry import DIGEST
else:
    import candidate_store_budget as budget
    import local_build_inventory
    import offline_docker
    import offline_oci
    import release_oci
    from release_registry import DIGEST


PLATFORM = {"os": "linux", "architecture": "amd64"}
MARKER = budget.MARKER
TYPE = "application/vnd.oci.image."
MEDIA = {"config": TYPE + "config.v1+json", "layer": TYPE + "layer.v1.tar+gzip", "manifest": TYPE + "manifest.v1+json"}


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def directory(path, *, create=False):
    if path != path.resolve():
        raise ValueError("Expected an absolute directory without symlinks")
    if create:
        path.mkdir(exist_ok=True)
    if not path.is_dir():
        raise ValueError("Missing storage directory")
    return path


def store_root(path, *, initialize=False, pending=None):
    directory(path)
    marker = path / MARKER
    if initialize and all(p == pending for p in path.iterdir()):
        with marker.open("xb") as output:
            output.write(b"1\n")
    if (marker.is_symlink() or not marker.is_file() or marker.stat().st_size != 2
            or marker.read_bytes() != b"1\n"):
        raise ValueError("Select an empty directory or a dedicated local candidate store")
    return path


def ordinary(path):
    if path != path.resolve() or not path.is_file():
        raise ValueError("Expected an ordinary local file without symlinks")
    return path


def digest_file(path):
    total = sha256()
    with ordinary(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            total.update(block)
    return "sha256:" + total.hexdigest()


def descriptor(path, kind):
    return {"mediaType": MEDIA[kind], "size": path.stat().st_size, "digest": digest_file(path)}


def check_config(raw, receipt, diff_ids):
    if len(raw) > release_oci.MAX_JSON or release_oci.checksum(raw) != receipt["local_id"]:
        raise ValueError("Configuration does not match the local image ID")
    config = json.loads(raw)
    runtime = config["config"]
    if (not offline_oci._amd64(config)
            or config["rootfs"]["type"] != "layers" or config["rootfs"]["diff_ids"] != list(diff_ids)
            or (runtime.get("Labels") or {}).get("org.opencontainers.image.revision") != receipt["source_commit"]
            or runtime.get("User") != "1000:1000"):
        raise ValueError("Unexpected platform, root filesystem, revision or user in the built image")
    if "local_bases" in receipt:
        bases = receipt["base_images"]
        offline_docker.validate_bindings(receipt["local_bases"], bases)
        ref = bases["WEB_IMAGE" if receipt["role"] == "web" else "PYTHON_IMAGE"]
        base = receipt["local_bases"]["bindings"][ref]["diff_ids"]
        if list(diff_ids[:len(base)]) != base:
            raise ValueError("Export does not start with the selected base layers")


def validate_identity(receipt):
    role = receipt["role"]
    if ("build_check" in receipt or not DIGEST.fullmatch(receipt["local_id"])
            or not re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", role)
            or not re.fullmatch("[a-f0-9]{40}", receipt["source_commit"])
            or not re.fullmatch("sim-platform-build/" + role + r":build-[0-9]{8}-g"
                                + receipt["source_commit"][:12] + "-[0-9a-f]{12}", receipt["local_tag"])):
        raise ValueError("Expected a normal local build with a pinned config ID")


def _convert(stream, work, receipt, diff_ids, limit):
    """Read only config and known layer blobs from Docker's OCI-capable save stream, never extract a path."""
    config = receipt["local_id"]
    if (not diff_ids or len(diff_ids) > 512 or config in diff_ids or any(not DIGEST.fullmatch(x) for x in diff_ids)):
        raise ValueError("Expected an ordered list of image layer digests")
    required = {config, *diff_ids}
    found, total = {}, 0
    with tarfile.open(fileobj=stream, mode="r|", bufsize=1024 * 1024) as bundle:
        for number, member in enumerate(bundle):
            total += member.size
            if member.size < 0 or total > limit or number >= 4096:
                raise ValueError("Docker save exceeds the declared size or member budget")
            if member.isdir():
                continue
            if not member.isreg() or member.sparse is not None:
                raise ValueError("Unexpected link or special file in Docker export")
            if not re.fullmatch("blobs/sha256/[0-9a-f]{64}", member.name):
                continue
            key = "sha256:" + member.name.split("/")[-1]
            if key not in required:
                continue
            if key in found:
                raise ValueError("Duplicate Docker image object")
            path = work / key[7:]
            with bundle.extractfile(member) as source:
                if key == config:
                    raw = source.read(release_oci.MAX_JSON + 1)
                    check_config(raw, receipt, diff_ids)
                    path.write_bytes(raw)
                else:
                    h = sha256()
                    with path.open("xb") as dest, gzip.GzipFile(
                        filename="", mode="wb", fileobj=dest, mtime=0, compresslevel=1
                    ) as packed:
                        while block := source.read(1024 * 1024):
                            h.update(block)
                            packed.write(block)
                    if not member.size or "sha256:" + h.hexdigest() != key:
                        raise ValueError("Raw Docker layer differs from its expected diff ID")
            found[key] = descriptor(path, "config" if key == config else "layer")
    if found.keys() != required:
        raise ValueError("Docker save did not provide the configuration and all raw layer blobs")
    manifest = {"schemaVersion": 2, "mediaType": MEDIA["manifest"], "config": found[config],
                "layers": [found[k] for k in diff_ids]}
    path = work / "manifest.json"
    path.write_bytes(encode(manifest))
    selected = {**descriptor(path, "manifest"), "platform": PLATFORM}
    files = {obj["digest"]: work / key[7:] for key, obj in found.items()}
    files[selected["digest"]] = path
    return selected, files


def _verify_shared(root, files, existing):
    blobs = root / "blobs/sha256"
    # Verify every existing object first. A late collision must not leave earlier new blobs behind.
    for digest, path in files.items():
        key = digest[7:]
        if key in existing:
            shared = blobs / key[:2] / key
            if ordinary(shared).stat().st_size != path.stat().st_size or digest_file(shared) != digest:
                raise ValueError("Existing candidate object has conflicting content")


def _link_layout(blobs, layout, destination, files, existing):
    """Prepare private aliases first, then publish under the store lock. Never retract an existing object."""
    local = directory(directory(layout / "blobs", create=True) / "sha256", create=True)
    pending = []
    for digest, path in files.items():
        key = digest[7:]
        shared = directory(blobs / key[:2], create=True) / key
        alias = local / key
        if key in existing:
            os.link(shared, alias)
        else:
            os.link(path, alias)
            pending.append((path, alias, shared))
    added = []
    try:
        for path, alias, shared in pending:
            os.link(path, shared)
            added.append((path, alias, shared, path.lstat()))
        layout.rename(destination)
    except (OSError, KeyboardInterrupt):
        # After a successful rename even a late error must leave the public layout usable.
        # On uncertainty leave the object visible to inventory for a separate review.
        for path, alias, shared, stamp in reversed(added):
            try:
                if os.path.lexists(destination):
                    break
                if any(p.resolve() != p for p in (path, alias, shared)):
                    continue
                current = shared.lstat()
                if (stamp.st_nlink == current.st_nlink == 3 and current.st_size == stamp.st_size
                        and current.st_ctime_ns == stamp.st_ctime_ns
                        and all(os.path.samestat(current, row) for row in (stamp, path.lstat(), alias.lstat()))):
                    shared.unlink()
            except (OSError, RuntimeError):
                continue
        raise


def _publish(root, work, receipt, selected, files, before):
    """Keep one inode per compressed digest, with a regular self-contained OCI directory per image."""
    blobs = root / "blobs/sha256"
    metadata = {
        "oci-layout": encode({"imageLayoutVersion": "1.0.0"}),
        "index.json": encode({"schemaVersion": 2, "mediaType": TYPE + "index.v1+json", "manifests": [selected]}),
    }
    destination = root / "manifests" / receipt["role"] / selected["digest"][7:]
    if destination.is_symlink():
        raise ValueError("Indirect OCI destination")
    if (receipt["role"], destination.name) in before.layouts:
        directory(destination)
        if any(ordinary(destination / f).read_bytes() != raw for f, raw in metadata.items()):
            raise ValueError("Existing candidate layout has conflicting metadata")
        for digest in files:
            key = digest[7:]
            if not ordinary(destination / "blobs/sha256" / key).samefile(blobs / key[:2] / key):
                raise ValueError("Existing candidate layout has conflicting content")
    else:
        if destination.exists():
            raise ValueError("Candidate layout changed during sealing")
        directory(directory(root / "blobs", create=True) / "sha256", create=True)
        directory(directory(root / "manifests", create=True) / receipt["role"], create=True)
        layout = directory(work / "layout", create=True)
        for filename, raw in metadata.items():
            (layout / filename).write_bytes(raw)
        _link_layout(blobs, layout, destination, files, before.objects)
    return dict(receipt, schema="sim-platform-image-receipt.v1", manifest_digest=selected["digest"], local_oci=MARKER)


def _budget(root, limit, reserve):
    if type(limit) is not int or limit <= 0 or type(reserve) is not int or reserve < 0:
        raise ValueError("Require a positive export byte limit and nonnegative store reserve")
    if shutil.disk_usage(directory(root)).free < reserve + limit + limit // 64 + 16 * 2**20:
        raise ValueError("Insufficient candidate storage for input budget, gzip overhead and reserve")


def inventory(root, limits=None, *, targets=None):
    with budget.locked(root):
        # A first export can be interrupted before the marker exists. Report only its
        # scratch names in that case, without entering them or claiming the directory.
        initialized = any(not p.name.startswith(".seal-") for p in root.iterdir())
        if initialized:
            store_root(root)
        snapshot = budget.scan(root)
        result = dict(snapshot.report(limits), initialized=initialized)
        if targets is not None:
            result["batch"] = snapshot.layout_demand(targets, limits)
            result["blockers"] = sorted(set(result["blockers"] + result["batch"]["blockers"]))
        return result


def seal(root, receipt, limit, reserve, *, limits=None):
    """Read an immutable ID with the builder's local engine. Do not create tags or run any image."""
    if (receipt.get("schema") != "sim-platform-local-image.v1"
            or "manifest_digest" in receipt or "local_oci" in receipt):
        raise ValueError("Only a local build receipt can be sealed")
    validate_identity(receipt)
    if limits is not None:
        budget.validate(limits)
    with budget.locked(root, write=True):
        return _seal(root, receipt, limit, reserve, limits)


def _seal(root, receipt, limit, reserve, limits):
    _budget(root, limit, reserve)
    initialized = any(root.iterdir())
    if initialized:
        store_root(root)
    before = budget.scan(root)
    issues = before.report()["blockers"]
    if issues:
        raise ValueError("Review candidate inventory before sealing: " + ", ".join(issues))
    before.check_layout_room(receipt["role"], receipt["local_id"], limits)
    offline_docker.require_local_engine()
    state = offline_docker.inspect_local(receipt["local_tag"])
    if not state or state[:2] != (receipt["local_id"], "linux/amd64"):
        raise ValueError("Missing or changed local build")
    with tempfile.TemporaryDirectory(dir=root, prefix=".seal-") as pending:
        work = Path(pending)
        command = ["docker", "image", "save", receipt["local_id"]]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as child:
            try:
                selected, files = _convert(child.stdout, work, receipt, state[2], limit)
                # Consume tar padding before checking docker save's exit status.
                while child.stdout.read(1024 * 1024):
                    pass
            finally:
                child.stdout.close()
            if child.wait():
                raise ValueError("Docker image save failed")
        before.admit(receipt["role"], selected, files, limits)
        _verify_shared(root, files, before.objects)
        if offline_docker.inspect_local(receipt["local_tag"]) != state:
            raise ValueError("Local tag changed during export")
        if (not initialized and any(p != work for p in root.iterdir())) or budget.scan(root, pending=work) != before:
            raise ValueError("Candidate store changed during export")
        if shutil.disk_usage(root).free < reserve:
            raise ValueError("Insufficient candidate storage reserve after export")
        store_root(root, initialize=not initialized, pending=work)
        return _publish(root, work, receipt, selected, files, before)


class StoredImage:
    """A read-only single-platform source for the existing digest-preserving copier."""

    url = None

    def __init__(self, root, receipt):
        role = receipt["role"]
        digest = receipt["manifest_digest"]
        if (receipt.get("schema") != "sim-platform-image-receipt.v1" or not DIGEST.fullmatch(digest)
                or receipt.get("local_oci") != MARKER):
            raise ValueError("Select a sealed local OCI build")
        validate_identity(receipt)
        self.source = "sim-platform-build/" + role
        self.image = offline_oci.resolve_base(
            store_root(root), self.source + "@" + digest,
            {"batch": role, "location": digest[7:], "manifest": digest},
        )
        if self.image.manifest != digest or self.image.config != receipt["local_id"]:
            raise ValueError("Unexpected local candidate configuration")
        check_config(self.image.config_bytes, receipt, self.image.diff_ids)
        directory_path = root / "manifests" / role / digest[7:] / "blobs/sha256"
        manifest = ordinary(directory_path / digest[7:])
        if manifest.stat().st_size > release_oci.MAX_JSON:
            raise ValueError("Oversized local image manifest")
        self.raw = manifest.read_bytes()
        if release_oci.checksum(self.raw) != digest or json.loads(self.raw)["mediaType"] != MEDIA["manifest"]:
            raise ValueError("Inconsistent local image manifest")
        self.blobs = {"sha256:" + key: path for path, key in self.image.layers}
        self.blobs[self.image.config] = directory_path / self.image.config[7:]

    def manifest(self, repo, digest):
        if (repo, digest) != (self.source, self.image.manifest):
            raise ValueError("Unexpected local candidate source or manifest")
        return digest, MEDIA["manifest"], self.raw

    @contextmanager
    def open_blob(self, repo, digest, size):
        if (repo != self.source or digest not in self.blobs
                or ordinary(self.blobs[digest]).stat().st_size != size):
            raise ValueError("Unregistered or changed local candidate blob")
        with self.blobs[digest].open("rb") as stream:
            yield stream

    def verify(self, limit):
        return offline_oci.inspect_image(self.image, max_tar_bytes=limit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--max-tar-bytes", type=int, required=True)
    parser.add_argument("--min-free-bytes", type=int)
    parser.add_argument("--limits", nargs=2, metavar=("FILE", "SHA256"), help="Pinned whole-store and role budgets")
    parser.add_argument("--output", type=Path, help="New sealed build receipt, outside the store")
    parser.add_argument("--verify", action="store_true", help="Verify a sealed receipt and its OCI layers, without Docker")
    args = parser.parse_args()
    if not args.verify and local_build_inventory.pending_receipt(args.receipt):
        parser.error("An unconfirmed private build receipt cannot be sealed")
    with ordinary(args.receipt.absolute()).open("rb") as stream:
        raw = stream.read(release_oci.MAX_JSON + 1)
    if len(raw) > release_oci.MAX_JSON or sha256(raw).hexdigest() != args.receipt_sha256:
        parser.error("Check the receipt size and independent digest")
    receipt = json.loads(raw)
    if args.verify:
        if args.output is not None or args.min_free_bytes is not None or args.limits is not None:
            parser.error("Verification does not write an output")
        with budget.locked(args.store):
            print(json.dumps(StoredImage(args.store, receipt).verify(args.max_tar_bytes), sort_keys=True))
        return
    if not args.output or args.min_free_bytes is None:
        parser.error("Sealing requires --output and --min-free-bytes")
    dest = args.output.absolute()
    if dest != dest.resolve() or dest.exists() or not dest.parent.is_dir() or dest.is_relative_to(args.store):
        parser.error("Select a new receipt path outside the store")
    try:
        limits = budget.read_limits(args.limits)
        result = seal(args.store, receipt, args.max_tar_bytes, args.min_free_bytes, limits=limits)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    StoredImage(args.store, result)
    with dest.open("x") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(result["role"], result["manifest_digest"])


if __name__ == "__main__":
    main()
