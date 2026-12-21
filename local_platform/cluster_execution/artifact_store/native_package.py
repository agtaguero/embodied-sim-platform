"""Versioned data-only inputs for registered simulation and demonstration tasks."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import tempfile
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from local_platform.cluster_execution.artifacts import file_identity, relative
from .source_layout import ROOT, mount_paths
from . import libero_inputs, maniskill_inputs, robocasa_inputs, robodojo_inputs, robotwin_inputs, simpler_inputs
from local_platform.native.content import digest
from local_platform.robocasa_assets import MAX_MANIFEST_BYTES, TREES


def _records(definition, task, read):
    if definition.get("benchmark_id") == "robodojo":
        return robodojo_inputs.records(task, read)
    if definition.get("benchmark_id") == "simpler":
        return simpler_inputs.records(read)
    if definition.get("benchmark_id") == "robotwin":
        return robotwin_inputs.records(read, task["layout"])
    if definition.get("benchmark_id") == "libero":
        return libero_inputs.records(definition, task, read)
    if definition.get("benchmark_id") == "maniskill":
        return maniskill_inputs.records(definition)
    files = {}

    def add(name, size, checksum):
        relative(name)
        if (name in files or size is not None and (type(size) is not int or size < 0)
                or not isinstance(checksum, str) or len(checksum) != 64
                or any(c not in "0123456789abcdef" for c in checksum)):
            raise ValueError("Invalid file in the pinned native source index")
        files[name] = (size, checksum)

    def record(name, expected):
        raw = read(name, MAX_MANIFEST_BYTES)
        if sha256(raw).hexdigest() != expected:
            raise ValueError("Native source metadata differs from its registered SHA256: " + name)
        add(name, len(raw), expected)
        return json.loads(raw)

    if definition.get("benchmark_id") != "robocasa":
        provenance = record("prepared/input/provenance.json", task["input_provenance_sha256"])
        robocasa_inputs.verify_provenance(definition, task, provenance)
        add("prepared/input/source.hdf5", provenance["size_bytes"], task["input_sha256"])
        add("prepared/prepared.hdf5", None, task["prepared"]["sha256"])
        source = record("demonstrations/manifest.json", provenance["source_identity"]["manifest_sha256"])
        if (source["source"] != definition["source"]
                or digest(source["index"]) != definition["source"]["source_index_sha256"]):
            raise ValueError("Official demonstration index differs from its registered identity")
        for row in source["index"]["files"]:
            add("demonstrations/data/" + relative(row["path"]), row["size_bytes"], row["sha256"])
    assets = record("inventory/assets-manifest.json", task["assets_manifest_sha256"])
    if assets["links"] or assets["file_count"] != len(assets["files"]) or set(assets["trees"]) != set(TREES):
        raise ValueError("Native source packages require complete ordinary registered asset trees")
    for row in assets["files"]:
        if row["tree"] not in TREES:
            raise ValueError("Unknown native asset tree")
        add(row["tree"] + "/" + relative(row["relative_path"]), row["size_bytes"], row["sha256"])
    return files


def _read_bounded(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Native source metadata exceeds its byte limit")
    return data


def _copy_verified(reader, writer, expected, size, name):
    checksum = sha256()
    count = 0
    for block in iter(lambda: reader.read(1024 * 1024), b""):
        count += len(block)
        if count > size:
            raise ValueError("Native input grew while copying: " + name)
        checksum.update(block)
        writer.write(block)
    if count != size or checksum.hexdigest() != expected:
        raise ValueError("Native input differs from its registered size or digest: " + name)


def prepare(runtime_root, task_layout, destination, binding, *, assets_manifest=None):
    """Check each original byte against the registered files and create one new ZIP."""
    root, destination = Path(runtime_root).resolve(strict=True), Path(destination).absolute()
    mounts = mount_paths(*binding)
    if destination.exists() or destination.resolve().is_relative_to(root):
        raise ValueError("Choose a new private package outside the native installation")

    if assets_manifest is not None and binding[0].get("benchmark_id") != "robocasa":
        raise ValueError("An external asset manifest requires the registered RoboCasa evaluation layout")

    def source(name):
        area, path = relative(name).split("/", 1)
        # Only the pinned metadata may live elsewhere. Asset paths always come from the local mount map.
        if assets_manifest is not None and name == "inventory/assets-manifest.json":
            local = Path(assets_manifest).absolute()
        else:
            local = root / mounts[area] / path
        if local.resolve(strict=True) != local or not local.is_file():
            raise ValueError("Registered native input must be an ordinary contained file: " + name)
        return local

    benchmark = binding[0].get("benchmark_id")
    index = None
    if benchmark == "libero":
        index = libero_inputs.index_bytes(root, *binding)
    elif benchmark == "simpler":
        index = simpler_inputs.index_bytes(root)
    elif benchmark == "robotwin":
        index = robotwin_inputs.index_bytes(root, binding[1]["layout"])

    def input_stream(name):
        if index is not None and name == libero_inputs.INDEX:
            return BytesIO(index)
        if benchmark == "robotwin":
            return robotwin_inputs.stream(root, name)
        return source(name).open("rb")

    def read(name, limit):
        with input_stream(name) as stream:
            return _read_bounded(stream, limit)

    files = _records(*binding, read)
    expanded = 0
    with tempfile.NamedTemporaryFile(dir=destination.parent) as pending:
        with ZipFile(pending, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
            for name, (size, checksum) in sorted(files.items()):
                actual_size = size if benchmark == "robotwin" else (
                    len(index) if index is not None and name == libero_inputs.INDEX else source(name).stat().st_size)
                if size is not None and size != actual_size:
                    raise ValueError("On-disk native input differs from its registered size: " + name)
                with input_stream(name) as reader, archive.open(name, "w", force_zip64=True) as writer:
                    _copy_verified(reader, writer, checksum, actual_size, name)
                expanded += actual_size
        pending.flush()
        os.fsync(pending.fileno())
        os.link(pending.name, destination)
    return {"layout": task_layout, "file_count": len(files), "expanded_bytes": expanded,
            "archive": file_identity(destination)}


def unpack(path, destination, binding, deadline_check, registered, *, runtime_root=None):
    """Verify the pinned native index before making a complete source tree visible."""
    mounts = mount_paths(*registered)
    destination = Path(destination)
    if destination.is_symlink():
        raise ValueError("Native source staging root may not be a link")
    with ZipFile(path) as archive:
        members = archive.infolist()
        if (len(members) != binding["file_count"]
                or sum(m.file_size for m in members) != binding["expanded_bytes"]):
            raise ValueError("Native input exceeds its frozen expansion budget")
        by_name = {}
        for m in members:
            name = relative(m.filename)
            index = registered[0].get("benchmark_id") in {"libero", "robotwin", "simpler"} and name == libero_inputs.INDEX
            if (name in by_name or (name.partition("/")[0] not in mounts and not index)
                    or stat.S_IFMT(m.external_attr >> 16) not in {0, stat.S_IFREG} or m.flag_bits & 1
                    or m.compress_type not in {ZIP_STORED, ZIP_DEFLATED}):
                raise ValueError("Native source member must be an ordinary registered file")
            by_name[name] = m

        def read(name, limit):
            member = by_name.get(name)
            if member is None or member.file_size > limit:
                raise ValueError("Invalid native source metadata declaration")
            with archive.open(member) as stream:
                return _read_bounded(stream, limit)

        files = _records(*registered, read)
        if files.keys() != by_name.keys():
            raise ValueError("Native source archive differs from its complete registered file set")
        executable = simpler_inputs.EXECUTABLE_ASSETS if registered[0].get("benchmark_id") == "simpler" else ()
        derived = (robodojo_inputs.derived(files, read, runtime_root or os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", ROOT))
                   if registered[0].get("benchmark_id") == "robodojo" else {})
        overrides = (robotwin_inputs.relocated_configs(files, read, runtime_root or os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", "/app"))
                     if registered[0].get("benchmark_id") == "robotwin" else {})
        if destination.exists():
            if any(not (destination / name).stat().st_mode & stat.S_IXUSR for name in executable):
                raise ValueError("Staged native asset mode differs from its registered checkout")
            from local_platform.cluster_execution.artifact_store.materialize import verify_tree
            expected = [{"path": name, "size_bytes": by_name[name].file_size, "sha256": checksum}
                        for name, (_, checksum) in files.items() if name not in overrides]
            expected.extend({"path": name, "size_bytes": len(raw), "sha256": sha256(raw).hexdigest()}
                            for name, raw in overrides.items())
            expected.extend({"path": name, "size_bytes": len(raw), "sha256": sha256(raw).hexdigest()}
                            for name, raw in derived.items())
            verify_tree(destination, expected)
            return
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".source-") as temporary:
            fresh = Path(temporary) / "source"
            fresh.mkdir()
            for name, (size, checksum) in files.items():
                deadline_check()
                member = by_name[name]
                if size is not None and size != member.file_size:
                    raise ValueError("Native source member has an unexpected size")
                target = fresh / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as reader, target.open("xb") as writer:
                    _copy_verified(reader, writer, checksum, member.file_size, name)
                if name in overrides:
                    target.write_bytes(overrides[name])
                if name in executable:
                    target.chmod(target.stat().st_mode | stat.S_IXUSR)
            for name, content in derived.items():
                with (fresh / name).open("xb") as writer:
                    writer.write(content)
            deadline_check()
            fresh.rename(destination)
