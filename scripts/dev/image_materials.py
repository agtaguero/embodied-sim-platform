"""Read approved objects from an immutable offline material catalog."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def build_input_name(name):
    """Only separately locked build archives and their JSON provenance are eligible."""
    return isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\.(?:json|tar(?:\.gz|\.xz)?)", name)


class MaterialCatalog:
    """The manifest identifies candidates. Committed locks still decide what can be staged."""

    def __init__(self, manifest, checksum, scratch):
        manifest = Path(manifest).absolute()
        if (not re.fullmatch("[a-f0-9]{64}", checksum or "") or manifest.name != "catalog.json"
                or manifest.parent.parent.name != "manifests" or not manifest.is_file()
                or manifest != manifest.resolve()):
            raise ValueError("Select an ordinary manifests/BATCH/catalog.json and an independent SHA-256")
        raw = manifest.read_bytes()
        if sha256(raw).hexdigest() != checksum:
            raise ValueError("Material catalog digest mismatch")
        doc = json.loads(raw)
        if (doc.get("schema") != "sim-local.materials-catalog.v1" or doc.get("batch") != manifest.parent.name
                or not isinstance(doc.get("items"), dict) or not isinstance(doc.get("objects"), dict)):
            raise ValueError("Unsupported material catalog or wrong batch")
        self.checksum = checksum
        self.root = manifest.parents[2]
        self.scratch = scratch
        self._objects = doc["objects"]
        self.wheels = {}
        self.sdists = {}
        self.build_inputs = {}
        self.debs = {}
        self.npm = {}
        self.packs = {}
        self.external = set()
        self._opened = {}
        self._used = set()
        for row in doc["items"].values():
            if row["state"] != "cached":
                continue
            kind = row["kind"]
            if kind not in {"wheel", "sdist", "deb", "npm", "git-pack", "build-input"}:
                continue
            digest = row["blob_sha256"]
            if not re.fullmatch("[0-9a-f]{64}", digest) or digest not in self._objects:
                raise ValueError("Unknown material object")
            if kind in {"wheel", "sdist", "deb", "build-input"} and row.get("expected_sha256") != digest:
                raise ValueError("Cached release does not match its catalog pin")
            if kind == "wheel":
                key, targets = row["filename"], self.wheels
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*\.whl", key):
                    raise ValueError("Invalid catalog wheel filename")
            elif kind == "sdist":
                key, targets = row["filename"], self.sdists
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*\.tar\.gz", key):
                    raise ValueError("Invalid catalog sdist filename")
            elif kind == "build-input":
                if not build_input_name(row["filename"]):
                    raise ValueError("Invalid catalog build input filename")
                key, targets, digest = digest, self.build_inputs, row["filename"]
            elif kind == "deb":
                key, targets = digest, self.debs
            elif kind == "npm":
                key, targets = row["expected_sha512"], self.npm
                if not re.fullmatch("[a-f0-9]{128}", key):
                    raise ValueError("Invalid npm release identity")
            else:
                if row.get("format") != "git-pack-v2-sparse" or any(
                    not re.fullmatch("[0-9a-f]{40}", row[field]) for field in ("root_tree", "version")
                ):
                    raise ValueError("Invalid sparse Git pack")
                key, targets = (row["name"], row["version"]), self.packs
                digest = (digest, row["root_tree"])
            if targets.setdefault(key, digest) != digest:
                raise ValueError("Conflicting entries for the same material")

    def indexes_build_input(self, row):
        """Preview only the identity and size. Read and hash the bytes at staging time."""
        digest = row["sha256"]
        return (self.build_inputs.get(digest) == row["filename"]
                and self._objects[digest]["bytes"] == row["bytes"])

    def blob(self, digest):
        row = self._objects[digest]
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid blob digest")
        name = "blobs/sha256/" + digest[:2] + "/" + digest
        path = self.root / name
        if (row["path"] != name or type(row["bytes"]) is not int or row["bytes"] <= 0
                or path != path.resolve() or not path.is_file() or path.stat().st_size != row["bytes"]):
            raise ValueError("Missing or invalid catalog blob: " + digest)
        self._used.add(digest)
        return path

    def receipt(self):
        result = {"sha256": self.checksum, "objects": sorted(self._used)}
        if self._opened or self.external:
            result["sources"] = [
                {"checkout": k[0], "commit": k[1], "origin": "directory" if k in self.external else "git-pack"}
                for k in sorted(self._opened.keys() | self.external)
            ]
        return result

    def repository(self, name, commit):
        """Open selected Git objects in a disposable bare repository with no remote."""
        key = name, commit
        if key not in self.packs:
            raise ValueError(f"Missing catalog source pack for {name}@{commit}")
        if key in self._opened:
            return self._opened[key]
        checksum, tree = self.packs[key]
        source = self.blob(checksum)
        if self.scratch is None:
            raise ValueError("Source materialization requires a private scratch directory")
        repo = Path(tempfile.mkdtemp(prefix="source-", dir=self.scratch))
        env = {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1"}

        def git(*args, **opts):
            return subprocess.check_output(["git", "-C", str(repo), *args], env=env, **opts).decode().strip()

        # Check bytes before giving the pack to Git. Only selected trees and blobs enter the image.
        with tempfile.TemporaryFile(dir=repo) as sealed, source.open("rb") as reader:
            digest = sha256()
            for block in iter(lambda: reader.read(1024 * 1024), b""):
                digest.update(block)
                sealed.write(block)
            if digest.hexdigest() != checksum:
                raise ValueError("Git pack differs from its catalog digest")
            sealed.seek(0)
            git("init", "--bare", "--quiet", "--template=")
            git("index-pack", "--stdin", stdin=sealed)
        if git("cat-file", "-t", commit) != "commit" or git("rev-parse", commit + "^{tree}") != tree:
            raise ValueError("Source commit or root tree differs from the catalog")
        (repo / "shallow").write_text(commit + "\n")
        (repo / "HEAD").write_text(commit + "\n")
        self._opened[key] = repo
        return repo
