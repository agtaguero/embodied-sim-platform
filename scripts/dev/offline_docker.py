"""Bind a verified OCI base to a local Docker image without contacting a registry."""

import argparse
from contextlib import contextmanager
import errno
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile

if __package__:
    from .offline_oci import open_inputs, resolve_base, verify_layer
else:
    from offline_oci import open_inputs, resolve_base, verify_layer


# The driver may try to resolve a missing name. Never give it a routable registry for these bindings.
LOCAL = "127.0.0.1:0/sim-platform-base"
ENGINE_LOCK = b"\0sim-platform.workstation-image-build.v1"


@contextmanager
def engine_lock(inherited=None):
    """One lock for cooperating builders and base loads within this Linux network namespace."""
    if sys.platform != "linux":
        raise ValueError("Local build locking requires Linux")
    if inherited is not None:
        try:
            guard = socket.fromfd(inherited, socket.AF_UNIX, socket.SOCK_DGRAM)
        except (OSError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid engine reservation descriptor") from exc
        with guard:
            if (guard.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_DGRAM
                    or guard.getsockname() != ENGINE_LOCK):
                raise ValueError("Unrelated engine reservation descriptor")
            yield guard.fileno()
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as guard:
        try:
            guard.bind(ENGINE_LOCK)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            raise BlockingIOError(errno.EAGAIN, "Another local image build is active") from exc
        yield guard.fileno()


def engine_root():
    values = subprocess.check_output(
        ["docker", "info", "--format", "{{.DockerRootDir}}"], text=True, timeout=15).splitlines()
    if len(values) != 1 or not Path(values[0]).is_absolute() or not Path(values[0]).is_dir():
        raise ValueError("Cannot measure the local Docker filesystem")
    return Path(values[0])


def filesystem(path):
    return path.stat().st_dev, shutil.disk_usage(path).free


def load_space(scratch, reserve, limit, overhead, *, prepared=None):
    """Bound the spool and tar, then Docker's staging copy plus expanded layers."""
    root = engine_root()
    device, free = filesystem(root)
    scratch_device, scratch_free = filesystem(scratch)
    identity = root, device, scratch_device
    if prepared is not None and prepared != identity:
        raise ValueError("Docker or scratch filesystem changed during staging")
    # After preparation the tar is already reflected in available space and the spool has closed.
    archive = limit + overhead
    staging = archive + limit if prepared is None else 0
    engine = archive + limit
    if device == scratch_device:
        headroom = max(staging, engine + (archive if prepared is None else 0))
        if min(free, scratch_free) < reserve + headroom:
            raise ValueError("Insufficient shared space for the archive and Docker load")
    elif scratch_free < reserve + staging or free < reserve + engine:
        raise ValueError("Insufficient separate scratch or Docker space for the base image")
    return identity


def local_tag(manifest):
    return LOCAL + ":" + manifest[7:]


def binding(reference, image):
    return {
        "source": reference,
        "manifest": image.manifest,
        "config": image.config,
        "diff_ids": list(image.diff_ids),
        "local_tag": local_tag(image.manifest),
    }


def resolve_bindings(path, checksum, arguments, root):
    inputs, store = open_inputs(path, checksum)
    if store.root != root:
        raise ValueError("The base archive and the selected materials must belong to the same store")
    resolved = {}
    for reference in sorted(set(arguments.values())):
        if reference not in inputs["known_bases"]:
            raise ValueError("Missing pinned base " + reference)
        image = resolve_base(root, reference, inputs["known_bases"][reference])
        resolved[reference] = binding(reference, image)
    return {"inputs_sha256": checksum, "bindings": resolved}


def validate_bindings(data, arguments):
    """Validate a receipt even on a host without the material store."""
    if (not isinstance(data, dict) or data.keys() != {"inputs_sha256", "bindings"}
            or not isinstance(data["inputs_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", data["inputs_sha256"])
            or not isinstance(data["bindings"], dict) or data["bindings"].keys() != set(arguments.values())):
        raise ValueError("Inconsistent local base inventory")
    for ref, item in data["bindings"].items():
        if (not isinstance(item, dict) or item.keys() != {"source", "manifest", "config", "diff_ids", "local_tag"}
                or ref != item["source"] or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", ref)
                or not isinstance(item["diff_ids"], list) or not item["diff_ids"]
                or not all(isinstance(i, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", i)
                           for i in (item["manifest"], item["config"], *item["diff_ids"]))
                or item["local_tag"] != local_tag(item["manifest"])):
            raise ValueError("Invalid local base binding")


def build_contexts(data, arguments):
    """Route FROM through named contexts. A missing context can only fall back to loopback port zero."""
    validate_bindings(data, arguments)
    options, routed, contexts = [], {}, {}
    for key, reference in arguments.items():
        context = "127.0.0.1:0/sim-platform-source@" + reference.partition("@")[2]
        tag = data["bindings"][reference]["local_tag"]
        if contexts.setdefault(context, tag) != tag:
            raise ValueError("Conflicting local image contexts")
        routed[key] = context
    for name, tag in sorted(contexts.items()):
        options.extend(["--build-context", name + "=docker-image://" + tag])
    return options, routed


def require_local_engine():
    host = os.environ.get("DOCKER_HOST")
    if not host or os.environ.get("DOCKER_CONTEXT"):
        host = subprocess.check_output(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True, timeout=15
        ).strip()
    if not host.startswith("unix:///"):
        raise ValueError("Select a local Docker engine on a Unix socket")


def current_builder():
    require_local_engine()
    context = subprocess.check_output(["docker", "context", "show"], text=True, timeout=15).strip()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", context):
        raise ValueError("Select a local Docker context")
    return context


def inspect_local(tag):
    fmt = "{{.Id}} {{.Os}}/{{.Architecture}} {{json .RootFS.Layers}}"
    result = subprocess.run(["docker", "image", "inspect", "--format", fmt, "--", tag],
                            capture_output=True, text=True, timeout=15)
    if result.returncode:
        if re.search(r"no such (image|object)", result.stderr, re.I):
            return None
        raise ValueError("Cannot inspect Docker image " + tag)
    identity, platform, layers = result.stdout.strip().split(" ", 2)
    return identity, platform, json.loads(layers)


def matches(item, *, missing_ok=False):
    tag = item["local_tag"]
    state = inspect_local(tag)
    if state is None and missing_ok:
        return False
    if state != (item["config"], "linux/amd64", item["diff_ids"]):
        raise ValueError("Missing or conflicting local base: " + tag)
    return True


def check_build(data, arguments, tag, local_id):
    for item in data["bindings"].values():
        matches(item)
    parent = arguments["WEB_IMAGE"] if "WEB_IMAGE" in arguments else arguments["PYTHON_IMAGE"]
    prefix = data["bindings"][parent]["diff_ids"]
    result = inspect_local(tag)
    if (not result or result[:2] != (local_id, "linux/amd64") or not isinstance(result[2], list)
            or result[2][:len(prefix)] != prefix):
        raise ValueError("Built image does not descend from the selected local base")


def _member(archive, name, stream, size):
    row = tarfile.TarInfo(name)
    row.size = size
    row.mode = 0o600
    archive.addfile(row, stream)


def write_archive(stream, image, scratch, limit):
    """Convert the verified platform image to Docker's load format, preserving the original config bytes."""
    return write_tagged_archive(stream, image, scratch, limit, local_tag(image.manifest))


def write_tagged_archive(stream, image, scratch, limit, tag):
    """Write one bound image. Only the base loader or a checked build receipt selects the tag."""
    if type(limit) is not int or limit <= 0:
        raise ValueError("Expected a positive tar budget")
    config_name = image.config[7:] + ".json"
    if sha256(image.config_bytes).hexdigest() != image.config[7:]:
        raise ValueError("Changed image configuration")
    total = 0
    entries = []
    with tarfile.open(fileobj=stream, mode="w:") as archive:
        _member(archive, config_name, io.BytesIO(image.config_bytes), len(image.config_bytes))
        for i, ((path, checksum), diff_id) in enumerate(zip(image.layers, image.diff_ids, strict=True)):
            # Never unpack a layer into the host filesystem. Only copy the same bytes that passed verification.
            with tempfile.TemporaryFile(dir=scratch) as expanded:
                size = verify_layer(path, checksum, diff_id, limit - total, output=expanded)
                total += size
                expanded.seek(0)
                name = f"{i}-{diff_id[7:]}/layer.tar"
                _member(archive, name, expanded, size)
                entries.append(name)
        raw = json.dumps([{"Config": config_name, "Layers": entries,
                           "RepoTags": [tag]}], sort_keys=True).encode()
        _member(archive, "manifest.json", io.BytesIO(raw), len(raw))
    return total


def load(image, reference, scratch, reserve, limit):
    if (type(reserve) is not int or reserve < 0 or type(limit) is not int or limit <= 0
            or scratch != scratch.resolve() or not scratch.is_dir()):
        raise ValueError("Use an absolute scratch directory, nonnegative reserve and positive per-image budget")
    require_local_engine()
    item = binding(reference, image)
    with engine_lock() as fd:
        if matches(item, missing_ok=True):
            return dict(item, action="reused", archive_checked=False)
        overhead = len(image.config_bytes) + (len(image.layers) + 4) * 2048 + tarfile.RECORDSIZE
        disks = load_space(scratch, reserve, limit, overhead)
        with tempfile.TemporaryFile(dir=scratch) as bundle:
            size = write_archive(bundle, image, scratch, limit)
            bundle.seek(0)
            # Other Docker tools may not participate in the workstation lock.
            if matches(item, missing_ok=True):
                action = "reused"
            else:
                load_space(scratch, reserve, size, overhead, prepared=disks)
                subprocess.run(["docker", "image", "load"], stdin=bundle, check=True, pass_fds=(fd,))
                action = "loaded"
            matches(item)
    return dict(item, action=action, archive_checked=True, uncompressed_layer_bytes=size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--inputs-sha256", required=True)
    parser.add_argument("--image", required=True, help="Exact upstream reference from known_bases")
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--max-tar-bytes", type=int, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    inputs, store = open_inputs(args.inputs, args.inputs_sha256)
    if args.image not in inputs["known_bases"]:
        parser.error("Base is not in the pinned input manifest")
    image = resolve_base(store.root, args.image, inputs["known_bases"][args.image])
    dest = args.receipt.absolute()
    if (dest != dest.resolve() or dest.exists() or not dest.parent.is_dir()
            or any(dest.is_relative_to(store.root / name) or args.scratch_directory.is_relative_to(store.root / name)
                   for name in ("manifests", "blobs"))):
        parser.error("Select a new receipt and scratch space outside sealed inputs")
    row = load(image, args.image, args.scratch_directory, args.min_free_bytes, args.max_tar_bytes)
    with dest.open("x") as output:
        json.dump({"schema": "sim-platform-local-base.v1", "inputs_sha256": args.inputs_sha256, **row},
                  output, indent=2, sort_keys=True)
        output.write("\n")
    print(row["action"], row["local_tag"], row["config"])


if __name__ == "__main__":
    main()
