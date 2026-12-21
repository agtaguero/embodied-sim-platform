"""Release inventory and retention for workload images in a private Distribution registry."""

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

if __package__:
    from .release_registry import DIGEST, split_ref
else:
    from release_registry import DIGEST, split_ref

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "config/kubernetes/images/catalog.json"
NAMESPACE = "sim-platform"
REVISION = re.compile(r"r[1-9][0-9]*\Z")
VARIANT = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
RELEASE_TAG = re.compile(r"r[1-9][0-9]*(?:-[a-z][a-z0-9-]*)?\Z")
CANDIDATE_TAG = re.compile(r"(?:build|check-[a-z0-9-]+)-[0-9]{8}-g[0-9a-f]{12}-[0-9a-f]{12}\Z")
LAYER = "config/kubernetes/images/Dockerfile.release"


@contextmanager
def lock(key):
    name = "sim-image-release-" + sha256(key.encode()).hexdigest()[:24]
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    with (base / name).open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def read(path):
    return json.loads(path.read_bytes())


def recover_each(operations):
    """Attempt every independent recovery even if another one fails or is interrupted."""
    errors = []
    for name, operation in operations:
        try:
            operation()
        except BaseException as error:
            errors.append((name, error))
    if len(errors) == 1:
        raise errors[0][1]
    if errors:
        details = ", ".join(f"{name}: {type(error).__name__}: {error}" for name, error in errors)
        raise ValueError(f"Incomplete release recovery ({details})") from errors[0][1]


def write(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        if path.exists():
            os.fchmod(stream.fileno(), path.stat().st_mode & 0o777)
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


def image_key(key, catalog):
    role, _, variant = key.partition("/")
    if role not in catalog or ("/" in key and not VARIANT.fullmatch(variant)):
        raise ValueError(f"Unknown project role or invalid variant: {key}")
    return role, variant


def validate(state, catalog):
    if set(state) != {"current", "rollback"} or not state["current"]:
        raise ValueError("An inventory needs a current release and one rollback slot")
    tags = {}
    recipes = {(item["dockerfile"], item.get("target", "")) for item in catalog.values() if "dockerfile" in item}
    recipes.update({(LAYER, "web"), (LAYER, "application")})
    for release in state.values():
        if release is None:
            continue
        if not REVISION.fullmatch(release["revision"]) or not release["images"]:
            raise ValueError("Expected a nonempty verified release with a Helm revision")
        for key, row in release["images"].items():
            role, variant = image_key(key, catalog)
            _, digest = split_ref(row["source"])
            source = catalog[role]
            if "archive" in source:
                registered = source["dockerfile"] + "#" + source["target"]
                if variant or digest != source["digest"] or row.get("recipe", registered) != registered:
                    raise ValueError(f"Archived role differs from its registered digest or recipe: {key}")
            if "recipe" in row:
                path, _, target = row["recipe"].partition("#")
                if (path, target) not in recipes and (role, path, target) != ("bench-robotwin", LAYER, "robotwin-installation"):
                    raise ValueError(f"Unknown Dockerfile or build target for {key}")
            if "source_commit" in row:
                commit = row["source_commit"]
                if (not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit)
                        or "archive" in source or "upstream" in source or not row.get("recipe")
                        or row["recipe"].partition("#")[0] == LAYER):
                    raise ValueError(f"Invalid source commit for {key}")
            tag = row["tag"]
            if not RELEASE_TAG.fullmatch(tag) or len(tag) > 128 or tag.partition("-")[2] != variant:
                raise ValueError(f"Invalid release tag for {key}: {tag}")
            if tags.setdefault((role, tag), digest) != digest:
                raise ValueError(f"Conflicting digest for {role}:{tag}")
    if state["rollback"] and int(state["rollback"]["revision"][1:]) >= int(state["current"]["revision"][1:]):
        raise ValueError("The rollback must precede the current release")


