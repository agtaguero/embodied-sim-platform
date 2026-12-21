"""Count workstation build tags and unique local config IDs. No network, registry, prune or deletion."""

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess

if __package__:
    from . import offline_docker
else:
    import offline_docker


PREFIX = "sim-platform-build/"
PENDING = ".build-pending-"
ID = re.compile(r"sha256:[0-9a-f]{64}")
ROLE = re.compile("[a-z0-9][a-z0-9-]{0,62}")
TAG = re.compile(r"(build|check-[a-z0-9-]+-(?:cold|warm))-[0-9]{8}-g([0-9a-f]{12})-[0-9a-f]{12}")


def pending_receipt(path):
    """A killed builder may leave a complete-looking JSON file before its inventory readback."""
    return any(part.startswith(PENDING) for part in Path(path).absolute().parts[:-1])


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=90).splitlines()


def _chunks(values):
    ids = sorted(values)
    for i in range(0, len(ids), 64):
        yield ids[i:i + 64]


def _references():
    tags, untagged = {}, set()
    for line in docker("image", "ls", "-a", "--no-trunc", "--format", "{{json .}}"):
        row = json.loads(line)
        ident = row["ID"]
        if not ID.fullmatch(ident):
            raise ValueError("Invalid local image identity")
        if row["Tag"] == "<none>":
            untagged.add(ident)
            continue
        name = row["Repository"] + ":" + row["Tag"]
        if tags.setdefault(name, ident) != ident:
            raise ValueError("Ambiguous local image identity")
    return tags, untagged


def _containers():
    ids = set(docker("container", "ls", "-aq", "--no-trunc"))
    if not all(re.fullmatch("[0-9a-f]{64}", x) for x in ids):
        raise ValueError("Invalid container identity")
    images = []
    for chunk in _chunks(ids):
        images.extend(docker("container", "inspect", "--format", "{{.Image}}", "--", *chunk))
    if len(images) != len(ids) or any(not ID.fullmatch(x) for x in images):
        raise ValueError("Incomplete local container observation")
    return set(images)


def _inspect(ids):
    result = {}
    fmt = ('{{.Id}} {{.Size}} {{.Os}}/{{.Architecture}} {{json .Config.User}} '
           '{{if .Config.Labels}}{{json (index .Config.Labels "org.opencontainers.image.revision")}}{{else}}null{{end}}')
    for chunk in _chunks(ids):
        for line in docker("image", "inspect", "--format", fmt, "--", *chunk):
            ident, size, platform, rest = line.split(" ", 3)
            user, offset = json.JSONDecoder().raw_decode(rest)
            revision = json.loads(rest[offset:])
            if ident not in ids or ident in result or not size.isdecimal() or int(size) < 1:
                raise ValueError("Unexpected image detail")
            result[ident] = dict(size=int(size), platform=platform, user=user, revision=revision)
    if result.keys() != ids:
        raise ValueError("Incomplete local image observation")
    return result


def summarize(tags, images, containers, free, *, untagged=(), docker_device=None):
    aliases = defaultdict(list)
    for name, ident in tags.items():
        aliases[ident].append(name)
    roles, objects = {}, {}
    for ident, record in sorted(images.items()):
        names = sorted(tag for tag in aliases[ident] if tag.startswith(PREFIX))
        if not names:
            raise ValueError("Image has no project build tag")
        bound = isinstance(record["revision"], str) and re.fullmatch("[0-9a-f]{40}", record["revision"])
        valid = bool(bound and record["platform"] == "linux/amd64" and record["user"] == "1000:1000")
        for tag in names:
            role, label = tag[len(PREFIX):].split(":", 1)
            match = TAG.fullmatch(label)
            if not ROLE.fullmatch(role):
                raise ValueError("Unexpected local build repository")
            if not match or not (bound and record["revision"].startswith(match[2])):
                valid = False
            row = roles.setdefault(role, {"build": 0, "check": 0, "unknown": 0, "ids": set()})
            row["ids"].add(ident)
            kind = "unknown" if not match else ("build" if match[1] == "build" else "check")
            row[kind] += 1
        objects[ident] = dict(tags=names, size=record["size"], expected_metadata=valid,
                              revision=record["revision"] if bound else None, container=ident in containers,
                              other_aliases=len(aliases[ident]) - len(names))
    return {
        "schema": "sim-platform-local-build-inventory.v1",
        "tags": sum(len(a["tags"]) for a in objects.values()), "ids": len(objects),
        # Keep unknown IDs in the engine comparison without billing them to any project role.
        "engine_ids": sorted(set(tags.values()).union(untagged)),
        "docker_device": docker_device,
        "logical_bytes": sum(a["size"] for a in objects.values()), "docker_free_bytes": free,
        "roles": {k: {**v, "ids": len(v["ids"])} for k, v in sorted(roles.items())},
        "objects": objects, "local_references_only": True,
    }


