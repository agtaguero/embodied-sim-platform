"""Build a local OCI capability image from a Git commit and hash-locked materials."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r"[^\s@]+@sha256:[a-f0-9]{64}\Z")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
COMMON = ["local_platform", "config", "contracts", "scripts", "docs/validation"]


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def archive(root, commit, paths, target):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tar") as tar:
        subprocess.run(
            ["git", "-C", str(root), "archive", commit, "--format=tar", "--output", tar.name, "--", *paths], check=True
        )
        subprocess.run(["tar", "-xf", tar.name, "-C", str(target)], check=True)


def pinned(image):
    if not isinstance(image, str) or not DIGEST.fullmatch(image):
        raise ValueError("Each base image must be repository@sha256:digest")
    return image


def source_path(name):
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[A-Za-z0-9_ /.+-]+", name)
        or name.startswith("-")
        or PurePosixPath(name).is_absolute()
        or any(p in {"", ".", ".."} or p.startswith(".") for p in name.split("/"))
    ):
        raise ValueError("Expected a canonical source path")
    return name


def registered_source(catalog, component):
    if component is None:
        return catalog["revision"], catalog.get("repository") or catalog.get("url")
    record = catalog.get("submodules", {}).get(component)
    if record is None and component == "curobo":
        record = catalog.get(component)
    if isinstance(record, dict) and "revision" in record:
        return record["revision"], record.get("repository")
    revision = catalog.get("source_revisions", {}).get(component) or catalog.get(component + "_revision")
    if not isinstance(revision, str) or component in {"asset", "assets", "runtime_assets", "checkpoint"}:
        raise ValueError("Unregistered native source component")
    return revision, None


def sparse_source(checkout, commit, paths, target):
    """Keep the upstream commit and tracked index for normal native Git identity checks."""
    entries = subprocess.check_output(["git", "-C", str(checkout), "ls-tree", "-r", "-t", "-z", commit])
    objects = {commit}
    selected = set()
    for entry in filter(None, entries.split(b"\0")):
        header, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        path = raw_path.decode()
        if kind == "tree":
            objects.add(oid)
        elif any(path == p or path.startswith(p + "/") for p in paths):
            if (
                mode not in {"100644", "100755"}
                or any(
                    part.startswith(".") and part not in {".gitmodules", ".gitignore", ".python-version"}
                    for part in PurePosixPath(path).parts
                )
                or Path(path).suffix.lower()
                in {
                    ".pt",
                    ".pth",
                    ".bin",
                    ".ckpt",
                    ".safetensors",
                    ".sqlite",
                    ".sqlite3",
                    ".db",
                    ".log",
                    ".pem",
                    ".key",
                    ".zip",
                    ".tar",
                    ".mp4",
                    ".parquet",
                    ".npz",
                    ".npy",
                    ".pkl",
                }
            ):
                raise ValueError("Select ordinary native code files and materialize datasets and weights separately")
            objects.add(oid)
            selected.add(path)
    if not selected or any(not any(p == s or s.startswith(p + "/") for s in selected) for p in paths):
        raise ValueError("A registered native source selection is empty")
    objects.add(git(checkout, "rev-parse", commit + "^{tree}"))
    target.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", "--template=", str(target)], check=True)
    with tempfile.TemporaryFile() as pack:
        subprocess.run(
            ["git", "-C", str(checkout), "pack-objects", "--stdout"],
            input=("\n".join(sorted(objects)) + "\n").encode(),
            stdout=pack,
            check=True,
        )
        pack.seek(0)
        subprocess.run(
            ["git", "-C", str(target), "index-pack", "--stdin", "--fix-thin"],
            stdin=pack,
            stdout=subprocess.DEVNULL,
            check=True,
        )
    repo = target / ".git"
    (repo / "shallow").write_text(commit + "\n")
    (repo / "HEAD").write_text(commit + "\n")
    (repo / "info").mkdir(exist_ok=True)
    (repo / "info/sparse-checkout").write_text("".join("/" + p + "\n" for p in paths))
    git(target, "config", "core.sparseCheckout", "true")
    git(target, "config", "core.sparseCheckoutCone", "false")
    git(target, "read-tree", "-mu", commit)
    if git(target, "rev-parse", "HEAD") != commit or git(target, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Native source identity did not survive sparse materialization")


def system_lock(descriptor, entry, materials):
    if set(entry) != {"lock", "lock_sha256"}:
        raise ValueError("System libraries require a digest-locked package inventory")
    raw = (descriptor.parent / entry["lock"]).read_bytes()
    if sha256(raw).hexdigest() != entry["lock_sha256"]:
        raise ValueError("System package inventory differs from its declared digest")
    doc = json.loads(raw)
    if doc.get("schema") != "sim-platform-debian-packages.v1" or not doc.get("packages"):
        raise ValueError("Expected a nonempty Debian package inventory")
    for package in doc["packages"]:
        uri = urlparse(package["url"])
        if (
            uri.scheme != "https"
            or uri.hostname not in {"deb.debian.org", "security.debian.org"}
            or uri.username
            or uri.password
            or uri.query
            or uri.fragment
            or not uri.path.endswith(".deb")
            or not re.fullmatch(r"[a-f0-9]{64}", package["sha256"])
            or type(package["size"]) is not int
            or package["size"] <= 0
        ):
            raise ValueError("Invalid signed Debian package identity")
    (materials / "system.json").write_bytes(raw)
    return entry["lock_sha256"]


def native_materials(descriptor, context):
    spec = json.loads(descriptor.read_text())
    if (
        not {"schema", "base_image", "runtimes", "sources"}
        <= set(spec)
        <= {"schema", "base_image", "runtimes", "sources", "system_packages"}
        or spec["schema"] != "sim-platform-runtime-build.v1"
        or not isinstance(spec["runtimes"], list)
        or not spec["runtimes"]
    ):
        raise ValueError("Unsupported native runtime build")
    materials = context / "native-materials"
    materials.mkdir()
    inventory = {"runtimes": [], "sources": [], "catalog_bindings": {}}
    if "system_packages" in spec:
        inventory["system_sha256"] = system_lock(descriptor, spec["system_packages"], materials)
    else:
        (materials / "system.json").write_text("{}\n")
    for runtime in spec["runtimes"]:
        required = {"name", "python", "version", "lock", "lock_sha256", "imports"}
        if not required <= set(runtime) <= required | {"catalog_id"} or not NAME.fullmatch(runtime["name"]):
            raise ValueError("Invalid native environment description")
        if "catalog_id" in runtime:
            key = runtime["catalog_id"]
            if not NAME.fullmatch(key) or key in inventory["catalog_bindings"]:
                raise ValueError("Duplicate or invalid image runtime binding")
            inventory["catalog_bindings"][key] = runtime["name"]
        if (
            not PurePosixPath(runtime["python"]).is_absolute()
            or ".." in PurePosixPath(runtime["python"]).parts
            or not re.fullmatch(r"3\.\d+", runtime["version"])
            or not runtime["imports"]
            or any(
                not isinstance(m, str) or any(not p.isidentifier() for p in m.split(".")) for m in runtime["imports"]
            )
        ):
            raise ValueError("Invalid image interpreter or runtime import check")
        lock = descriptor.parent / runtime["lock"]
        content = lock.read_bytes()
        if sha256(content).hexdigest() != runtime["lock_sha256"]:
            raise ValueError("Native environment lock differs from its declared digest")
        # Only ordinary exact pins and their approved hashes enter the dependency layer.
        # Source packages and CUDA runtimes can also be built upstream into a pinned base.
        lines = [
            s.strip()
            for s in content.decode().replace("\\\n", " ").splitlines()
            if s.strip() and not s.lstrip().startswith("#")
        ]
        if not lines or any(
            not re.fullmatch(
                r"[A-Za-z0-9_.-]+(?:\[[A-Za-z0-9_,.-]+\])?==[\w.+!-]+(?:\s+--hash=sha256:[a-f0-9]{64})+", s
            )
            for s in lines
        ):
            raise ValueError("Native environments require exact, SHA-256 locked wheel requirements")
        dest = materials / "locks" / (runtime["name"] + ".txt")
        dest.parent.mkdir(exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(content)
        inventory["runtimes"].append({k: runtime[k] for k in ("name", "version", "python", "lock_sha256", "imports")})
    for source in spec["sources"]:
        if (
            not {"family", "checkout", "name", "paths"}
            <= set(source)
            <= {"family", "checkout", "name", "paths", "component", "destination"}
            or not NAME.fullmatch(source["family"])
            or not NAME.fullmatch(source["name"])
        ):
            raise ValueError("Invalid native source description")
        trusted = json.loads((context / "config/runtime-specs" / source["family"] / "source.json").read_text())
        commit, origin = registered_source(trusted, source.get("component"))
        paths = [source_path(p) for p in source["paths"]]
        if not paths or not re.fullmatch(r"[a-f0-9]{40}", commit):
            raise ValueError("Native sources require a registered commit and explicit checkout paths")
        checkout = (descriptor.parent / source["checkout"]).resolve()
        if git(checkout, "rev-parse", "--verify", commit + "^{commit}") != commit:
            raise ValueError("Native source commit is absent")
        destination = source_path(source.get("destination", source["name"]))
        target = materials / "sources" / destination
        if "/" in destination:
            parent = next((p for p in target.parents if (p / ".git").is_dir()), None)
            if parent is None or not parent.is_relative_to(materials / "sources"):
                raise ValueError("Build the registered parent repository before its submodule")
            nested = git(parent, "ls-tree", "HEAD", "--", target.relative_to(parent).as_posix()).split("\t", 1)[0]
            if nested != "160000 commit " + commit:
                raise ValueError("Native submodule differs from its parent's registered gitlink")
        if target.exists():
            raise ValueError("Duplicate native source destination")
        sparse_source(checkout, commit, paths, target)
        inventory["sources"].append(
            {
                "name": source["name"],
                "destination": destination,
                "catalog": source["family"],
                "component": source.get("component"),
                "repository": origin,
                "commit": commit,
                "paths": paths,
            }
        )
    (materials / "sources").mkdir(exist_ok=True)
    (materials / "inventory.json").write_text(json.dumps(inventory, sort_keys=True) + "\n")
    return pinned(spec["base_image"]), inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capability", choices=["control", "cpu-resource", "cpu-data", "web", "native"])
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--python-image")
    parser.add_argument("--export-python-image")
    parser.add_argument("--node-image")
    parser.add_argument("--web-image")
    parser.add_argument("--native-build", type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    commit = git(ROOT, "rev-parse", "--verify", "--end-of-options", args.commit + "^{commit}")
    if args.receipt.exists():
        parser.error("Choose a new local receipt path")
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sim-image-") as directory:
        tmp = Path(directory)
        context = tmp / "context"
        web = args.capability == "web"
        archive(
            ROOT, commit, ["apps/web", "config/version.json", "config/kubernetes/images"] if web else COMMON, context
        )
        materials = {}
        if web:
            filename = "Dockerfile.web"
            arguments = {"NODE_IMAGE": pinned(args.node_image), "WEB_IMAGE": pinned(args.web_image)}
            target = []
        elif args.capability == "native":
            if not args.native_build:
                parser.error("--native-build selects the locked native/provider environments")
            filename = "Dockerfile.native"
            base, materials = native_materials(args.native_build, context)
            arguments = {"NATIVE_IMAGE": base}
            target = []
        else:
            filename = "Dockerfile.platform"
            arguments = {"PYTHON_IMAGE": pinned(args.python_image)}
            if args.capability == "cpu-data":
                arguments["EXPORT_PYTHON_IMAGE"] = pinned(args.export_python_image)
            target = ["--target", args.capability]
        definition = context / "config/kubernetes/images" / filename
        inputs = {
            "source_commit": commit,
            "capability": args.capability,
            "base_images": arguments,
            "native": materials,
            "dockerfile_sha256": sha256(definition.read_bytes()).hexdigest(),
        }
        key = sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:12]
        tag = f"sim-platform-local/{args.capability}:{commit[:12]}-{key}"
        metadata = tmp / "build.json"
        cmd = [
            "docker",
            "buildx",
            "build",
            "--load",
            "--provenance=false",
            "--tag",
            tag,
            "--metadata-file",
            str(metadata),
            "-f",
            str(definition),
            *target,
        ]
        for name, value in {**arguments, "SOURCE_COMMIT": commit}.items():
            cmd.extend(["--build-arg", name + "=" + value])
        subprocess.run([*cmd, str(context)], check=True)
        digest = json.loads(metadata.read_text())["containerimage.digest"]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("The builder did not report a manifest digest")
        result = {"schema": "sim-platform-image-receipt.v1", **inputs, "local_tag": tag, "manifest_digest": digest}
        with args.receipt.open("x") as stream:
            json.dump(result, stream, indent=2, sort_keys=True)
            stream.write("\n")
        print(tag, digest, commit)


if __name__ == "__main__":
    main()
