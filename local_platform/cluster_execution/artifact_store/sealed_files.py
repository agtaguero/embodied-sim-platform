"""Stream an immutable S3 revision when its full inventory cannot fit on a replica."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from ..artifacts import ordinary, relative


class SealedFiles:
    def __init__(self, objects, files):
        self.objects = objects
        self.files = {relative(row["path"]): row for row in files}
        if len(self.files) != len(files):
            raise ValueError("Duplicate file in fixed object revision")
        self.scratch = None

    def row(self, name):
        row = self.files.get(relative(name))
        if row is None:
            raise ValueError("File is missing from the sealed object revision")
        return row

    def read_into(self, name, output=None):
        row = self.row(name)
        return self.objects.exact(row["object_key"], row["version_id"], row["size_bytes"], row["sha256"], output=output)

    def read(self, name, maximum):
        if self.row(name)["size_bytes"] > maximum:
            raise ValueError("Sealed file exceeds its read budget")
        with BytesIO() as buffer:
            self.read_into(name, buffer)
            return buffer.getvalue()

    def path(self, name):
        # A few native readers require a pathname. Materialize only their selected
        # file. Bulk downloads and directory promotion stream directly to the sink.
        if self.scratch is None:
            self.scratch = TemporaryDirectory(prefix="sim-verified-")
        path = ordinary(Path(self.scratch.name), relative(name), exists=False)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("xb") as output:
                    self.read_into(name, output)
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        return path

    def close(self):
        if self.scratch is not None:
            self.scratch.cleanup()
            self.scratch = None
