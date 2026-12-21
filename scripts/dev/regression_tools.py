"""Optional CLI fixtures for one disposable, read-only regression container. No host execution."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile

from . import offline_oci, plan_image_updates as updates
from .wheel_inputs import copy_digest


LOCK = "scripts/dev/regression-tools-amd64.lock.json"
MOUNT = "/software-tools"
NGINX = {"nginx.bin", "ld-musl-x86_64.so.1", "libpcre2-8.so.0", "libssl.so.3", "libcrypto.so.3", "libz.so.1"}
WRAPPER = b"""#!/bin/sh
exec /software-tools/lib/ld-musl-x86_64.so.1 --library-path /software-tools/lib /software-tools/lib/nginx.bin "$@"
"""


def _create(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o500), "wb")


def _members(stream, directory, wanted, *, mode="r|"):
    """Only copy named regular members to fixed output names. Do not interpret archive paths or links."""
    found = {}
    with tarfile.open(fileobj=stream, mode=mode) as archive:
        for entry in archive:
            if entry.name not in wanted:
                continue
            name, record = wanted[entry.name]
            if (name in found or not entry.isreg() or entry.sparse is not None
                    or not 0 < entry.size == record["bytes"] <= 160 * 2**20):
                raise ValueError("Unexpected software tool member")
            with archive.extractfile(entry) as src, _create(directory / name) as dst:
                digest = copy_digest(src, dst)
                if digest != record["sha256"] or dst.tell() != entry.size:
                    raise ValueError("Wrong software tool payload")
                found[name] = digest
    if len(found) != len(wanted):
        raise ValueError("Missing software tool member")
    return found


def _image(store, bases, source, directory, names):
    ref, members = source["source"], source["members"]
    image = offline_oci.resolve_base(store, ref, bases[ref])
    if image.manifest != source["manifest"] or set(members) != names:
        raise ValueError("Unexpected tool image or file list")
    found = {}
    for n in sorted({v["layer"] for v in members.values()}):
        if type(n) is not int or not 0 <= n < len(image.layers):
            raise ValueError("Invalid tool layer index")
        selected = {row["path"]: (name, row) for name, row in members.items() if row["layer"] == n}
        path, digest = image.layers[n]
        with tempfile.TemporaryFile(dir=directory) as raw:
            offline_oci.verify_layer(path, digest, image.diff_ids[n], 512 * 2**20, output=raw)
            raw.seek(0)
            found.update(_members(raw, directory, selected))
    if set(found) != names:
        raise ValueError("Ambiguous software tool inventory")
    return found


def _lock(root, commit):
    data = updates.git(root, "cat-file", "blob", commit + ":" + LOCK)
    lock = json.loads(data)
    if lock["schema"] != "sim-platform-software-tools.v1" or lock["platform"] != "linux/amd64":
        raise ValueError("Unexpected regression tool lock")
    files = {"helm": lock["helm"]["sha256"], "nginx": sha256(WRAPPER).hexdigest()}
    for key, names in (("node", {"node"}), ("nginx", NGINX)):
        members = lock[key]["members"]
        if set(members) != names:
            raise ValueError("Unexpected software tool inventory")
        files.update({k: row["sha256"] for k, row in members.items()})
    if any(not offline_oci.DIGEST.fullmatch("sha256:" + digest) for digest in files.values()):
        raise ValueError("Invalid software tool digest")
    return lock, dict(lock_sha256=sha256(data).hexdigest(), files=files)


def identity(root, commit):
    """Expected file identities for a completed run, without rereading any archives."""
    return _lock(root, commit)[1]


def stage(root, commit, inputs, directory, reserve):
    """Validate a committed lock, Helm archive and selected web image layers before the test build."""
    lock, expected = _lock(root, commit)
    spec, store = offline_oci.open_inputs(Path(inputs[0]), inputs[1])
    if shutil.disk_usage(directory.parent).free < reserve + 1024**3:
        raise ValueError("Allow a GiB above reserve to stage the software tools")
    directory.mkdir()
    bin_dir, lib_dir = directory / "bin", directory / "lib"
    bin_dir.mkdir()
    lib_dir.mkdir()
    helm = lock["helm"]
    digest = helm["archive"]
    archive = store.root / "blobs/sha256" / digest[:2] / digest
    if (not offline_oci.DIGEST.fullmatch("sha256:" + digest) or archive.resolve() != archive
            or not archive.is_file() or not 0 < archive.stat().st_size == helm["size"] <= 64 * 2**20):
        raise ValueError("Missing or invalid Helm archive")
    with archive.open("rb") as src, tempfile.TemporaryFile(dir=directory) as snapshot:
        if copy_digest(src, snapshot) != digest:
            raise ValueError("Helm archive differs from the software lock")
        snapshot.seek(0)
        files = _members(snapshot, bin_dir, {helm["member"]: ("helm", helm)}, mode="r|gz")
    files.update(_image(store.root, spec["known_bases"], lock["node"], bin_dir, {"node"}))
    files.update(_image(store.root, spec["known_bases"], lock["nginx"], lib_dir, NGINX))
    with _create(bin_dir / "nginx") as wrapper:
        wrapper.write(WRAPPER)
    files["nginx"] = sha256(WRAPPER).hexdigest()
    if files != expected["files"]:
        raise ValueError("Staged software tools differ from the committed lock")
    return expected
