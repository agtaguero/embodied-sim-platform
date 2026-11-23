"""Build source-only public wheels for the selected, enrolled native image lock."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[2] / "config/runtime-specs"
SPECS = {"robocasa-mimicgen": ROOT / "robocasa/mimicgen-build-sdists.json",
         "libero-replay": ROOT / "libero/generation-build-sdists.json"}
MIRROR = "https://pypi.tuna.tsinghua.edu.cn"


def archive(row, cache, stage):
    cached = cache / row["source"]
    if cached.is_file():
        data = cached.read_bytes()
    else:
        official = urlsplit(row["url"])
        if official.scheme != "https" or official.netloc != "files.pythonhosted.org":
            raise ValueError("Unexpected registered sdist host")
        for url in (MIRROR + official.path, row["url"]):
            try:
                with urlopen(url, timeout=20) as response:
                    if urlsplit(response.url).scheme != "https":
                        raise ValueError("Source archive must use HTTPS")
                    data = response.read(row["source_bytes"] + 1)
                break
            except (URLError, TimeoutError):
                if url == row["url"]:
                    raise
    if len(data) != row["source_bytes"] or sha256(data).hexdigest() != row["source_sha256"]:
        raise ValueError("Source archive differs from its registered checksum")
    target = stage / row["source"]
    target.write_bytes(data)
    return target


def prepare(args):
    spec = json.loads(SPECS[args.recipe].read_bytes())
    version = subprocess.check_output([args.python, "-I", "-c", "import platform;print(platform.python_version())"],
                                      text=True).strip()
    if version != spec["python_version"]:
        raise ValueError("Use the registered CPython version for these native wheels")
    environment = {**os.environ, "PYTHONHASHSEED": "0", "CFLAGS": "-g0", "SOURCE_DATE_EPOCH": str(spec["source_date_epoch"]),
                   "LC_ALL": "C.UTF-8", "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1"}
    for option in ("UV_DEFAULT_INDEX", "UV_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL",
                   "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL"):
        environment.pop(option, None)
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output) as temp:
        stage = Path(temp)
        constraints = stage / "constraints.txt"
        constraints.write_text("".join(f"{k}=={v}\n" for k, v in sorted(spec["build_constraints"].items())))
        for row in spec["sdists"]:
            wheel = args.output / row["wheel"]
            if not wheel.is_file():
                source = archive(row, args.cache, stage)
                command = [args.uv, "build", source, "--wheel", "--no-sources", "--no-config", "--no-python-downloads",
                           "--python", args.python, "--build-constraints", constraints, "--cache-dir", args.uv_cache,
                           "--out-dir", stage]
                for origin in (["--offline"], ["--default-index", MIRROR + "/simple"], ["--default-index", "https://pypi.org/simple"]):
                    build = subprocess.run([*command, *origin], env=environment,
                                           umask=int(spec["wheel_umask"], 8) if "wheel_umask" in spec else -1)
                    if build.returncode == 0:
                        break
                build.check_returncode()
                built = stage / row["wheel"]
                if sha256(built.read_bytes()).hexdigest() != row["wheel_sha256"]:
                    raise ValueError("Rebuilt wheel differs from the enrolled image lock: " + row["name"])
                try:
                    os.link(built, wheel)
                except FileExistsError:
                    pass
            if sha256(wheel.read_bytes()).hexdigest() != row["wheel_sha256"]:
                raise ValueError("Existing wheel differs from the enrolled image lock: " + row["name"])
            print(wheel.name, row["wheel_sha256"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe", choices=SPECS, default="robocasa-mimicgen")
    for option in ("uv", "python", "cache", "uv-cache", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    prepare(parser.parse_args())
