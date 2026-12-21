"""Assemble common inputs for held native targets from committed files and an offline catalog."""

from functools import cache
from pathlib import Path
import shutil

from . import build_capability_image as build, offline_oci, plan_image_updates as updates


SYSTEM = updates.SPECS + "maniskill/debian-bookworm-amd64.lock.json"


def committed_reader(root, revision):
    @cache
    def read(path):
        raw = updates.git(root, "cat-file", "blob", revision + ":" + path)
        if raw != (root / path).read_bytes():
            raise ValueError("Candidate inputs differ from the reviewed revision")
        return raw

    return read


def archive_bases(store, spec, receipt, limit):
    path, digest = receipt
    inputs, catalog = offline_oci.open_inputs(Path(path), digest)
    if catalog.root != store.root or type(limit) is not int or limit <= 0:
        raise ValueError("Select the same offline library and a positive per-image layer budget")
    result = {}
    for field in ("base_image", "runtime_python_image"):
        reference = spec[field]
        result[field] = offline_oci.inspect_base(store.root, reference, inputs["known_bases"][reference],
                                                 max_tar_bytes=limit)
    return result


def prepare_platform(store, read, report, commit, reserve, proposal, *, source_bytes=0):
    # Account for repeated copies of wheels across both interpreters before staging.
    groups = build.platform_groups(lambda name: read(updates.LOCKS + name), "native")
    required = sum(pkg["size"] for pkg in build.system_requirements(read(SYSTEM)))
    required += sum(store.blob(store.wheels[n]).stat().st_size for n in report["present"].values())
    required += source_bytes
    for lines in groups.values():
        for _, hashes, candidates in build.wheel_matches(lines, store.wheels, "3.10"):
            required += sum(store.blob(store.wheels[n]).stat().st_size for n in candidates if store.wheels[n] in hashes)
    if min(reserve, source_bytes) < 0 or shutil.disk_usage(store.scratch).free < reserve + required:
        raise ValueError("Insufficient room for the reviewed native materials")
    context = store.scratch / "context"
    build.archive(build.ROOT, commit, build.COMMON, context)
    if (context / proposal).read_bytes() != read(proposal) or shutil.disk_usage(store.scratch).free < reserve + required:
        raise ValueError("Archived proposal differs or insufficient remaining space")
    platform = build.platform_wheels(context, "native", None, offline=True, store=store)
    return context, platform
