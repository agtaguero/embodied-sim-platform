"""Validate the three LIBERO source products without running their installers or executables."""

import ast
import base64
import csv
from email.parser import BytesHeaderParser
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import PurePosixPath
import re
import stat
import tarfile
import time
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename

if __package__:
    from . import libero_abi
    from .check_candidate_wheels import base_conflicts
    from .material_targets import target_environment
else:
    import libero_abi
    from check_candidate_wheels import base_conflicts
    from material_targets import target_environment


TAGS = {"antlr4-python3-runtime": "py3-none-any", "robomimic": "py3-none-any",
        "egl-probe": "cp310-cp310-linux_x86_64"}
MODULES = {"antlr4-python3-runtime": "antlr4", "robomimic": "robomimic", "egl-probe": "egl_probe"}
BUILD = "egl_probe/build/"
PROGRAMS = {BUILD + name for name in ("query_devices", "test_device")}
LIMIT = 16 * 1024**2
CMAKE_OUTPUT = re.compile(
    r"(?:CMakeCache\.txt|Makefile|cmake_install\.cmake|CMakeFiles/(?:"
    r"(?:CMakeDirectoryInformation|Makefile)\.cmake|cmake\.check_cache|InstallScripts\.json|"
    r"TargetDirectories\.txt|CMakeConfigureLog\.yaml|Makefile2|progress\.marks|"
    r"4\.0\.2/(?:CMake(?:System|CCompiler|CXXCompiler)\.cmake|CMakeDetermineCompilerABI_C(?:XX)?\.bin|"
    r"CompilerIdC(?:XX)?/(?:a\.out|CMakeC(?:XX)?CompilerId\.(?:c|cpp)))|"
    r"(?:query_devices|test_device)\.dir/(?:DependInfo\.cmake|cmake_clean\.cmake|link\.(?:txt|d)|"
    r"compiler_depend\.ts|(?:compiler_depend|depend|flags|progress|build)\.make|"
    r"(?:glad/(?:egl|gl)|test_device|query_devices)\.cpp\.o(?:\.d)?)))"
)


def _safe(name):
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name or "\\" in name or "\0" in name:
        raise ValueError("Non-canonical product path")
    return name


def _dependencies(setup):
    tree = ast.parse(setup)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id == "setup"]
    call, = calls
    declared, = [k.value for k in call.keywords if k.arg == "install_requires"]
    return sorted(str(Requirement(d)) for d in ast.literal_eval(declared))


def source_profile(pin, data):
    """Read only declared package trees from a hash-verified source. No extraction or setup.py execution."""
    if len(data) != pin["bytes"] or sha256(data).hexdigest() != pin["sha256"]:
        raise ValueError("Source differs from its input lock")
    name, version = pin["name"], pin["version"]
    stem = name.replace("-", "_") + "-" + version
    filename = stem + "-" + TAGS[name] + ".whl"
    module = MODULES[name] + "/"
    root = pin["filename"].removesuffix(".tar.gz") + "/"
    source, size = {}, 0
    with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            if member.isdir():
                continue
            key = _safe(member.name.removeprefix(root))
            size += member.size
            if (not member.name.startswith(root) or not member.isfile() or member.sparse is not None
                    or size > LIMIT or member.size < 0 or len(source) >= 256 or key in source):
                raise ValueError("Unexpected or duplicate source member")
            with archive.extractfile(member) as stream:
                source[key] = stream.read()
    prefix = "src/" if name == "antlr4-python3-runtime" else ""
    files = {p.removeprefix(prefix): sha256(b).hexdigest()
             for p, b in source.items() if p.startswith(prefix + module)}
    if module + "__init__.py" not in files or any(p.startswith(BUILD) for p in files):
        raise ValueError("Missing module or prebuilt EGL product in source")
    if name == "antlr4-python3-runtime":
        files[stem + ".data/scripts/pygrun"] = sha256(source["bin/pygrun"]).hexdigest()
    else:
        files[stem + ".dist-info/licenses/LICENSE"] = sha256(source["LICENSE"]).hexdigest()
    if name == "egl-probe":
        if (b"cmake_minimum_required(VERSION 2.8.12)" not in source["egl_probe/CMakeLists.txt"]
                or b"cmake ..; make -j" not in source["setup.py"]
                or any(p.rsplit("/", 1)[1].encode() not in source["egl_probe/get_available_devices.py"]
                       for p in PROGRAMS)):
            raise ValueError("EGL build or device query contract changed")
    return {"name": name, "version": version, "wheel": filename, "source_sha256": pin["sha256"],
            "requires": _dependencies(source["setup.py"]), "files": files}


def _record(data):
    return ["sha256=" + base64.urlsafe_b64encode(sha256(data).digest()).decode().rstrip("="), str(len(data))]