def snapshot():
    offline_docker.require_local_engine()
    root, = docker("info", "--format", "{{.DockerRootDir}}")
    if not Path(root).is_absolute() or not Path(root).is_dir():
        raise ValueError("Cannot measure the local Docker filesystem")
    tags, untagged = _references()
    containers = _containers()
    images = _inspect({ident for name, ident in tags.items() if name.startswith(PREFIX)})
    if (tags, untagged) != _references() or containers != _containers():
        raise ValueError("Docker inventory changed during observation")
    return summarize(tags, images, containers, shutil.disk_usage(root).free,
                     untagged=untagged, docker_device=Path(root).stat().st_dev)


def capacity_shortfall(state, limits, count, peak):
    """Reserve one tag and config per new result. Do not give credit for expected layer sharing."""
    if not count:
        return {}
    gaps = {k: requested - limits[k] for k, requested in (
        ("max_ids", state["ids"] + count),
        ("max_tags", state["tags"] + count),
        ("max_logical_bytes", state["logical_bytes"] + peak),
    ) if requested > limits[k]}
    deficit = limits["reserve_bytes"] + peak - state["docker_free_bytes"]
    if deficit > 0:
        gaps["reserve_bytes"] = deficit
    return gaps


def capacity_blockers(state, limits, count, peak):
    return list(capacity_shortfall(state, limits, count, peak))


def workspace_blockers(state, limits, options, peaks, *, staging=0):
    """One temporary checkout at a time. Completed images can remain on the same disk."""
    scratch = options.scratch_directory
    if not peaks and not staging:
        return []
    checkout = max(peaks, default=0)
    free = shutil.disk_usage(scratch).free
    if state["docker_device"] == scratch.stat().st_dev:
        # Initial staging finishes before any build. During a load reserve space for both copies.
        required = max(staging, sum(peaks) + checkout)
        reserve = max(limits["reserve_bytes"], options.scratch_free_bytes)
        if min(free, state["docker_free_bytes"]) < reserve + required:
            return ["shared-reserve"]
    elif free < options.scratch_free_bytes + max(staging, checkout):
        return ["scratch-reserve"]
    return []


def validate_limits(limits, peak):
    keys = {"max_tags", "max_ids", "max_logical_bytes", "max_role_builds", "max_role_checks", "reserve_bytes"}
    if (not isinstance(limits, dict) or set(limits) != keys or type(peak) is not int or peak <= 0
            or any(type(x) is not int or x < 0 for x in limits.values())):
        raise ValueError("Specify complete nonnegative site limits and a positive build peak")


def _cache_interval(value):
    # Allow a whole unit of the displayed precision in either direction.
    match = re.fullmatch(r"\s+([0-9]{1,9})(?:\.([0-9]{1,9}))?([kKMGTPE]?)B\s*", value)
    if not match:
        raise ValueError("Unsupported Buildx disk-usage summary")
    whole, tail, suffix = match.groups("")
    scale = 10 ** len(tail)
    unit = 1000 ** (" KMGTPE".index(suffix.upper()) if suffix else 0)
    if unit == 1 and tail:
        raise ValueError("Fractional cache byte count")
    count = int(whole + tail)
    margin = int(unit > 1)
    lower = max(0, count - margin) * unit // scale
    upper = ((count + margin) * unit + scale - 1) // scale
    return lower, upper


