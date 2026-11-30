"""Seekable, digest-bound model bytes and per-model metadata for large catalogues."""
from functools import lru_cache
import hashlib
import json
import re
import zlib

from ..cluster_execution.artifacts import ordinary
from .files import MAX_FILE

PACK = "geometry.pack"
PACKAGE_METADATA_BYTES = 4 * 1024**2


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

    def _range(self, offset, size, sha, *, read):
        if (type(offset) is not int or type(size) is not int or not re.fullmatch("[0-9a-f]{64}", sha)
                or not 0 <= offset <= offset + size <= self.row["size_bytes"]):
            raise ValueError("Member lies outside its published geometry pack")
        if read:
            return self.objects.read_member(self.row["object_key"], self.row["version_id"], self.row["size_bytes"],
                                            offset, size, sha)

    def blob(self, sha, size, *, read):
        location = self.offsets[sha]
        if not isinstance(location, list):
            return self._range(location, size, sha, read=read)
        offset, encoded_size, encoded_sha = location
        if not 0 < encoded_size < size <= MAX_FILE:
            raise ValueError("Invalid compressed model file length")
        encoded = self._range(offset, encoded_size, encoded_sha, read=read)
        if read:
            decoder = zlib.decompressobj()
            try:
                raw = decoder.decompress(encoded, size + 1)
            except zlib.error as exc:
                raise ValueError("Invalid compressed model file") from exc
            if (len(raw) != size or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail
                    or hashlib.sha256(raw).hexdigest() != sha):
                raise ValueError("Unpacked model file differs from its declared content")
            return raw
