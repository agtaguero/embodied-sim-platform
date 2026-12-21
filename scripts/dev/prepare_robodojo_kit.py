"""Check RoboDojo's two Kit extensions offline or stage them into a new, private exts/3 directory.

Run as a module from the repository. The default checks the six original release files in memory.
Use --verify for an installed tree. Use --output only with the applicable rights to reproduce the
extensions. This tool does not accept license terms, install extensions or start Kit.
"""

import argparse
from contextlib import nullcontext
import gzip
from hashlib import sha1, sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

try:
    import tomllib
except ImportError:
    import tomli as tomllib

from local_platform.migration.files import publish_new
from local_platform.persistence.freeze import ordinary_path


LOCK = Path(__file__).resolve().parents[2] / "config/runtime-specs/robodojo/image-inputs/kit-extensions.lock.json"
KIT = "107.3.3+production.229672.69cbf6ad.gl"
URDF = "isaacsim.asset.importer.urdf-2.4.31+107.3.3.lx64.r.cp311"
PIP = "omni.kit.pip_archive-0.0.0+69cbf6ad.lx64.cp311"
REGISTRY = "https://ovextensionsprod.blob.core.windows.net/exts/kit/prod/"
CDN = "https://d4i3qtqj3r0z5.cloudfront.net/"
INDEX_LIMIT = 128 * 1024
ARCHIVE_LIMIT = 48 * 1024**2
MEMBER_LIMIT = 40 * 1024**2
EXPANDED_LIMIT = 150 * 1024**2
ENTRY_LIMIT = 4096
GENERATED = "config/extension.gen.toml"
SONAME = "bin/libtinyxml2.so.8"
LIBRARY = "bin/libtinyxml2.so.8.0.0"


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate Kit metadata key")
    return result


def _read(path, size, mode=None):
    def identity(s):
        return s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns

    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != size
            or (mode is not None and stat.S_IMODE(before.st_mode) != mode)):
        raise ValueError("Unexpected Kit file, mode or size: " + path.name)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        data = stream.read(size + 1)
        current = os.fstat(stream.fileno())
    if len(data) != size or any(identity(s) != identity(before) for s in (current, path.lstat())):
        raise ValueError("Kit file changed during verification")
    return data


def _input(root, row, filename, url):
    size = row["bytes"]
    archive = filename.endswith(".zip")
    if (row["filename"] != filename or row["url"] != url or type(size) is not int
            or not 0 < size <= (ARCHIVE_LIMIT if archive else INDEX_LIMIT)):
        raise ValueError("Invalid Kit release origin or size")
    data = _read(root / filename, size)
    if sha256(data).hexdigest() != row["sha256"]:
        raise ValueError("Kit release digest mismatch: " + filename)
    if archive:
        return data
    with gzip.GzipFile(fileobj=BytesIO(data)) as stream:
        decoded = stream.read(INDEX_LIMIT + 1)
    if len(decoded) > INDEX_LIMIT:
        raise ValueError("Oversized Kit index")
    return decoded


def _package(root, package_id, pin):
    identity, metadata = package_id.split("+")
    name, version = identity.rsplit("-", 1)
    shared = package_id == URDF
    source = "shared" if shared else "sdk"
    base = REGISTRY + ("107/shared/v2/" if shared else "sdk/107.3/69cbf6ad/v2/")
    registry = _input(root, pin["registry"], source + "-registry.gz", base + "registry.gz")
    index = _input(root, pin["index"], f"{source}-{name}.gz", f"{base}packages/{name}.gz")
    # Kit v2 indexes record the first 16 hex digits of the uncompressed package file's SHA-1.
    files = json.loads(registry, object_pairs_hook=_unique)["files"]
    if files[f"packages/{name}.json"] != sha1(index, usedforsecurity=False).hexdigest()[:16]:
        raise ValueError("Kit package index differs from its registry")
    rows = [s for s in index.decode().splitlines() if s.startswith(package_id + " ")]
    if len(rows) != 1:
        raise ValueError("Missing or ambiguous Kit package")
    package = json.loads(rows[0].split(" ", 1)[1], object_pairs_hook=_unique)["package"]
    target = {"platform": ["linux-x86_64"], "python": ["cp311"]}
    target.update({"kit": ["107.3.3"], "config": ["release"]} if shared else {"kitHash": ["69cbf6ad"]})
    url = CDN + (URDF.replace("+", "%2B") + ".zip" if shared else "omni.kit.pip_archive-d38fa9ecd1fb6df4.zip")
    # The SDK still records an HTTP archivePath in installed metadata. The acquisition pin uses HTTPS.
    path = url if shared else url.replace("https:", "http:", 1)
    date = package["publish"]["date"]
    expected = dict(packageId=package_id, name=name, version=version, metadata=metadata, id=identity,
                    target=target, publish={"date": date}, archivePath=path)
    if package != expected or type(date) is not int or date <= 0:
        raise ValueError("Kit package version, target or origin mismatch")
    return package, _input(root, pin["archive"], package_id + ".zip", url)


