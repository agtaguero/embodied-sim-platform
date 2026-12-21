"""Stage pinned service test inputs. Expand only allowlisted files in the test container."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tarfile

from . import regression_source, release_oci
from .wheel_inputs import copy_digest


LOCK = "scripts/dev/regression-services-amd64.lock.json"
MODES = {"persistence": ("postgres", "seaweedfs"), "registry": ("distribution",),
         "all": ("postgres", "seaweedfs", "distribution")}
PG_BIN = "usr/lib/postgresql/16/bin/"
PG_SHARE = "usr/share/postgresql/16/"
PG_COMMANDS = {"postgres", "pg_ctl", "psql", "initdb", "createdb", "dropdb", "pg_dump", "pg_restore"}
RECIPE_LIMIT = 2**20


def _pins(root, mode):
    data = (root / LOCK).read_bytes()
    lock = json.loads(data)
    if lock["schema"] != "sim-platform-regression-services.v1" or lock["platform"] != "linux/amd64":
        raise ValueError("Expected the pinned amd64 service test kit")
    roles = {role: lock["services"][role] for role in MODES[mode]}
    return sha256(data).hexdigest(), roles


def _historical_blob(root, revision, path):
    """Only a missing Git object permits using the transferred registry fixture."""
    def info(oid):
        row = regression_source._git(root, "cat-file", "--batch-check=%(objecttype) %(objectsize)",
                                     input=(oid + "\n").encode()).decode().strip()
        if row == oid + " missing":
            return None
        kind, size = row.split()
        return kind, int(size)

    commit = info(revision)
    if commit is None:
        return None
    if commit[0] != "commit":
        raise ValueError("Invalid archive recipe revision")
    entry = regression_source._git(root, "ls-tree", "-z", revision, "--", path)
    header, _, name = entry.partition(b"\t")
    if name != path.encode() + b"\0" or not re.fullmatch(rb"100(?:644|755) blob [a-f0-9]{40}", header):
        raise ValueError("Missing or invalid archive recipe path in Git")
    oid = header.decode().split()[-1]
    blob = info(oid)
    if blob is None:
        return None
    if blob[0] != "blob" or not 0 < blob[1] <= RECIPE_LIMIT:
        raise ValueError("Invalid archive recipe blob")
    return regression_source._git(root, "cat-file", "blob", oid)


def archived_recipe(root, store, recipe):
    """Keep the pinned test file separate from the single-commit checkout and release inputs."""
    revision, path, pin = recipe["recipeRevision"], recipe["dockerfile"], recipe["dockerfileSha256"]
    if (not re.fullmatch("[a-f0-9]{40}", revision)
            or not re.fullmatch(r"config/kubernetes/images/Dockerfile[.][a-zA-Z0-9_-]+", path)
            or not re.fullmatch("[0-9a-f]{64}", pin)):
        raise ValueError("Invalid archive recipe revision, path or digest")
    name = f"regression/recipes/{revision}/{path}"
    data = _historical_blob(root, revision, path)
    if data is None:
        source = store / name
        if source != source.resolve() or not source.is_file() or not 0 < source.stat().st_size <= RECIPE_LIMIT:
            raise ValueError("Missing or invalid archived Dockerfile in Git and the regression store")
        with source.open("rb") as stream:
            data = stream.read(RECIPE_LIMIT + 1)
    if not 0 < len(data) <= RECIPE_LIMIT or sha256(data).hexdigest() != pin:
        raise ValueError("Archived receiver does not match its registered Dockerfile")
    return dict(path=path, commit=revision, file=name, sha256=pin), data


def stage(root, store, directory, mode):
    """Copy only the named blobs, never mount a workstation registry, socket or full artifact store."""
    lock, roles = _pins(root, mode)
    directory.mkdir()
    files = {}
    for role, item in roles.items():
        for field in (("archive",) if role == "distribution" else ("index", "archive")):
            digest, size = item[field + "_sha256"], item[field + "_bytes"]
            if not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("Invalid service file digest")
            path = store / "blobs/sha256" / digest[:2] / digest
            if path != path.resolve() or not path.is_file() or path.stat().st_size != size:
                raise ValueError(f"Missing or invalid {role} {field} in the offline store")
            name = role + "." + field
            with path.open("rb") as src, (directory / name).open("xb") as dst:
                if copy_digest(src, dst) != digest or dst.tell() != size:
                    raise ValueError(f"Digest mismatch in {role} {field}")
            files[name] = digest
    record = dict(lock_sha256=lock, mode=mode, files=files)
    if "distribution" in roles:
        catalog = json.loads((root / "config/kubernetes/images/catalog.json").read_bytes())
        recipe, data = archived_recipe(root, store, catalog["oidc-recovery"])
        record["archive_recipe"] = dict(recipe, file="oidc-recovery.Dockerfile")
        with (directory / record["archive_recipe"]["file"]).open("xb") as dst:
            dst.write(data)
    return record


def _target(role, name, aliases):
    if role == "distribution":
        return "registry" if name == "registry" else None
    if role == "seaweedfs":
        return "usr/bin/weed" if name == "usr/bin/weed" else None
    if name in aliases:
        return "deplibs/" + aliases[name]
    # Debian supplies this file via a symlink. Read the regular target instead of following links.
    if name == PG_SHARE + "postgresql.conf.sample":
        return None  # Superseded in the last image layer.
    if name == "usr/share/postgresql/postgresql.conf.sample":
        return PG_SHARE + "postgresql.conf.sample"
    if (name.startswith(PG_BIN) and name[len(PG_BIN):] in PG_COMMANDS
            or name.startswith((PG_SHARE, "usr/lib/postgresql/16/lib/"))
            and not any(part in name for part in ("/man/", "/bitcode/", "/pgxs/"))):
        return name
    return None


def _select(archive, role, aliases, selected):
    for entry in archive:
        if not entry.isreg() or entry.sparse is not None:
            continue
        name = _target(role, entry.name.removeprefix("./"), aliases)
        if not name:
            continue
        if (not re.fullmatch("[a-zA-Z0-9._+@/-]+", name) or str(Path(name)) != name
                or Path(name).is_absolute() or ".." in Path(name).parts or name in selected
                or not 0 <= entry.size <= 256 * 1024**2):
            raise ValueError("Unsafe or duplicate service test file")
        with archive.extractfile(entry) as src:
            selected[name] = src.read()


def _read_image(root, inputs, role, item, archive, selected):
    recipe = json.loads((root / "config/kubernetes/images/catalog.json").read_bytes())[role]
    if recipe["digest"] != "sha256:" + item["index_sha256"]:
        raise ValueError(f"Refresh the {role} test lock for the registered image")
    raw = (inputs / (role + ".index")).read_bytes().decode()
    descriptor = release_oci.descriptor(raw, recipe, "linux/amd64")
    if descriptor["digest"] != item["manifest"]:
        raise ValueError(f"Wrong platform manifest for {role}")
    image = release_oci.Archive(archive, descriptor, recipe["upstream"])
    aliases = {source: alias for alias, source in item.get("libraries", {}).items()}
    # The enclosing tar was already checked against its exact hash. Verify the selected image
    # contents as a set before allowing any extracted binary to run.
    for layer in json.loads(image.raw)["layers"]:
        with image.open_blob(image.source, layer["digest"], layer["size"]) as stream:
            with tarfile.open(fileobj=stream, mode="r|gz") as files:
                _select(files, role, aliases, selected)


def _write_selection(directory, selected, expected):
    info = {name: {"sha256": sha256(data).hexdigest(), "bytes": len(data)} for name, data in selected.items()}
    if not info or sha256(json.dumps(info, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != expected:
        raise ValueError("Service test file selection differs from the pinned contents")
    for name, data in selected.items():
        path = directory / name
        path.parent.mkdir(exist_ok=True, parents=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        executable = name == "registry" or "/bin/" in name
        with os.fdopen(os.open(path, flags, 0o500 if executable else 0o400), "wb") as dst:
            dst.write(data)


def unpack(root, inputs, directory, mode):
    _, roles = _pins(root, mode)
    for role, item in roles.items():
        path = inputs / (role + ".archive")
        selected = {}
        with path.open("rb") as source:
            if copy_digest(source) != item["archive_sha256"]:
                raise ValueError(f"Invalid staged archive for {role}")
            source.seek(0)
            if role == "distribution":
                with tarfile.open(fileobj=source, mode="r:gz") as files:
                    _select(files, role, {}, selected)
            else:
                with tarfile.open(fileobj=source, mode="r:") as files:
                    _read_image(root, inputs, role, item, files, selected)
        _write_selection(directory, selected, item["selection_sha256"])