def _read(content, stem):
    result = {}
    size = 0
    record = stem + ".dist-info/RECORD"
    with ZipFile(BytesIO(content)) as archive:
        for entry in archive.infolist():
            name = _safe(entry.filename)
            mode = entry.external_attr >> 16
            size += entry.file_size
            if (entry.orig_filename != name or name in result or entry.flag_bits & 1 or len(result) >= 512
                    or size > LIMIT or stat.S_IFMT(mode) not in {0, stat.S_IFREG}):
                raise ValueError("Unexpected or oversized wheel member")
            result[name] = (archive.read(entry), bool(mode & 0o111))
    if record not in result:
        raise ValueError("Missing wheel RECORD")
    rows = list(csv.reader(StringIO(result.pop(record)[0].decode()), strict=True))
    expected = [[k, *_record(v)] for k, (v, _) in result.items()] + [[record, "", ""]]
    if sorted(rows) != sorted(expected):
        raise ValueError("Wheel RECORD does not bind every member")
    return result


def _headers(raw, fields):
    info = BytesHeaderParser().parsebytes(raw)
    if info.defects or any(len(info.get_all(k, [])) != 1 for k in fields):
        raise ValueError("Missing or ambiguous wheel metadata")
    return info


def _metadata(files, profile, stem, versions, backend):
    name, version = profile["name"], profile["version"]
    prefix = stem + ".dist-info/"
    wheel = _headers(files[prefix + "WHEEL"][0], ["Root-Is-Purelib", "Tag", "Generator", "Wheel-Version"])
    meta = _headers(files[prefix + "METADATA"][0], ["Name", "Version"])
    if (len(meta.get_all("Requires-Python", [])) > 1
            or wheel["Wheel-Version"] != "1.0" or wheel["Tag"] != TAGS[name]
            or wheel["Generator"] != "setuptools (" + backend + ")"
            or wheel["Root-Is-Purelib"] != ("false" if name == "egl-probe" else "true")
            or canonicalize_name(meta["Name"]) != name or meta["Version"] != version
            or sorted(str(Requirement(v)) for v in meta.get_all("Requires-Dist", [])) != profile["requires"]
            or list(base_conflicts(name, meta, versions, target_environment("3.10")))):
        raise ValueError("Product metadata, dependencies or build backend differ")
    expected = {"top_level.txt": b"EGLProbe\negl_probe\n" if name == "egl-probe" else (MODULES[name] + "\n").encode()}
    if name == "robomimic":
        expected["eager_resources.txt"] = b"*\n"
    if any(files.get(prefix + path) != (content, False) for path, content in expected.items()):
        raise ValueError("Unexpected package metadata files")
    return {prefix + p for p in ("WHEEL", "METADATA", *expected)}


def _write(files, stem, epoch):
    """Create a separate deterministic wheel. Neither original input is edited."""
    output = BytesIO()
    record = stem + ".dist-info/RECORD"
    rows = StringIO(newline="")
    contents = dict(files)
    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
        writer = csv.writer(rows, lineterminator="\n")
        for name in sorted(contents) + [record]:
            if name == record:
                writer.writerow([name, "", ""])
                payload, executable = rows.getvalue().encode(), False
            else:
                payload, executable = contents[name]
                writer.writerow([name, *_record(payload)])
            entry = ZipInfo(name, time.gmtime(epoch)[:6])
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            archive.writestr(entry, payload)
    return output.getvalue()


def product(data, profile, versions, backend, epoch):
    """Compare canonical runtime content. All upstream source and license bytes remain bound."""
    name, version, _, _ = parse_wheel_filename(profile["wheel"])
    if len(data) > LIMIT or name != profile["name"] or str(version) != profile["version"]:
        raise ValueError("Wrong product identity or size")
    stem = name.replace("-", "_") + "-" + str(version)
    files = _read(data, stem)
    allowed = _metadata(files, profile, stem, versions, backend)
    for path, expected in profile["files"].items():
        if path not in files or sha256(files[path][0]).hexdigest() != expected:
            raise ValueError("Missing or altered package file: " + path)
    removed, required = [], {}
    if name == "egl-probe":
        for program in sorted(PROGRAMS):
            payload, executable = files.get(program, (b"", False))
            if not executable:
                raise ValueError("Missing executable x86-64 EGL probe")
            required[program] = libero_abi.requirements(payload)
        allowed |= PROGRAMS
        for path in sorted(files):
            if path.startswith(BUILD) and CMAKE_OUTPUT.fullmatch(path[len(BUILD):]):
                removed.append(path)
                del files[path]
    if files.keys() - profile["files"].keys() - allowed:
        raise ValueError("Unexpected wheel payload")
    for path, (payload, _) in files.items():
        if path not in profile["files"] and re.search(rb"/(?:home|tmp|Users|private/tmp)/", payload):
            raise ValueError("Host-specific path in generated wheel content")
    if name == "antlr4-python3-runtime" and not files[stem + ".data/scripts/pygrun"][1]:
        raise ValueError("Missing executable script mode")
    frozen = _write(files, stem, epoch)
    if _read(frozen, stem) != files:
        raise ValueError("Canonical wheel readback mismatch")
    return frozen, {"raw_sha256": sha256(data).hexdigest(), "files": len(files),
                    "required_versions": required,
                    "excluded_build_files": len(removed), "sha256": sha256(frozen).hexdigest(), "bytes": len(frozen)}