def advance(state, accepted, expected, catalog):
    previous = state["current"] if state else None
    if state:
        validate(state, catalog)
    rev, sources = accepted["revision"], accepted["images"]
    if not REVISION.fullmatch(rev) or not sources:
        raise ValueError("An accepted release needs a revision and image references")
    inputs = {k: ({"source": v} if isinstance(v, str) else v) for k, v in sources.items()}
    fields = {"source", "recipe", "source_commit"}
    if any(not isinstance(row, dict) or "source" not in row or set(row) - fields for row in inputs.values()):
        raise ValueError("Each release entry needs a source and optional recipe and source commit")
    if previous and rev == previous["revision"]:
        if inputs.keys() == previous["images"].keys() and all(
            all(previous["images"][k].get(field) == value for field, value in row.items()) for k, row in inputs.items()
        ):
            return state
        raise ValueError("This revision has already been recorded with different images")
    if (previous["revision"] if previous else "none") != expected:
        raise ValueError("The current release changed before promotion")
    rows = {}
    for key, row in inputs.items():
        source = row["source"]
        recipe = row.get("recipe")
        metadata = {"source_commit": row["source_commit"]} if "source_commit" in row else {}
        _, variant = image_key(key, catalog)
        _, digest = split_ref(source)
        tag = rev + ("-" + variant if variant else "")
        # A reused artifact keeps its original immutable tag across promotions.
        for old in (state or {}).values():
            item = old and old["images"].get(key)
            if item and split_ref(item["source"])[1] == digest:
                tag = item["tag"]
                recipe = recipe or item.get("recipe")
                if metadata and metadata["source_commit"] != item.get("source_commit"):
                    raise ValueError(f"Cannot change the source commit of an accepted digest for {key}")
                if "source_commit" in item:
                    if recipe != item["recipe"]:
                        raise ValueError(f"Cannot change the build recipe of an accepted digest for {key}")
                    metadata["source_commit"] = item["source_commit"]
                break
        rows[key] = {"tag": tag, "source": source, **metadata}
        if recipe:
            rows[key]["recipe"] = recipe
    result = {"current": {"revision": rev, "images": rows}, "rollback": previous}
    validate(result, catalog)
    return result


def desired(state):
    repos = {}
    for release in state.values():
        if release:
            for key, row in release["images"].items():
                repo = NAMESPACE + "/" + key.partition("/")[0]
                repos.setdefault(repo, {})[row["tag"]] = split_ref(row["source"])
    return repos


def expired(registry, repo, wanted, holds, *, pattern=RELEASE_TAG, completed=None):
    # A manifest can have multiple tags and can be a child of a retained index.
    grouped = {}
    protected = {digest for _, digest in wanted.values()}
    for tag in registry.tags(repo):
        digest = registry.manifest(repo, tag)[0]
        if tag in wanted and wanted[tag][1] != digest:
            raise ValueError(f"Immutable tag collision: {repo}:{tag}")
        grouped.setdefault(digest, []).append(tag)
        if not pattern.fullmatch(tag) or (completed is not None and digest not in completed):
            protected.add(digest)
    protected.update(digest for name, digest in holds if name == repo)
    sources = {digest: source for source, digest in wanted.values()}
    for digest in tuple(protected):
        if registry.manifest(repo, digest, missing=True):
            protected.update(registry.closure(repo, digest))
        elif digest in sources:
            protected.update(registry.closure(sources[digest], digest))
    retiring = {}
    for digest in grouped.keys() - protected:
        for child in registry.retirement_order(repo, digest):
            if child not in protected:
                retiring[child] = sorted(grouped.get(child, ()))
    return retiring


def publish_versions(registry, state, apply):
    wanted = desired(state)
    for dest, tags in wanted.items():
        for tag, (source, digest) in tags.items():
            old = registry.manifest(dest, tag, missing=True)
            if old and old[0] != digest:
                raise ValueError(f"Immutable tag collision: {dest}:{tag}")
            if not old:
                print("publish", f"{dest}:{tag}", source + "@" + digest)
            if apply:
                origin = dest if registry.manifest(dest, digest, missing=True) else source
                registry.copy(origin, digest, dest, tag)


def retire_versions(registry, state, catalog, holds, apply):
    wanted = desired(state)
    for role in catalog:
        repo = NAMESPACE + "/" + role
        for digest, tags in expired(registry, repo, wanted.get(repo, {}), holds or set()).items():
            print("expire", repo + "@" + digest, ",".join(tags))
            if apply:
                if holds is None:
                    raise ValueError("Supply current workload and recovery references with --in-use before expiry")
                registry.retire(repo, digest)