def _generated(archive, package):
    """Apply Kit registry_provider.py's download and install fields to the publisher's TOML."""
    extension = tomllib.loads(archive.read("config/extension.toml").decode())["package"]
    data = tomllib.loads(archive.read(GENERATED).decode())["package"]
    pip = package["packageId"] == PIP
    target = {key: {"0": values[0]} for key, values in package["target"].items() if key != "kitHash"}
    # The SDK pip bundle omits version in extension.toml and is published as 0.0.0.
    if (extension.get("version", "0.0.0" if pip else None) != package["version"] or set(data) != {"target", "publish"}
            or data["target"] != target):
        raise ValueError("Kit extension configuration differs from registry target")
    data["publish"]["date"] = package["publish"]["date"]
    if pip:
        data["target"]["kitHash"] = {"0": package["target"]["kitHash"][0]}
    # Match the pretty TOML emitted for these two packages, retaining the original build metadata.
    text = "\n[package]\n    archivePath = " + json.dumps(package["archivePath"]) + "\n"
    for section in (("publish", "target") if pip else ("target", "publish")):
        text += f"\n    [package.{section}]\n"
        for key, value in data[section].items():
            if section == "target":
                text += f"\n        [package.target.{key}]\n            0 = {json.dumps(value['0'])}\n"
            else:
                text += f"        {key} = {json.dumps(value)}\n"
    return text.encode()


