"""Assemble private, digest-bound qualification Job drafts from a completed local staging batch."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess

if __package__:
    from . import image_promotion as images, main_release, release_site, site_delivery, site_promotion
    from . import plan_cpu_checks as checks, plan_image_release as release, site_build_evidence as evidence
else:
    import image_promotion as images
    import main_release
    import release_site
    import site_delivery
    import site_promotion
    import plan_cpu_checks as checks
    import plan_image_release as release
    import site_build_evidence as evidence


def _template(document, role, site, image, annotations):
    """Preserve the operator's Pod shape. Never silently replace stale bindings or patch an observed Job."""
    job = deepcopy(document)
    if (set(job) != {"apiVersion", "kind", "metadata", "spec"}
            or job["apiVersion"] != "batch/v1" or job["kind"] != "Job" or not release_site.LABEL.fullmatch(role)):
        raise ValueError("Expected a batch/v1 Job template for the selected role")
    meta, settings = job["metadata"], job["spec"]
    template = settings["template"]
    pod = template["spec"]
    header = template.setdefault("metadata", {})
    if (any(set(m) - {"annotations", "labels"} for m in (meta, header))
            or {"selector", "manualSelector", "managedBy"} & settings.keys()
            or settings.get("suspend") or pod.get("restartPolicy") != "Never" or pod.get("ephemeralContainers")):
        raise ValueError("Use a fresh, unbound qualification Job with restartPolicy Never")
    for block in (meta, header):
        labels = block.setdefault("labels", {})
        if (labels.get(checks.ROLE, role) != role
                or {*annotations, images.site_qualifications.MARKER} & block.get("annotations", {}).keys()):
            raise ValueError("Remove stale bindings from the qualification Job")
        labels[checks.ROLE] = role
    name = meta["annotations"][checks.CONTAINER]
    containers = pod["containers"]
    targets = [row for row in containers if row["name"] == name]
    peers = [*containers, *pod.get("initContainers", [])]
    if (len(targets) != 1 or len({row["name"] for row in peers}) != len(peers)
            or any(not release_site.LABEL.fullmatch(row["name"]) for row in peers)):
        raise ValueError("Name a unique regular container in each qualification Job")
    target = targets[0]
    if {"command", "args", "image"} & target.keys():
        raise ValueError("Leave the target's image and command to the frozen site plan")
    for peer in peers:
        if peer is not target and not re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", peer["image"]):
            raise ValueError("Pin all auxiliary and init container images by digest")
    target.update(image=image, **site["qualificationCommands"][role])
    header.setdefault("annotations", {}).update(annotations)
    meta["namespace"] = site["qualificationNamespace"]
    meta["name"] = f"check-{role[:39].rstrip('-')}-{release.fingerprint(job)[:16]}"
    return job


def _inputs(request, receipt):
    role, digest, _ = images.check_receipt(receipt, request.catalog)
    stage = images._staging_digest(request.site, receipt, request)
    image = request.site["candidate"]["pull"] + "/sim-platform-build/" + role + "@" + digest
    return image, {images.QUALIFICATION_PLAN: request.token, images.QUALIFICATION_STAGE: stage}


def assemble(request, inputs):
    """Reconstruct the same complete draft for preview and live qualification under the site lock."""
    rows = {role: (Path(receipt), Path(template), token) for role, receipt, template, token in inputs}
    if len(rows) != len(inputs) or not rows or rows.keys() != request.commands.keys():
        raise ValueError("Supply each rebuilt role exactly once")
    jobs, summary = {}, {}
    receipts = request.sealed_batch([rows[role][0] for role in sorted(rows)], check_values=True)
    for role, receipt in zip(sorted(rows), receipts, strict=True):
        if receipt["role"] != role:
            raise ValueError("Sealed receipt belongs to another role")
        document = evidence._read(*rows[role][1:])
        image, annotations = _inputs(request, receipt)
        job = jobs[role] = _template(document, role, request.site, image, annotations)
        summary[role] = dict(job=job["metadata"]["name"], job_sha256=release.fingerprint(job),
                             template_sha256=rows[role][2], command_sha256=request.commands[role],
                             stage_sha256=annotations[images.QUALIFICATION_STAGE])
    result = dict(schema="sim-platform-site-checks.v1", plan_sha256=request.token, roles=summary, jobs=jobs,
                  revision=request.plan["revision"], qualified=False, submitted=False, deployed=False)

    def guard():
        for receipt in receipts:
            role = receipt["role"]
            evidence._read(rows[role][0], request.build["receipts"][role]["sealed_sha256"])
            evidence._read(*rows[role][1:])
            if images._staging_digest(request.site, receipt, request) != summary[role]["stage_sha256"]:
                raise ValueError("Staging record changed during qualification")
        request.guard()

    return result, receipts, guard


def draft(args):
    request = site_promotion.Request(args)
    directory = main_release.store.directory(args.output.parent)
    if (directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077
            or directory.is_relative_to(request.ledger.parent)):
        raise ValueError("Choose a private output directory outside the site state")
    with site_delivery.writer(request.ledger.parent):
        result, _, guard = assemble(request, args.role)
        guard()
        checksum = main_release._install(args.output, result)
    del result["jobs"]
    return dict(result, output_sha256=checksum)


def arguments(parser):
    parser.set_defaults(values=None)
    parser.add_argument("--site", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--accepted-values", required=True, type=Path)
    parser.add_argument("--from", dest="expected", required=True)
    parser.add_argument("--role", action="append", nargs=4, required=True,
                        metavar=("ROLE", "SEALED_RECEIPT", "TEMPLATE", "TEMPLATE_SHA256"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(command="draft-checks")
    arguments(parser)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = draft(args)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        parser.error("Check the pinned site, completed batch, unbound Job templates and private output")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
