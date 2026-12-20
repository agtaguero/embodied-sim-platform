"""Inspect ELF64 loader requirements for the two LIBERO probes without loading any code."""

from struct import Struct


# Numeric definitions from .gnu.version_d in the locked Bookworm amd64 runtime.
# Remeasure these libraries when changing the image or its Debian package set.
BASE = "docker.io/library/python@sha256:5be5aaecb962a41567bc8041f1e9e3432cb085b037fe057f9a562630b2e4b370"
SYSTEM = "5b54cf34c57e3b0f3e681da52453fbebec22f7375c95d64b7aa85bcd958e999f"
PROVIDED = {
    "ld-linux-x86-64.so.2": {"GLIBC_" + v for v in "2.2.5 2.3 2.4 2.34 2.35".split()},
    "libc.so.6": ({"GLIBC_2." + str(n) for n in (*range(3, 19), *range(22, 37))}
                  | {"GLIBC_2." + v for v in "2.5 2.6 3.2 3.3 3.4".split()}),
    "libm.so.6": {"GLIBC_2." + v for v in "2.5 4 15 18 23 24 25 26 27 28 29 31 32 35".split()},
    "libgcc_s.so.1": {"GCC_" + v for v in "3.0 3.3 3.3.1 3.4 3.4.2 3.4.4 4.0.0 4.2.0 4.3.0 4.7.0 4.8.0 7.0.0 12.0.0".split()},
    "libstdc++.so.6": ({"CXXABI_1.3", "GLIBCXX_3.4"} | {"CXXABI_1.3." + str(i) for i in range(1, 14)}
                       | {"GLIBCXX_3.4." + str(i) for i in range(1, 31)}),
}
HEADER = Struct("<16sHHIQQQIHHHHHH")
SEGMENT = Struct("<IIQQQQQQ")
DYNAMIC = Struct("<qQ")
NEED = Struct("<HHIII")
AUX = Struct("<IHHII")


def _require(ok, message):
    if not ok:
        raise ValueError("Invalid EGL executable: " + message)


def _segments(data):
    _require(len(data) >= HEADER.size, "truncated header")
    ident, kind, machine, version, entry, offset, _, _, hs, ps, count, *_ = HEADER.unpack_from(data)
    _require(ident.startswith(b"\x7fELF\x02\x01\x01") and kind in (2, 3) and machine == 62 and version == 1,
             "expected Linux x86-64")
    _require(hs == HEADER.size and ps == SEGMENT.size and 0 < count <= 128 and hs <= offset <= len(data) - ps * count,
             "program headers")
    loads, loaders, dynamic = [], [], []
    for i in range(count):
        tag, flags, pos, address, _, size, mem, _ = SEGMENT.unpack_from(data, offset + i * ps)
        _require(pos + size <= len(data), "truncated segment")
        if tag == 1:  # PT_LOAD
            _require(size <= mem, "load size")
            loads.append((address, address + size, pos, flags))
        elif tag == 2:  # PT_DYNAMIC
            dynamic.append((pos, address, size))
        elif tag == 3:  # PT_INTERP
            loaders.append(data[pos:pos + size])
    _require(loaders == [b"/lib64/ld-linux-x86-64.so.2\0"] and len(dynamic) == 1, "loader or dynamic table")
    _require(entry > 0 and any(a <= entry < b and flags & 1 for a, b, _, flags in loads), "entry point")

    def locate(addr, size):
        parts = [p + addr - a for a, b, p, _ in loads if a <= addr and addr + size <= b]
        _require(len(parts) == 1, "unmapped or overlapping data")
        return parts[0]

    pos, address, size = dynamic[0]
    _require(locate(address, size) == pos and 0 < size <= 4096 and size % DYNAMIC.size == 0, "dynamic table")
    return locate, data[pos:pos + size]


def requirements(data):
    """Check the dynamic loader, DT_NEEDED and DT_VERNEED, independent of section headers."""
    locate, dynamic = _segments(data)
    libs, tags = [], {}
    for tag, value in DYNAMIC.iter_unpack(dynamic):
        if tag == 0:
            break
        if tag == 1:
            libs.append(value)
        elif tag in (5, 10, 0x6ffffffe, 0x6fffffff):
            _require(tag not in tags, "duplicate dynamic info")
            tags[tag] = value
        elif tag in (15, 29):  # DT_RPATH, DT_RUNPATH
            raise ValueError("Unexpected EGL library search path")
    else:
        raise ValueError("Unterminated EGL dynamic table")
    _require(len(tags) == 4 and 0 < len(libs) <= len(PROVIDED), "missing or excess dynamic info")
    start = locate(tags[5], tags[10])
    strings = data[start:start + tags[10]]

    def name(off):
        end = strings.find(b"\0", off, off + 128)
        _require(0 < off < end and strings[off:end].isascii(), "invalid dynamic string")
        return strings[off:end].decode("ascii")

    result = {name(i): [] for i in libs}
    _require(len(result) == len(libs) and result.keys() <= PROVIDED.keys(), "unexpected linked library")
    addr, count = tags[0x6ffffffe], tags[0x6fffffff]
    _require(0 < count <= len(result), "version table size")
    for i in range(count):
        version, total, file, aux, step = NEED.unpack_from(data, locate(addr, NEED.size))
        lib = name(file)
        _require(version == 1 and lib in result and not result[lib] and 0 < total <= 128 and aux >= NEED.size,
                 "invalid version provider")
        cursor = addr + aux
        for j in range(total):
            _, _, _, index, delta = AUX.unpack_from(data, locate(cursor, AUX.size))
            label = name(index)
            _require(label in PROVIDED[lib], f"{lib} does not provide {label} in the target image")
            result[lib].append(label)
            _require(delta >= AUX.size if j + 1 < total else delta == 0, "version list extent")
            cursor += delta
        _require(addr + step >= cursor + AUX.size if i + 1 < count else step == 0, "provider list extent")
        addr += step
    return {lib: sorted(labels) for lib, labels in result.items()}
