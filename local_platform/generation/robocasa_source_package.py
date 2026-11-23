"""Versioned data-only inputs for a registered official RoboCasa MimicGen task."""
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from local_platform.cluster_execution.artifacts import file_identity, relative
from local_platform.native.content import digest
from local_platform.robocasa_assets import MANIFEST, MAX_MANIFEST_BYTES, TREES
from .robocasa_mimicgen_tasks_runtime import task_binding


ARCHIVE = "runtime-data.zip"
PREFIX = "robocasa-mimicgen/"


def layout(task_layout):
    if not isinstance(task_layout, str) or not task_layout.startswith(PREFIX):
        raise ValueError("Unknown registered native source layout")
    task_id = task_layout[len(PREFIX):]
    definition, task = task_binding(task_id)
    source_id = definition["source"]["id"]
    prepared_root = PurePosixPath(relative(task["input_provenance"])).parent.parent
    if (prepared_root.parent != PurePosixPath(".local-data/generation-inputs/robocasa-mimicgen-tasks") / source_id
            or str(prepared_root / "input/provenance.json") != task["input_provenance"]
            or str(prepared_root / "prepared.hdf5") != task["prepared"]["path"]):
        raise ValueError("Configured native preparation does not have its registered layout")
    return {"demonstrations": ".local-data/source-replay/" + source_id,
            "prepared": str(prepared_root), "inventory": str(PurePosixPath(MANIFEST).parent), **TREES}


def _records(task_layout, read):
    definition, task = task_binding(task_layout[len(PREFIX):])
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

    provenance = record("prepared/input/provenance.json", task["input_provenance_sha256"])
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


def prepare(runtime_root, task_layout, destination):
    """Check each original byte against the registered files and create one new ZIP."""
    root, destination = Path(runtime_root).resolve(strict=True), Path(destination).absolute()
    mounts = layout(task_layout)
    if destination.exists() or destination.resolve().is_relative_to(root):
        raise ValueError("Choose a new private package outside the native installation")

    def source(name):
        area, path = relative(name).split("/", 1)
        local = root / mounts[area] / path
        if local.resolve(strict=True) != local or not local.is_file():
            raise ValueError("Registered native input must be an ordinary contained file: " + name)
        return local

    def read(name, limit):
        with source(name).open("rb") as stream:
            return _read_bounded(stream, limit)

    files = _records(task_layout, read)
    expanded = 0
    with tempfile.NamedTemporaryFile(dir=destination.parent) as pending:
        with ZipFile(pending, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
            for name, (size, checksum) in sorted(files.items()):
                local = source(name)
                actual_size = local.stat().st_size
                if size is not None and size != actual_size:
                    raise ValueError("On-disk native input differs from its registered size: " + name)
                with local.open("rb") as reader, archive.open(name, "w", force_zip64=True) as writer:
                    _copy_verified(reader, writer, checksum, actual_size, name)
                expanded += actual_size
        pending.flush()
        os.fsync(pending.fileno())
        os.link(pending.name, destination)
    return {"layout": task_layout, "file_count": len(files), "expanded_bytes": expanded,
            "archive": file_identity(destination)}


def unpack(path, destination, binding, deadline_check):
    """Verify the pinned native index before making a complete source tree visible."""
    mounts = layout(binding["layout"])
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
            if (name in by_name or name.partition("/")[0] not in mounts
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

        files = _records(binding["layout"], read)
        if files.keys() != by_name.keys():
            raise ValueError("Native source archive differs from its complete registered file set")
        if destination.exists():
            from local_platform.cluster_execution.artifact_store.materialize import verify_tree
            verify_tree(destination, [{"path": name, "size_bytes": by_name[name].file_size, "sha256": checksum}
                                      for name, (_, checksum) in files.items()])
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
            deadline_check()
            fresh.rename(destination)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, PREFIX + args.task, args.output), sort_keys=True))
