"""Preview, copy or verify locked linux/amd64 workstation materials without installing or running them.

Preview checks paths and sizes only. It lists missing artifacts and exits 1 if any are absent.
"""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tarfile

from . import release_oci as oci, run_candidate_tool, transfer_build_inputs
from .build_capability_image import linux_wheel_candidate
from .wheel_inputs import copy_digest


ROOT = Path(__file__).resolve().parents[2]
PLATFORM = "linux/amd64"
TOOLS = "manifests/host-tools/catalog.json"


def _encode(document):
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode()


def _document(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate field in workstation input: " + path.name)
        return result

    return json.loads(_read(path, _status(path)), object_pairs_hook=unique)


def _lock(name, schema):
    data = _document(ROOT / "scripts/dev" / (name + "-amd64.lock.json"))
    if data["platform"] != PLATFORM or data["schema"] != schema:
        raise ValueError("Unexpected workstation lock: " + name)
    return data


def _tools(wheels, include):
    """Pin all five ZIP inputs even when the preview interpreter has a built-in TOML parser."""
    packages = {}
    for lock, names in (("local", ("packaging", "tomli", "pyyaml")), ("postgres", ("psycopg", "typing-extensions"))):
        path = ROOT / "config/requirements" / (lock + ".lock.txt")
        packages.update(run_candidate_tool.inputs(_read(path, _status(path)), names))
    if wheels.keys() != packages.keys():
        raise ValueError("Expected exactly the workstation tool wheels")
    items, objects = {}, {}
    for name, (version, allowed) in packages.items():
        row = wheels[name]
        filename, digest, size = row["filename"], row["sha256"], row["bytes"]
        if name == "pyyaml":
            matches = (filename.lower().startswith(f"pyyaml-{version}-cp310-cp310-") and filename.endswith(".whl")
                       and linux_wheel_candidate(filename, "3.10"))
        else:
            matches = filename == f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
        if not matches or digest not in allowed or size > 2 << 20:
            raise ValueError("Wrong workstation tool wheel: " + name)
        objects[digest] = dict(path=include(filename, digest, size), bytes=size)
        items[name] = dict(state="cached", kind="wheel", filename=filename, blob_sha256=digest, expected_sha256=digest)
    return _encode(dict(schema="sim-local.materials-catalog.v1", batch="host-tools", items=items, objects=objects))


def select(include_device_chart, *, include_device_image=False):
    """Only the checkout supplies names and expected identities. Never enumerate the source store."""
    boot = _lock("workstation-boot", "sim-platform-workstation-boot.v1")
    services = _lock("regression-services", "sim-platform-regression-services.v1")["services"]
    helm = _lock("regression-tools", "sim-platform-software-tools.v1")["helm"]
    images = _document(ROOT / "config/kubernetes/images/catalog.json")
    artifacts, files, sizes, manifests = {}, {}, {}, {}

    def include(name, digest, size):
        if (not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._+-]*", name) or name in artifacts
                or not re.fullmatch("[a-f0-9]{64}", digest) or type(size) is not int or size <= 0
                or sizes.setdefault(digest, size) != size):
            raise ValueError("Invalid or conflicting workstation file: " + name)
        path = artifacts[name] = f"blobs/sha256/{digest[:2]}/{digest}"
        files[path] = digest
        return path

    archive = Path(helm["url"]).name
    if helm["size"] > 64 * 2**20:
        raise ValueError("Helm archive exceeds the regression size limit")
    checksums = {"sha256sum-amd64.txt": ["k3s", "k3s-airgap-images-amd64.tar.zst"], archive + ".sha256sum": [archive]}
    if boot["files"].keys() != {*checksums, *checksums["sha256sum-amd64.txt"], "install.sh"}:
        raise ValueError("Incomplete or unexpected K3s or Helm inputs")
    for name, row in boot["files"].items():
        include(name, row["sha256"], row["bytes"])
    include_device_chart = include_device_chart or include_device_image
    if include_device_chart:
        chart = boot["device_chart"]
        if (len(chart) != 2 or "index.yaml" not in chart
                or not any(re.fullmatch(r"nvidia-device-plugin-\d+\.\d+\.\d+\.tgz", name) for name in chart)):
            raise ValueError("Expected the device plugin Chart and index only")
        for name, row in chart.items():
            include(name, row["sha256"], row["bytes"])
    include(archive, helm["archive"], helm["size"])
    registry = services["distribution"]
    include(Path(registry["url"]).name, registry["archive_sha256"], registry["archive_bytes"])
    locked_images = {role: services[role] for role in ("postgres", "seaweedfs")}
    if include_device_image:
        plugin = boot["device_image"]
        version = plugin["tag"]
        if (plugin["repository"] != "nvcr.io/nvidia/k8s-device-plugin"
                or not re.fullmatch(r"v\d+\.\d+\.\d+", version)
                or f"nvidia-device-plugin-{version[1:]}.tgz" not in chart
                or not re.fullmatch(r"[a-f0-9]{40}", plugin["source_commit"])
                or not oci.DIGEST.fullmatch(plugin["manifest"])):
            raise ValueError("Expected the matching NVIDIA device plugin image and Chart")
        locked_images["nvidia-device-plugin"] = plugin
    for role, row in locked_images.items():
        if ((role != "nvidia-device-plugin" and images[role]["digest"] != "sha256:" + row["index_sha256"])
                or not oci.DIGEST.fullmatch(row["manifest"])):
            raise ValueError("Service lock differs from the registered image: " + role)
        manifests[role] = row["manifest"]
        for kind in ("archive", "index"):
            include(role + "." + kind, row[kind + "_sha256"], row[kind + "_bytes"])

    catalog = _tools(boot["wheels"], include)
    pin = files[TOOLS] = sha256(catalog).hexdigest()
    sizes[pin] = len(catalog)
    selection = dict(schema="sim-platform-workstation-kit.v1", platform=PLATFORM, device_chart=include_device_chart,
                     artifacts=artifacts, checksums=checksums, manifests=manifests, files=files, object_bytes=sizes,
                     unique_bytes=sum(sizes.values()), tools_catalog=TOOLS, tools_catalog_sha256=pin)
    if include_device_image:
        selection["device_image"] = {k: plugin[k] for k in ("repository", "tag", "source_commit", "manifest")}
    return selection, catalog


