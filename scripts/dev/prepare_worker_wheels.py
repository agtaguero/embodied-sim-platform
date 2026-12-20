"""Prepare an offline, hash-locked wheelhouse using the target Python interpreter."""

from __future__ import annotations

import argparse
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import URLError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

try:
    from packaging.tags import sys_tags
    from packaging.utils import canonicalize_name, InvalidWheelFilename, parse_wheel_filename
    from packaging.version import Version
except ModuleNotFoundError as error:
    if error.name != "packaging":
        raise
    # A fresh, digest-pinned Python base has pip before the locked runtime packages.
    from pip._vendor.packaging.tags import sys_tags
    from pip._vendor.packaging.utils import canonicalize_name, InvalidWheelFilename, parse_wheel_filename
    from pip._vendor.packaging.version import Version

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.dev.build_capability_image import locked_wheel_requirements, stage_local_wheel, stage_wheel

MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple/"
PYPI = "https://pypi.org/simple/"
TORCH_PACKAGES = {"torch", "torchvision", "torchaudio"}


class WheelLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and "data-yanked" not in attrs and attrs.get("href"):
            self.links.append(attrs["href"])


def require_https(url):
    address = urlsplit(url)
    if address.scheme != "https" or not address.hostname or address.username or address.password:
        raise ValueError("Wheel sources must use credential-free HTTPS")


class HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    require_https(url)
    return build_opener(HTTPSRedirect()).open(Request(url, headers={"Accept": "text/html"}), timeout=30)


def identity(filename, ranks):
    try:
        package, version, _, tags = parse_wheel_filename(filename)
    except InvalidWheelFilename:
        return None
    compatible = [ranks[tag] for tag in tags if tag in ranks]
    return (package, version, min(compatible)) if compatible else None


def index_candidates(index, package, version, hashes, ranks, opener):
    url = urljoin(index, package + "/")
    with opener(url) as response:
        body = response.read(24 * 1024**2 + 1)
        if len(body) > 24 * 1024**2:
            raise ValueError("Wheel index response exceeded 24 MiB")
        links = WheelLinks()
        links.feed(body.decode("utf-8"))
        base = response.geturl()
    candidates = []
    for href in links.links:
        remote = urljoin(base, href)
        address = urlsplit(remote)
        filename = unquote(address.path.rsplit("/", 1)[-1])
        if "/" in filename or "\\" in filename:
            continue
        matched = identity(filename, ranks)
        if matched and matched[:2] == (package, version):
            advertised = address.fragment.removeprefix("sha256=")
            if not address.fragment.startswith("sha256=") or advertised in hashes:
                candidates.append((matched[2], filename, remote))
    return sorted(candidates)


def prepare(lock, caches, output, *, mirror=MIRROR, pytorch_channel=None, opener=fetch, offline=False):
    ranks = {tag: i for i, tag in enumerate(sys_tags())}
    lines = locked_wheel_requirements(lock.read_bytes())
    if not offline or output not in caches:
        output.mkdir(parents=True, exist_ok=True)
    local = {}
    # A warm build cache must not disguise missing operator-supplied inputs.
    for order, directory in enumerate(caches if offline else [output, *caches]):
        if not directory.is_dir():
            raise ValueError("Missing wheel cache directory: " + str(directory))
        for path in directory.glob("*.whl"):
            matched = identity(path.name, ranks)
            if matched and path.is_file() and not path.is_symlink():
                local.setdefault(matched[:2], []).append((order, matched[2], path))

    rows = []
    for line in lines:
        spec, *pins = line.split()
        name, version_text = spec.split("==")
        package = canonicalize_name(name.partition("[")[0])
        version = Version(version_text)
        hashes = {pin.removeprefix("--hash=sha256:") for pin in pins}
        for _, _, path in sorted(local.get((package, version), [])):
            target = output / path.name
            checksum = stage_local_wheel(path, target, hashes)
            if checksum is None:
                continue
            origin = "wheelhouse" if path == target else "cache"
            break
        else:
            if offline:
                raise ValueError("Missing compatible, hash-verified local wheel for " + spec)
            sources = [("mirror", mirror.rstrip("/") + "/"), ("pypi", PYPI)]
            if pytorch_channel and package in TORCH_PACKAGES:
                sources = [("pytorch-" + pytorch_channel, "https://download.pytorch.org/whl/" + pytorch_channel + "/")]
            for origin, index in sources:
                try:
                    candidates = index_candidates(index, package, version, hashes, ranks, opener)
                    if not candidates:
                        continue
                    _, name, remote = candidates[0]
                    target = output / name
                    with opener(remote) as stream:
                        checksum = stage_wheel(stream, target, hashes)
                        if checksum is None:
                            raise ValueError("Wheel failed its locked SHA-256: " + target.name)
                    break
                except (URLError, TimeoutError, ConnectionError):
                    continue
            else:
                raise ValueError("No compatible, hash-locked wheel from the configured sources for " + spec)
        rows.append({"requirement": spec, "file": target.name, "sha256": checksum,
                     "bytes": target.stat().st_size, "source": origin})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--cache", action="append", type=Path, default=[], help="Existing wheel directory, repeatable")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--install", action="store_true", help="Install the verified lock with the target interpreter")
    parser.add_argument("--no-deps", action="store_true", help="Install only the explicitly listed distribution subset")
    parser.add_argument("--offline", action="store_true", default=os.environ.get("SIM_BUILD_OFFLINE") == "1",
                        help="Require compatible verified inputs from the supplied cache directories")
    parser.add_argument("--mirror", default=MIRROR, help="HTTPS simple index for ordinary PyPI wheels")
    parser.add_argument("--pytorch-channel", help="Official PyTorch channel enrolled for this lock (e.g. cu126 or cpu)")
    args = parser.parse_args()
    if args.pytorch_channel and not re.fullmatch(r"cu[0-9]{3}|cpu", args.pytorch_channel):
        parser.error("Expected cuNNN or cpu as the PyTorch channel")
    if args.no_deps and not args.install:
        parser.error("--no-deps requires --install")
    wheels = args.output
    if args.install and args.offline:
        # BuildKit already exposes the selected files as a read-only bind mount. Avoid a second
        # persistent copy per cache namespace. Both the target ABI and pip hashes are still checked.
        if len(args.cache) != 1:
            parser.error("Direct offline installation requires exactly one staged wheel directory")
        wheels = args.cache[0]
    rows = prepare(args.lock, args.cache, wheels, mirror=args.mirror,
                   pytorch_channel=args.pytorch_channel, offline=args.offline)
    print(json.dumps({"lock_sha256": hashlib.sha256(args.lock.read_bytes()).hexdigest(), "wheels": rows}, indent=2))
    if args.install:
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--no-index", "--find-links", str(wheels),
            "--no-cache-dir", "--only-binary=:all:", "--require-hashes", *(["--no-deps"] if args.no_deps else []),
            "-r", str(args.lock),
        ], check=True)


if __name__ == "__main__":
    main()
