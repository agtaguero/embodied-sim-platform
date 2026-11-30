"""Seekable, digest-bound model bytes and per-model metadata for large catalogues."""
from functools import lru_cache
import hashlib
import json
import re
from typing import NamedTuple
import zlib

from ..cluster_execution.artifacts import ordinary
from .files import MAX_FILE

PACK = "geometry.pack"
PACKAGE_METADATA_BYTES = 4 * 1024**2
TRANSFER_PART_BYTES = 512 * 1024


class PackMember(NamedTuple):
    offset: int
    size_bytes: int
    sha256: str
    encoding: str


def write_pack(target, directory, sizes, packages):
    offsets, package_index = {}, {}
    with target.open("xb") as stream:
        for sha, size in sorted(sizes.items()):
            with ordinary(directory, "blobs/" + sha).open("rb") as source:
                raw = source.read(size + 1)
            if len(raw) != size or hashlib.sha256(raw).hexdigest() != sha:
                raise ValueError("Catalogue blob differs from its declaration")
            offset = stream.tell()
            encoded = zlib.compress(raw, 1) if size >= 4096 else raw
            if len(encoded) < size * 0.90:
                offsets[sha] = [offset, len(encoded), hashlib.sha256(encoded).hexdigest()]
                stream.write(encoded)
            else:
                offsets[sha] = offset
                stream.write(raw)
        for identifier, data in sorted(packages.items()):
            raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
            if len(raw) > PACKAGE_METADATA_BYTES:
                raise ValueError("Model package metadata exceeds its read budget")
            package_index[identifier] = [stream.tell(), len(raw), hashlib.sha256(raw).hexdigest()]
            stream.write(raw)
        return offsets, package_index, stream.tell()


class GeometryPack:
    def __init__(self, sealed, offsets, packages):
        self.objects = sealed.objects
        self.row = row = sealed.row(PACK)
        self.offsets = offsets
        # The cache must not retain its owning catalogue after an explicit refresh.
        @lru_cache(maxsize=32)
        def package(identifier):
            offset, size, sha = packages[identifier]
            if not 0 < size <= PACKAGE_METADATA_BYTES:
                raise ValueError("Model package metadata exceeds its read budget")
            return json.loads(sealed.objects.read_member(row["object_key"], row["version_id"], row["size_bytes"],
                                                        offset, size, sha))

        self.package = package

    def member(self, sha, size):
        if type(size) is not int or not 0 <= size <= MAX_FILE or not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("Invalid published file identity or size")
        location = self.offsets[sha]
        if isinstance(location, list):
            offset, stored_size, stored_sha = location
            if type(stored_size) is not int or not 0 < stored_size < size:
                raise ValueError("Invalid compressed model file length")
            member = PackMember(offset, stored_size, stored_sha, "deflate")
        else:
            member = PackMember(location, size, sha, "identity")
        if (type(member.offset) is not int or not re.fullmatch("[0-9a-f]{64}", member.sha256)
                or not 0 <= member.offset <= member.offset + member.size_bytes <= self.row["size_bytes"]):
            raise ValueError("Member lies outside its published geometry pack")
        return member

    def read(self, member, reader=None):
        read_member = reader or self.objects.read_member
        return read_member(self.row["object_key"], self.row["version_id"], self.row["size_bytes"],
                           member.offset, member.size_bytes, member.sha256)

    def blob(self, sha, size, *, read):
        member = self.member(sha, size)
        if not read:
            return
        encoded = self.read(member)
        if member.encoding == "identity":
            return encoded
        decoder = zlib.decompressobj()
        try:
            raw = decoder.decompress(encoded, size + 1)
        except zlib.error as exc:
            raise ValueError("Invalid compressed model file") from exc
        if (len(raw) != size or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail
                or hashlib.sha256(raw).hexdigest() != sha):
            raise ValueError("Unpacked model file differs from its declared content")
        return raw