def _status(path, size=None):
    if path != path.resolve():
        raise ValueError("Indirect workstation input: " + path.name)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or (size is not None and info.st_size != size):
        raise ValueError("Unexpected workstation file type or size: " + path.name)
    return info


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _opened(path, info):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(info):
            raise ValueError("Workstation file changed before reading: " + path.name)
        yield stream
        if _stamp(os.fstat(stream.fileno())) != _stamp(info):
            raise ValueError("Workstation file changed during reading: " + path.name)


def _read(path, info):
    if info is None or info.st_size > oci.MAX_JSON:
        raise ValueError("Missing or oversized workstation metadata: " + path.name)
    with _opened(path, info) as stream:
        data = stream.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise ValueError("Changed workstation metadata: " + path.name)
    return data


def _metadata(store, selection, observed):
    """Use the same pinned small byte strings for release checks and transfer."""
    snapshots, images = {}, {}
    files, artifacts = selection["files"], selection["artifacts"]

    def read(name):
        path = artifacts[name]
        data = snapshots[path] = _read(store / path, observed[path])
        return data, files[path]

    for checksum, names in selection["checksums"].items():
        data, pin = read(checksum)
        if sha256(data).hexdigest() != pin:
            raise ValueError("Workstation digest mismatch: " + checksum)
        listed = {}
        for line in data.decode().splitlines():
            digest, name = line.split("  ")
            if name in listed:
                raise ValueError("Duplicate checksum entry: " + checksum)
            listed[name] = digest
        if any(listed.get(name) != files[artifacts[name]] for name in names):
            raise ValueError("Release checksum mismatch: " + checksum)
    for role, expected in selection["manifests"].items():
        data, pin = read(role + ".index")
        selected = oci.descriptor(data.decode(), {"digest": "sha256:" + pin}, PLATFORM)
        if selected["digest"] != expected:
            raise ValueError("Unexpected linux/amd64 manifest: " + role)
        images.setdefault(artifacts[role + ".archive"], []).append((role, selected))
    return snapshots, images


