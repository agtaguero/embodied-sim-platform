"""Bind candidate wheels to their locked source files without importing package code."""

import gzip
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
from struct import Struct
import tarfile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename

from . import check_candidate_wheels as wheels, libero_abi, libero_products as formats
from .material_targets import target_environment, target_tags

try:
    import tomllib
except ImportError:
    import tomli as tomllib


ROLES = {
    "bench-robotwin": {"toppra"},
    "bench-robodojo": {"ffmpeg", "flatdict", "idna-ssl", "pyliblzfse", "pyperclip"},
    "policy-pi05-robodojo": {"tree", "evdev"},
    "policy-octo": {"ml-collections"},
}
MODULES = {
    "ffmpeg": "ffmpeg", "flatdict": "flatdict", "idna-ssl": "idna_ssl", "pyliblzfse": "liblzfse",
    "pyperclip": "pyperclip", "tree": "Tree", "evdev": "evdev", "ml-collections": "ml_collections",
    "toppra": "toppra",
}
EXTENSIONS = {
    "evdev": ("evdev/_input", "evdev/_uinput", "evdev/_ecodes"),
    "pyliblzfse": ("liblzfse",),
    "toppra": ("toppra/_CythonUtils", "toppra/solverwrapper/cy_seidel_solverwrapper"),
}
BUILD = {"evdev": ["setuptools>=61.0"], "toppra": ["setuptools", "wheel", "Cython", "numpy"]}
SOURCE_LIMIT = 512 * 1024
EXPANDED_LIMIT = 4 * 1024**2
WHEEL_LIMIT = 2 * 1024**2


def _files(row, raw):
    name, version = parse_sdist_filename(row["filename"])
    if (name != row["name"] or str(version) != row["version"] or not row["filename"].endswith(".tar.gz")
            or not 0 < len(raw) == row["bytes"] <= SOURCE_LIMIT or sha256(raw).hexdigest() != row["sha256"]):
        raise ValueError("Source differs from locked identity or exceeds size limit")
    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
        data = stream.read(EXPANDED_LIMIT + 1)
    if len(data) > EXPANDED_LIMIT:
        raise ValueError("Oversized source archive")
    prefix = row["filename"].removesuffix(".tar.gz")
    result, seen = {}, set()
    with tarfile.open(fileobj=BytesIO(data), mode="r:") as archive:
        for entry in archive:
            path = formats._safe(entry.name)
            if (path in seen or len(seen) >= 128 or entry.sparse is not None
                    or not (path == prefix and entry.isdir() or path.startswith(prefix + "/"))):
                raise ValueError("Unexpected or repeated source path")
            seen.add(path)
            if entry.isdir() and not entry.size:
                continue
            if not entry.isfile() or not 0 <= entry.size <= EXPANDED_LIMIT:
                raise ValueError("Expected regular source files")
            with archive.extractfile(entry) as stream:
                result[path[len(prefix) + 1:]] = stream.read()
    if any(str(parent) in result for key in result for parent in PurePosixPath(key).parents):
        raise ValueError("A source file cannot contain another member")
    return result


def _requirements(source):
    """These releases carry dependencies in egg-info rather than PKG-INFO."""
    rows = [data for path, data in source.items() if path.endswith(".egg-info/requires.txt")]
    if len(rows) > 1:
        raise ValueError("Ambiguous source dependencies")
    marker, requirements = "", []
    for line in rows[0].decode().splitlines() if rows else ():
        if line.startswith("[") and line.endswith("]"):
            key = line[1:-1]
            marker = "; " + (key[1:] if key.startswith(":") else f'extra == "{key}"')
        elif line:
            req = Requirement(line + marker)
            if req.url:
                raise ValueError("Direct source dependency")
            requirements.append(str(req))
    return sorted(requirements)


def source_profile(row, raw):
    source = _files(row, raw)
    name, version = row["name"], row["version"]
    info = formats._headers(source["PKG-INFO"], ["Name", "Version"])
    if (canonicalize_name(info["Name"]) != name or info["Version"] != version or "setup.py" not in source
            or len(info.get_all("Requires-Python", [])) > 1 or ("pyproject.toml" in source) != (name in BUILD)):
        raise ValueError("Unexpected source package or backend")
    if name in BUILD:
        project = tomllib.loads(source["pyproject.toml"].decode())
        if project["build-system"] != {"requires": BUILD[name], "build-backend": "setuptools.build_meta"}:
            raise ValueError("Build requirements changed for " + name)
    module = MODULES[name]
    stem = name.replace("-", "_") + "-" + version
    prefix = stem + ".dist-info/"
    native = name in EXTENSIONS
    tag = "cp311-cp311-linux_x86_64" if native else "py3-none-any"
    top = ("docs\n" if name == "ml-collections" else "") + module + "\n"
    files = {prefix + "top_level.txt": top.encode()}
    for path, data in source.items():
        key = path.removeprefix("src/") if name in {"evdev", "pyperclip"} else path
        if path in {"LICENSE", "COPYING", "AUTHORS", "LICENSE.lzfse"}:
            files[prefix + "licenses/" + path] = data
        elif (key == module + ".py" or key.startswith(module + "/") and key.endswith(".py")
              or name == "ml-collections" and key == "docs/conf.py"
              or name == "evdev" and key in {"evdev/input.c", "evdev/uinput.c", "evdev/py.typed"}):
            files[key] = data
    if name != "pyliblzfse" and not {module + ".py", module + "/__init__.py"} & files.keys():
        raise ValueError("Missing source module " + module)
    if name == "flatdict":
        files[prefix + "zip-safe"] = b"\n"
    if name == "tree":
        files[prefix + "entry_points.txt"] = b"[console_scripts]\ntree-cli = Tree.cli:create_tree\n"
    if name == "evdev":
        # The upstream build cannot import its new extension on noexec tmpfs. Its documented
        # alternate output must be the unmodified runtime implementation from this archive.
        files["evdev/ecodes.py"] = source["src/evdev/ecodes_runtime.py"]
    return dict(name=name, version=version, tag=tag, stem=stem, wheel=stem + "-" + tag + ".whl",
                source_sha256=row["sha256"], requires=_requirements(source), python=info.get("Requires-Python"),
                files={key: sha256(payload).hexdigest() for key, payload in files.items()})


