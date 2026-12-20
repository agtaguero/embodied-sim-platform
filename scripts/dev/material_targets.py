"""Target markers for the Bookworm-based Python 3.10 and 3.11 material checks."""

from functools import lru_cache

from packaging.tags import compatible_tags, cpython_tags


def target_environment(python):
    version = {"3.10": "3.10.12", "3.11": "3.11.16"}[python]
    return {
        "python_version": python, "python_full_version": version, "implementation_version": version,
        "implementation_name": "cpython", "platform_python_implementation": "CPython",
        "platform_machine": "x86_64", "sys_platform": "linux", "platform_system": "Linux",
        "os_name": "posix", "platform_release": "", "platform_version": "", "extra": "",
    }


@lru_cache(maxsize=None)
def target_tags(python):
    # Each planned Python base is Debian Bookworm x86-64, glibc 2.36. Do not inherit host tags.
    version = tuple(map(int, python.split(".")))
    abi = "cp" + python.replace(".", "")
    platforms = [f"manylinux_2_{minor}_x86_64" for minor in range(36, 4, -1)]
    platforms.extend(label + "_x86_64" for label in ("manylinux2014", "manylinux2010", "manylinux1", "linux"))
    return frozenset(cpython_tags(version, [abi], platforms)) | frozenset(compatible_tags(version, abi, platforms))