def _members(archive, package):
    entries = archive.infolist()
    if len(entries) > ENTRY_LIMIT or sum(m.file_size for m in entries) > EXPANDED_LIMIT:
        raise ValueError("Kit archive exceeds entry or expanded size limit")
    members, dirs, parents = {}, set(), set()
    for member in entries:
        name = member.filename.removesuffix("/")
        path = PurePosixPath(name)
        mode = member.external_attr >> 16
        if (not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name
                or "\\" in name or ":" in name or name in members or member.orig_filename != member.filename
                or member.file_size > MEMBER_LIMIT or member.create_system != 3 or member.flag_bits
                or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
            raise ValueError("Invalid Kit archive member")
        if member.is_dir():
            if mode != stat.S_IFDIR | 0o755 or member.file_size:
                raise ValueError("Invalid Kit directory")
            dirs.add(name)
        elif package["packageId"] == URDF and name == SONAME:
            if mode != stat.S_IFLNK | 0o777 or archive.read(member) != b"libtinyxml2.so.8.0.0":
                raise ValueError("Unexpected Kit library alias")
        elif mode not in (stat.S_IFREG | 0o644, stat.S_IFREG | 0o755):
            raise ValueError("Unexpected Kit link, mode or special member")
        members[name] = member
        parents.update(str(p) for p in path.parents if p.parts)
    required = {"config/extension.toml", GENERATED, f"PACKAGE-LICENSES/{package['name']}-LICENSE.md"}
    if package["packageId"] == URDF:
        required.update((SONAME, LIBRARY))
    if dirs != parents or not required <= members.keys() - dirs:
        raise ValueError("Incomplete Kit extension tree")
    return members


def _directory(path, create):
    if create:
        path.mkdir(mode=0o700)
        path.chmod(0o755)
    if path.lstat().st_mode != stat.S_IFDIR | 0o755:
        raise ValueError("Kit directory must be ordinary and mode 0755")


def _children(folder, expected):
    remaining = set(expected)
    for path in folder.iterdir():
        if path.name not in remaining:
            raise ValueError("Unexpected Kit output entry: " + path.name)
        remaining.remove(path.name)
    if remaining:
        raise ValueError("Incomplete Kit output directory")


def _extension(archive, package, folder, create):
    members = _members(archive, package)
    config = _generated(archive, package)
    rows, children = [], {"": []}
    total = count = 0
    if folder is not None:
        _directory(folder, create)
    for name, member in sorted(members.items()):
        parent, _, leaf = name.rpartition("/")
        children[parent].append(leaf)
        path = folder / name if folder is not None else None
        if member.is_dir():
            children[name] = []
            if path is not None:
                _directory(path, create)
            rows.append(dict(path=name, mode=0o755, directory=True))
            continue
        # The one approved relative soname becomes a second ordinary file, never a filesystem link.
        if name == SONAME and package["packageId"] == URDF:
            member = members[LIBRARY]
        data = config if name == GENERATED else archive.read(member)
        mode = stat.S_IMODE(member.external_attr >> 16)
        total += len(data)
        count += 1
        if total > EXPANDED_LIMIT or len(data) > MEMBER_LIMIT:
            raise ValueError("Expanded Kit output exceeds limit")
        if path is not None:
            if create:
                with path.open("xb") as stream:
                    stream.write(data)
                    os.fchmod(stream.fileno(), mode)
            if _read(path, len(data), mode) != data:
                raise ValueError("Kit output bytes differ: " + name)
        rows.append(dict(path=name, mode=mode, bytes=len(data), sha256=sha256(data).hexdigest()))
    if folder is not None:
        for parent, names in children.items():
            _children(folder / parent, names)
    # Same sorted inventory as scripts/setup/materialize_robodojo_kit.py.
    raw = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    return dict(files=count, directories=len(rows) - count, bytes=total, inventory_sha256=sha256(raw).hexdigest())


def prepare(inputs, *, output=None, verify=None):
    lock_path = ordinary_path(LOCK, strict=True)
    lock_size = lock_path.stat().st_size
    if lock_size > INDEX_LIMIT:
        raise ValueError("Oversized Kit lock")
    raw = _read(lock_path, lock_size)
    lock = json.loads(raw, object_pairs_hook=_unique)
    products = lock["extensions"]
    if (lock["schema"] != "sim-platform-robodojo-kit.v1" or lock["kit_version"] != KIT
            or set(products) != {PIP, URDF} or (output is not None and verify is not None)):
        raise ValueError("Unexpected Kit release or operation")
    inputs = ordinary_path(inputs, strict=True)
    root = ordinary_path(verify, strict=True) if verify is not None else None
    if output is not None:
        output = ordinary_path(output)
        if output.is_relative_to(inputs):
            raise ValueError("Keep Kit output separate from the original releases")
        if output.exists():
            raise FileExistsError(output)
    results = {}
    work = tempfile.TemporaryDirectory(dir=output.parent) if output is not None else nullcontext()
    with work as staging:
        if output is not None:
            root = Path(staging)
        for name, pin in products.items():
            package, data = _package(inputs, name, pin)
            with ZipFile(BytesIO(data)) as archive:
                info = _extension(archive, package, root / name if root is not None else None, output is not None)
            if info != pin["output"]:
                raise ValueError("Kit inventory differs from the approved output: " + name)
            results[name] = info
        if root is not None:
            _children(root, products)
        if output is not None:
            publish_new(root, output)
    return dict(schema="sim-platform-robodojo-kit-review.v1", lock_sha256=sha256(raw).hexdigest(),
                extensions=results, output_created=output is not None, directory_checked=root is not None,
                simulator_started=False, release_eligible=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--inputs", type=Path, required=True, help="Directory of the six locked NVIDIA releases")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="Publish the two extensions to a new exts/3 directory")
    mode.add_argument("--verify", type=Path, help="Compare an existing exts/3 directory without writes")
    args = parser.parse_args(argv)
    try:
        result = prepare(args.inputs, output=args.output, verify=args.verify)
    except (OSError, BadZipFile, EOFError, KeyError, TypeError, ValueError, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