def _cache_bytes(lines):
    # A rounded Total can have much less precision than its two components.
    # Intersect complete bounds from this one sample. Never subtract shared
    # or reclaimable layers and never infer a missing component from zero.
    sizes = {}
    for line in lines:
        name, separator, value = line.partition(":")
        if not separator or name not in {"Total", "Shared", "Private"}:
            continue
        if name in sizes:
            raise ValueError("Duplicate Buildx disk-usage summary")
        sizes[name] = _cache_interval(value)
    if "Total" not in sizes:
        raise ValueError("Missing Buildx disk-usage total")
    lower, upper = sizes["Total"]
    if "Shared" in sizes and "Private" in sizes:
        shared, private = sizes["Shared"], sizes["Private"]
        lower = max(lower, shared[0] + private[0])
        upper = min(upper, shared[1] + private[1])
        if lower > upper:
            raise ValueError("Contradictory Buildx disk-usage summary")
    return upper


def cache_snapshot(scratch):
    """Measure one Docker builder, including the engine's untagged images."""
    builder = offline_docker.current_builder()
    root, = docker("info", "--format", "{{.DockerRootDir}}")
    if not Path(root).is_absolute() or not Path(root).is_dir():
        raise ValueError("Cannot measure the Docker cache filesystem")
    images = sorted(docker("image", "ls", "-a", "--no-trunc", "--format", "{{.ID}}|{{.Repository}}|{{.Tag}}"))
    if not images or any(not re.fullmatch(r"sha256:[0-9a-f]{64}\|[^|\s]+\|[^|\s]+", row) for row in images):
        raise ValueError("Expected a local image inventory including the provisioned bases")
    total = _cache_bytes(docker("buildx", "du", "--builder", builder))
    return dict(builder=builder, cache_upper_bytes=total, image_rows=len(images),
                image_rows_sha256=sha256("".join(row + "\n" for row in images).encode()).hexdigest(),
                engine_free_bytes=shutil.disk_usage(root).free, scratch_free_bytes=shutil.disk_usage(scratch).free,
                same_filesystem=Path(root).stat().st_dev == scratch.stat().st_dev)


def role_blockers(state, role, kind, limits):
    """Check one new tag, separately from batch-wide counts and disk capacity."""
    blocked = []
    if any(not item["expected_metadata"] and any(name.startswith(PREFIX + role + ":") for name in item["tags"])
           for item in state["objects"].values()):
        blocked.append("unexpected-image-metadata")
    key = "max_role_" + kind + "s"
    if state["roles"].get(role, {}).get(kind, 0) + 1 > limits[key]:
        blocked.append(key)
    return blocked


def decide(state, tag, limits, peak):
    """Check before a single serialized build. Logical sizes never estimate recoverable bytes."""
    validate_limits(limits, peak)
    role, _, label = tag.removeprefix(PREFIX).partition(":")
    match = TAG.fullmatch(label)
    if not tag.startswith(PREFIX) or not ROLE.fullmatch(role) or not match:
        raise ValueError("Expected a single project build tag")
    for ident, item in state["objects"].items():
        if tag in item["tags"]:
            if not item["expected_metadata"]:
                return {"decision": "hold", "blockers": ["unexpected-image-metadata"]}
            return {"decision": "existing", "local_id": ident, "blockers": []}
    kind = "build" if match[1] == "build" else "check"
    blocked = role_blockers(state, role, kind, limits)
    blocked.extend(capacity_blockers(state, limits, 1, peak))
    return {"decision": "hold" if blocked else "build", "blockers": sorted(set(blocked))}


if __name__ == "__main__":
    print(json.dumps(snapshot(), sort_keys=True, indent=2))