SECTION = Struct("<IIQQQQIIQQ")
SYMBOL = Struct("<IBBHQQ")


def _extension(data, module):
    """Check ELF64 shared-object sections and exported CPython initializer, without loading it."""
    header = libero_abi.HEADER
    if len(data) < header.size:
        raise ValueError("Truncated Python extension")
    ident, kind, machine, version, entry, _, offset, _, _, _, _, size, count, _ = header.unpack_from(data)
    if (not ident.startswith(b"\x7fELF\x02\x01\x01") or (kind, machine, version, entry) != (3, 62, 1, 0)
            or size != SECTION.size or not 0 < count <= 128 or not header.size <= offset <= len(data) - count * size):
        raise ValueError("Expected an x86-64 shared object")
    sections = [SECTION.unpack_from(data, offset + i * size) for i in range(count)]

    def part(row):
        start, length = row[4:6]
        if start + length > len(data):
            raise ValueError("Truncated ELF section")
        return data[start:start + length]

    symbols, = [row for row in sections if row[1] == 11]
    dynamic, = [row for row in sections if row[1] == 6]
    if (not 0 < symbols[6] == dynamic[6] < count or sections[symbols[6]][1] != 3
            or symbols[9] != SYMBOL.size or dynamic[9] != libero_abi.DYNAMIC.size
            or symbols[5] % SYMBOL.size or dynamic[5] % libero_abi.DYNAMIC.size):
        raise ValueError("Malformed ELF dynamic tables")
    strings = part(sections[symbols[6]])
    init = b"PyInit_" + module.rsplit("/", 1)[-1].encode() + b"\0"
    if not any(info == 0x12 and flags == 0 and 0 < index < count and strings.startswith(init, name)
               for name, info, flags, index, _, _ in SYMBOL.iter_unpack(part(symbols))):
        raise ValueError("Missing exported Python initializer for " + module)
    required = []
    for tag, value in libero_abi.DYNAMIC.iter_unpack(part(dynamic)):
        if tag in (15, 29):
            raise ValueError("Unexpected Python extension library search path")
        if tag == 1:
            end = strings.find(b"\0", value, value + 128)
            lib = strings[value:end].decode("ascii")
            if end < 0 or lib not in {"libc.so.6", "libm.so.6", "libgcc_s.so.1"} or lib in required:
                raise ValueError("Unexpected Python extension library")
            required.append(lib)
    return sorted(required)


def product(data, profile, python, versions, backend):
    name = profile["name"]
    distribution, version, build, tags = parse_wheel_filename(profile["wheel"])
    if (not 0 < len(data) <= WHEEL_LIMIT or distribution != name or str(version) != versions[name]
            or build or not tags <= target_tags(python)):
        raise ValueError("Wrong wheel identity, target or size")
    files = formats._read(data, profile["stem"])
    prefix = profile["stem"] + ".dist-info/"
    wheel = formats._headers(files[prefix + "WHEEL"][0], ["Wheel-Version", "Tag", "Generator", "Root-Is-Purelib"])
    meta = formats._headers(files[prefix + "METADATA"][0], ["Name", "Version"])
    if (wheel["Wheel-Version"] != "1.0" or wheel["Tag"] != profile["tag"]
            or wheel["Generator"] != f"setuptools ({backend})"
            or wheel["Root-Is-Purelib"] != ("false" if name in EXTENSIONS else "true")
            or canonicalize_name(meta["Name"]) != name or meta["Version"] != profile["version"]
            or len(meta.get_all("Requires-Python", [])) > 1 or meta.get("Requires-Python") != profile["python"]
            or sorted(str(Requirement(r)) for r in meta.get_all("Requires-Dist", [])) != profile["requires"]
            or list(wheels.base_conflicts(name, meta, versions, target_environment(python)))):
        raise ValueError("Unexpected wheel metadata or dependency for " + name)
    extensions = {key + ".cpython-311-x86_64-linux-gnu.so": key for key in EXTENSIONS.get(name, ())}
    if files.keys() != profile["files"].keys() | extensions.keys() | {prefix + "WHEEL", prefix + "METADATA"}:
        raise ValueError("Missing or unexpected wheel payload for " + name)
    for path, digest in profile["files"].items():
        if sha256(files[path][0]).hexdigest() != digest:
            raise ValueError("Altered package file " + path)
    libraries = {}
    for path, module in extensions.items():
        payload = files[path][0]
        if re.search(rb"/(?:tmp|home|Users|private/tmp)/", payload):
            raise ValueError("Build location in extension " + module)
        libraries[module] = _extension(payload, module)
    return dict(filename=profile["wheel"], sha256=sha256(data).hexdigest(), bytes=len(data),
                source_sha256=profile["source_sha256"], bound_files=len(profile["files"]),
                libraries=libraries, requires=profile["requires"])
