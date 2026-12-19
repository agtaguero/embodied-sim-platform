"""Resolve retained business paths on any controller or API replica."""

from __future__ import annotations

from pathlib import Path
import os
import tempfile

from local_platform.persistence.file_paths import FILE_ROOTS, private_file
from ..artifacts import file_identity, ordinary, relative
from .materialize import ImportSource, import_files
from .repository import artifact_ref, parse_ref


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
        source = path if isinstance(path, ImportSource) else ImportSource(path)
        if source.identity != {"sha256": checksum, "size_bytes": size}:
            raise ValueError("Resource upload differs from its frozen declaration")
        receipt = import_files(self.store, "default", "resource-files", "blob:" + checksum, {"content": source},
                               metadata={"type": "resource-blob", "sha256": checksum, "size_bytes": size})
        return receipt["ref"]

    def _entry(self, row):
        ref = artifact_ref("default", row["artifact_id"], row["revision"])
        revision = self.store.resolve("default", ref)
        entry = next((e for e in revision["files"] if e["path"] == row["file_path"]), None)
        if entry is None or entry["sha256"] != row["sha256"]:
            raise ValueError("The domain file binding differs from its committed revision")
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

    def _hydrate(self, row):
        entry = self._entry(row)
        target = ordinary(self.root, row["path"], exists=False)
        if self.name(target) is None:
            raise ValueError("Invalid retained domain file path")
        identity = {key: entry[key] for key in ("size_bytes", "sha256")}
        if target.is_file() and file_identity(target) == identity:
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
        return [self._hydrate(row) for row in rows]

    def manifests(self, prefix, filename):
        return [self._hydrate(row) for row in self.lookup(prefix, tree=True)
                if len(Path(row["path"]).relative_to(prefix).parts) == 2 and Path(row["path"]).name == filename]