def _verify(store, selection, raw, catalog, observed):
    # Do not interpret any path or digest from the received transfer or catalog.
    for path, expected in (("transfer.json", raw), (TOOLS, catalog)):
        observed[path] = _status(store / path, len(expected))
        if _read(store / path, observed[path]) != expected:
            raise ValueError("Workstation metadata differs from selection: " + path)
    snapshots, images = _metadata(store, selection, observed)
    for path, digest in selection["files"].items():
        if path == TOOLS or path in snapshots:
            continue
        with _opened(store / path, observed[path]) as stream:
            if copy_digest(stream) != digest:
                raise ValueError("Workstation digest mismatch: " + digest)
            # The outer digest alone cannot prove that the archive contains the
            # selected child. Use the same open file without extracting any members.
            for role, selected in images.get(path, ()):
                stream.seek(0)
                try:
                    with tarfile.open(fileobj=stream, mode="r:") as archive:
                        oci.Archive(archive, selected, role).verify()
                except (AttributeError, KeyError, tarfile.TarError, TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid OCI archive for {role}: {exc}") from exc
    # A long hash pass must not certify a directory whose earlier files have since been replaced.
    for path, before in observed.items():
        current = _status(store / path, before.st_size)
        if current is None or _stamp(current) != _stamp(before):
            raise ValueError("Workstation file changed during verification: " + path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--store", type=Path, required=True, help="Absolute materials directory")
    parser.add_argument("--include-device-chart", action="store_true", help="Add the Chart and index, no GPU image")
    parser.add_argument("--include-device-image", action="store_true",
                        help="Also include the matching NVIDIA Chart, upstream index and offline linux/amd64 image")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--destination", type=Path, help="New private directory for materials/")
    mode.add_argument("--verify", action="store_true", help="Check the transferred materials against the locks")
    parser.add_argument("--min-free-bytes", type=int, help="Free space to retain on the destination filesystem")
    parser.add_argument("--selection-sha256", help="Independent digest from a matching preview")
    args = parser.parse_args(argv)
    copy = args.destination is not None
    if copy != (args.min_free_bytes is not None):
        parser.error("Supply --destination and --min-free-bytes together")
    if (copy or args.verify) != (args.selection_sha256 is not None):
        parser.error("Supply --selection-sha256 only and always for copy or verification")
    try:
        store = args.store
        if not store.is_absolute() or store != store.resolve() or not store.is_dir():
            raise ValueError("Expected an absolute materials directory without symlinks")
        selection, catalog = select(args.include_device_chart, include_device_image=args.include_device_image)
        raw = _encode(selection)
        pin = sha256(raw).hexdigest()
        if (copy or args.verify) and args.selection_sha256 != pin:
            raise ValueError("Workstation selection changed since preview")
        observed = {path: _status(store / path, selection["object_bytes"][digest])
                    for path, digest in selection["files"].items() if path != TOOLS}
        missing = sorted(name for name, path in selection["artifacts"].items() if observed[path] is None)
        if missing and (copy or args.verify):
            raise ValueError("Missing workstation files: " + ", ".join(missing))
        if copy:
            snapshots, _ = _metadata(store, selection, observed)
            generated = {TOOLS: catalog, **snapshots}
            transfer_build_inputs._transfer(ROOT, store, selection, None, raw, args.destination, args.min_free_bytes,
                                            generated=generated)
        elif args.verify:
            _verify(store, selection, raw, catalog, observed)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    report = dict(selection=selection, selection_sha256=pin, missing=missing, copied=copy, verified=args.verify)
    print(json.dumps(report, sort_keys=True))
    return int(bool(missing))


if __name__ == "__main__":
    raise SystemExit(main())