def require_manifest(receipt):
    if (receipt.get("schema") == "sim-platform-local-image.v1"
            or "local_bases" in receipt and receipt.get("manifest_digest") == receipt.get("local_id")):
        raise ValueError("A local configuration ID cannot be used as a release manifest")
    digest = receipt.get("manifest_digest")
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Expected a manifest digest")
    return digest


def retire_candidates(registry, state, receipts, catalog, holds, apply):
    completed = {}
    for repo, versions in desired(state).items():
        staging = "sim-platform-build/" + repo.split("/", 1)[1]
        for source, digest in versions.values():
            if source == staging:
                completed.setdefault(staging, set()).add(digest)
    for receipt in receipts:
        repo, _, tag = receipt["local_tag"].partition(":")
        scope, _, role = repo.partition("/")
        if scope != "sim-platform-build" or "dockerfile" not in catalog.get(role, {}) or not CANDIDATE_TAG.fullmatch(tag):
            continue
        _, digest = split_ref(repo + "@" + receipt["manifest_digest"])
        actual = registry.manifest(repo, tag, missing=True)
        if actual and actual[0] != digest:
            raise ValueError(f"Staged candidate differs from its completion receipt: {repo}:{tag}")
        completed.setdefault(repo, set()).add(digest)
    for repo, digests in completed.items():
        obsolete = expired(registry, repo, {}, holds or set(), pattern=CANDIDATE_TAG, completed=digests)
        for digest, tags in obsolete.items():
            print("expire-candidate", repo + "@" + digest, ",".join(tags))
            if apply:
                if holds is None:
                    raise ValueError("Supply current consumer references before removing a private candidate")
                registry.retire(repo, digest)


def retire_legacy(registry, inventory, state, holds, apply):
    """Recheck only explicitly inventoried old workstation references as consumers retire."""
    by_repo = {}
    for ref, tags in inventory.items():
        repo, digest = split_ref(ref)
        if not repo.startswith("workstation/") or not isinstance(tags, list):
            raise ValueError(f"Invalid legacy image inventory: {ref}")
        by_repo.setdefault(repo, {})[digest] = set(tags)
    pins = set(holds or ())
    for release in state.values():
        if release:
            pins.update(split_ref(row["source"]) for row in release["images"].values())
    for repo, candidates in by_repo.items():
        protected = {digest for name, digest in pins if name == repo}
        for tag in registry.tags(repo):
            digest = registry.manifest(repo, tag)[0]
            if tag not in candidates.get(digest, set()):
                protected.add(digest)
        for digest in tuple(protected):
            if registry.manifest(repo, digest, missing=True):
                protected.update(registry.closure(repo, digest))
        for digest in sorted(candidates.keys() - protected):
            if registry.manifest(repo, digest, missing=True):
                print("expire-legacy", repo + "@" + digest)
                if apply:
                    if holds is None:
                        raise ValueError("Supply current workload and recovery references before legacy expiry")
                    registry.retire(repo, digest)


def sync(registry, state, catalog, holds, apply, *, accepted_path=None, legacy=None, receipts=()):
    receipts = tuple(receipts)
    for receipt in receipts:
        require_manifest(receipt)
    publish_versions(registry, state, apply)
    # Persist the new slots only after the whole release can be read back. A retry resumes expiry.
    if apply and accepted_path is not None:
        write(accepted_path, state)
    retire_versions(registry, state, catalog, holds, apply)
    retire_candidates(registry, state, receipts, catalog, holds, apply)
    if legacy:
        retire_legacy(registry, legacy, state, holds, apply)


def read_holds(path):
    if path is None:
        return None
    refs = read(path)
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        raise ValueError("Expected a JSON array of exact in-use references")
    return {split_ref(ref) for ref in refs}


def site_holds(site, catalog, temporary):
    """Every publisher cleanup reads the same recovery pins plus this run's additions."""
    holds = read_holds(temporary) or set()
    if "retainedImagesFile" in site:
        path = site["retainedImagesFile"]
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError("retainedImagesFile must be an absolute path")
        holds.update(read_holds(Path(path)))
    # A hostname without a port also parses as a repository prefix, but would
    # never match the registry-relative keys used by expired() and discard.
    for repo, _ in holds:
        prefix, _, role = repo.partition("/")
        if prefix not in {NAMESPACE, NAMESPACE + "-build"} or role not in catalog or "/" in role:
            raise ValueError("Expected a registry-relative formal or candidate reference for a catalog role")
    return holds
