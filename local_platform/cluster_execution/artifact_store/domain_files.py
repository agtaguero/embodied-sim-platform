"""Resolve retained business paths on any controller or API replica."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import os
import tempfile

from local_platform.persistence.file_paths import FILE_ROOTS, private_file
from ..artifacts import file_identity, ordinary, relative
from .materialize import import_files
from .repository import artifact_ref, parse_ref
from .storage import version_identity


class DomainFileTooLarge(ValueError):
    """The registered files exceed this reader's size limit."""


class DomainFiles:
    def __init__(self, store, root):
        self.store = store
        self.root = Path(root).absolute()

    def name(self, destination):
        path = Path(destination).absolute()
        if not path.is_relative_to(self.root):
            return None
        value = path.relative_to(self.root)
        if any(part.startswith(".") or private_file(part) for part in value.parts):
            return None
        name = value.as_posix()
        if not any(name.startswith(base + "/") for base in FILE_ROOTS):
            return None
        relative(name)
        return name

    def lookup(self, name, *, tree=False):
        name = relative(name)
        predicate = "starts_with(path,%s)" if tree else "path=%s"
        value = name + "/" if tree else name
        with self.store._transaction(read=True):
            return self.store.db.execute(
                """SELECT path,artifact_id,revision,file_path,sha256,size_bytes FROM retained_domain_files
                   WHERE project_id='default' AND """ + predicate + " ORDER BY path",
                (value,),
            ).fetchall()

    def bind(self, path, ref, member, checksum, *, previous=None):
        name = self.name(path)
        if name is None:
            return
        artifact, revision = parse_ref(ref, "default")
        with self.store._transaction():
            self.store.db.execute(
                "SELECT bind_domain_artifact('default',%s,%s,%s,%s,%s,%s,%s)",
                (name, artifact, revision, member, checksum,
                 previous["artifact_id"] if previous else None, previous["revision"] if previous else None),
            )

    def stage_blob(self, path, checksum, size):
        receipt = import_files(self.store, "default", "resource-files", "blob:" + checksum, {"content": Path(path)},
                               metadata={"type": "resource-blob", "sha256": checksum, "size_bytes": size})
        return receipt["ref"]

    def member_reader(self):
        """Check each binding, indexing only the current revision for this read.

        Worker outputs share one immutable manifest. Migrated files can have a
        revision each, so never accumulate manifests across the whole tree or
        reuse them for a later request.
        """
        @lru_cache(maxsize=1)
        def index(ref):
            revision = self.store.resolve("default", ref)
            if artifact_ref(revision["project_id"], revision["artifact_id"], revision["revision"]) != ref:
                raise ValueError("The retained path points to a different revision")
            members = {entry["path"]: entry for entry in revision["files"]}
            if len(members) != len(revision["files"]):
                raise ValueError("Duplicate member in a retained revision")
            return revision, members

        def read(row):
            ref = artifact_ref("default", row["artifact_id"], row["revision"])
            revision, members = index(ref)
            entry = members.get(row["file_path"])
            if (entry is None or entry["sha256"] != row["sha256"]
                    or type(entry["size_bytes"]) is not int or entry["size_bytes"] < 0
                    or type(row["size_bytes"]) is not int or entry["size_bytes"] != row["size_bytes"]
                    or not isinstance(entry["object_key"], str) or not entry["object_key"]):
                raise ValueError("The domain file binding differs from its committed revision")
            version_identity(entry["version_id"])
            return ref, revision, entry

        return read

    def _entry(self, row):
        _, _, entry = self.member_reader()(row)
        return entry

    def confirms(self, path, checksum):
        """Check the project's live path, committed SHA and exact remote version without transferring its body."""
        name = self.name(path)
        rows = self.lookup(name) if name else []
        if len(rows) != 1 or rows[0]["sha256"] != checksum:
            return False
        entry = self._entry(rows[0])
        self.store.objects.confirm_version(entry["object_key"], entry["version_id"], entry["size_bytes"])
        return True

    def size(self, path):
        name = self.name(path)
        rows = self.lookup(name) if name else []
        return rows[0]["size_bytes"] if rows else 0

    def _hydrate(self, row, read, *, confirm_cached=False):
        _, _, entry = read(row)
        target = ordinary(self.root, row["path"], exists=False)
        if self.name(target) is None:
            raise ValueError("Invalid retained domain file path")
        identity = {key: entry[key] for key in ("size_bytes", "sha256")}
        if target.is_file() and file_identity(target) == identity:
            if confirm_cached:
                self.store.objects.confirm_version(entry["object_key"], entry["version_id"], entry["size_bytes"])
            return target
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".object-", delete=False) as temporary:
            staged = Path(temporary.name)
            try:
                self.store.objects.exact(entry["object_key"], entry["version_id"], entry["size_bytes"],
                                         entry["sha256"], output=temporary)
                temporary.flush()
                os.fsync(temporary.fileno())
                os.replace(staged, target)
            finally:
                staged.unlink(missing_ok=True)
        return target

    def hydrate(self, path, *, tree=False, max_bytes=None):
        name = self.name(path)
        if name is None:
            return []
        rows = self.lookup(name, tree=tree)
        if max_bytes is not None and sum(row["size_bytes"] for row in rows) > max_bytes:
            raise DomainFileTooLarge("Retained domain files exceed the read budget")
        read = self.member_reader()
        return [self._hydrate(row, read) for row in rows]

    def hydrate_inventory(self, directory, inventory):
        """Require the inspected members, even when all their local copies survive."""
        prefix = self.name(directory)
        if not prefix:
            raise ValueError("Invalid retained inventory root")
        rows = {row["path"]: row for row in self.lookup(prefix, tree=True)}
        selected = []
        for item in inventory:
            name = self.name(directory / relative(item["path"]))
            row = rows.pop(name, None)
            if (row is None or row["sha256"] != item["sha256"] or row["size_bytes"] != item["size_bytes"]):
                raise ValueError("Inspected file differs from its retained binding")
            selected.append(row)
        read = self.member_reader()
        for row in selected:
            self._hydrate(row, read, confirm_cached=True)

    def manifests(self, prefix, filename):
        read = self.member_reader()
        return [self._hydrate(row, read) for row in self.lookup(prefix, tree=True)
                if len(Path(row["path"]).relative_to(prefix).parts) == 2 and Path(row["path"]).name == filename]
