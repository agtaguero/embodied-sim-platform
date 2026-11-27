"""Generation's plans, keys, jobs, retention records and family relationships."""

from contextlib import contextmanager, nullcontext
import fcntl
import json
from pathlib import Path

from local_platform.data_assets.dataset import MAX_JSON, atomic_json, read_json
from local_platform.native.content import canonical
from local_platform.persistence.domain import selected_backend
from local_platform.persistence.postgres import credential_path
from local_platform.read_cache import file_stamp


class GenerationRecords:
    def __init__(self, root, database=None):
        self.root = Path(root)
        self.database = database

    @classmethod
    def from_environment(cls, root):
        if selected_backend() == "postgresql":
            from local_platform.persistence.documents import PostgresDocuments

            return cls(root, PostgresDocuments(credential_path()))
        return cls(root)

    def identity(self, path):
        relative = Path(path).relative_to(self.root)
        if len(relative.parts) > 2 or ".." in relative.parts or relative.suffix != ".json":
            raise ValueError("Invalid generation record name")
        return (relative.parent.name if len(relative.parts) == 2 else "generation", relative.name)

    def transaction(self):
        return self.database.transaction() if self.database else nullcontext()

    @contextmanager
    def import_key(self, key_hash):
        """Serialize retries of one synchronous upload across local or PostgreSQL writers."""
        if self.database is not None:
            from local_platform.persistence.postgres import connect
            with connect(self.database.credential) as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,918))", (key_hash,))
                yield
        else:
            with (self.root / "keys" / (key_hash + ".lock")).open("ab") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield

    def exists(self, path):
        if self.database is None:
            return Path(path).is_file()
        return self.database.stamp(*self.identity(path)) is not None

    def read(self, path, max_bytes=MAX_JSON):
        if self.database is None:
            return read_json(path, max_bytes=max_bytes)
        value = json.loads(self.database.read(*self.identity(path), max_bytes))
        canonical(value)
        return value

    def write(self, path, value):
        if self.database is None:
            atomic_json(path, value)
        else:
            self.database.write(*self.identity(path), canonical(value))

    def paths(self, namespace):
        directory = self.root / namespace
        if self.database is None:
            return sorted(directory.glob("*.json"))
        return [directory / name for name in self.database.names(namespace)]

    def jobs_for_plan(self, plan_id):
        if self.database is not None:
            return [
                self.read(self.root / "jobs" / (identifier + ".json"))
                for identifier in self.database.jobs_for_plan(plan_id)
            ]
        return [job for path in self.paths("jobs") if (job := self.read(path))["plan_id"] == plan_id]

    def stamp(self, path):
        if self.database is None:
            try:
                return file_stamp(path)
            except FileNotFoundError:
                return None
        return self.database.stamp(*self.identity(path))

    def close(self):
        if self.database:
            self.database.close()
