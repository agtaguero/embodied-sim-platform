"""Keep the original qualification identity in private release records after candidate retirement."""

import json
import os
import re

if __package__:
    from . import release_inventory as inventory, release_site, site_build_evidence as evidence
    from .plan_image_release import fingerprint
else:
    import release_inventory as inventory
    import release_site
    import site_build_evidence as evidence
    from plan_image_release import fingerprint


KEY = "deliveryQualifications"
HASHES = {"proofSha256", "sealedSha256", "stageSha256", "commandSha256"}
GROUP = "qualificationBatchSha256"
CHECKS = "qualificationChecksSha256"
JOB = "qualificationJobSha256"
SUBMISSION = "qualificationSubmissionSha256"
MARKER = "sim-platform.io/qualification-submission-sha256"


def submission_path(directory, job):
    if not release_site.LABEL.fullmatch(job):
        raise ValueError("Invalid submitted Job name")
    return directory / ("submitted-" + job) / "receipt.json"


def claimed(directory, job):
    return bool(release_site.LABEL.fullmatch(job) and os.path.lexists(submission_path(directory, job).parent))


def receipt(request, role, uid):
    if not _uid(uid):
        raise ValueError("Expected a qualification Job UID")
    return dict(schema="sim-platform-site-check-submission.v1", role=role, jobUID=uid,
                plan_sha256=request.token, checks_sha256=request.checks_digest,
                job_sha256=request.checks["roles"][role]["job_sha256"])


def submissions(request):
    """An empty claim directory means the first create may have succeeded without returning its UID."""
    found = {}
    for role, row in request.checks["roles"].items():
        path = submission_path(request.ledger.parent, row["job"])
        if not os.path.lexists(path.parent):
            continue
        try:
            for item in (path.parent, path):
                stat = item.lstat()
                if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                    raise ValueError
            record = json.loads(evidence.single._read(path), object_pairs_hook=evidence.single._unique)
            evidence._same(record, receipt(request, role, record["jobUID"]), "site submission receipt")
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise ValueError("Missing or invalid private Job submission receipt") from None
        found[role] = record
        request.qualification_files[path] = fingerprint(record)
    return found


def verified_submission(request, pin):
    found = submissions(request)
    if found or pin is not None:
        if found.keys() != request.commands.keys() or fingerprint(found) != pin:
            raise ValueError("Supply the original complete site submission receipt digest")
    return found


def batched(proof):
    return bool({GROUP, CHECKS, JOB, SUBMISSION}.intersection(proof))


def batch_id(request, proofs):
    """Bind all successful completions together, including their original Job and Pod identities."""
    checks = request.checks
    if (not checks or checks["plan_sha256"] != request.token or checks["revision"] != request.plan["revision"]
            or checks["roles"].keys() != request.commands.keys() or checks["jobs"].keys() != request.commands.keys()
            or proofs.keys() != request.commands.keys()):
        raise ValueError("Supply the complete pinned site qualification batch")
    seen = set()
    pin = next(iter(proofs.values())).get(SUBMISSION)
    submitted = verified_submission(request, pin)
    for role, proof in proofs.items():
        row, job = checks["roles"][role], checks["jobs"][role]
        if (proof.get(SUBMISSION) != pin or submitted and proof["jobUID"] != submitted[role]["jobUID"]
                or proof.get(CHECKS) != request.checks_digest or proof.get(JOB) != row["job_sha256"]
                or fingerprint(job) != row["job_sha256"] or proof["job"] != row["job"]
                or proof["job"] != job["metadata"]["name"] or proof["namespace"] != request.site["qualificationNamespace"]
                or proof["stagedRecordSha256"] != row["stage_sha256"] or request.commands[role] != row["command_sha256"]):
            raise ValueError("Site qualification proof differs from the reviewed Job")
        for uid in (proof["jobUID"], *proof["podImages"]):
            if not _uid(uid) or uid in seen:
                raise ValueError("Expected distinct Job and Pod identities across the qualification batch")
            seen.add(uid)
    return fingerprint({role: {k: v for k, v in proof.items() if k != GROUP} for role, proof in proofs.items()})


def capture(request, proofs):
    receipts = request.build["receipts"]
    if proofs.keys() != receipts.keys():
        raise ValueError("Expected one Job proof per rebuilt role")
    roles = {}
    for role, proof in proofs.items():
        # Keep only digests of the command, the complete proof and the runtime image references.
        roles[role] = dict(
            manifest=proof["digest"], jobUID=proof["jobUID"],
            pods={uid: release_site.observed_digest({"imageID": value}) for uid, value in proof["podImages"].items()},
            proofSha256=fingerprint(proof), sealedSha256=receipts[role]["sealed_sha256"],
            commandSha256=request.commands[role], stageSha256=proof["stagedRecordSha256"])
    summary = dict(revision=request.plan["revision"], planSha256=request.token, roles=roles)
    if request.checks_pin or any(batched(proof) for proof in proofs.values()):
        token = batch_id(request, proofs)
        if any(proof.get(GROUP) != token for proof in proofs.values()):
            raise ValueError("Mixed or incomplete site qualification batch")
        summary["checksSha256"] = request.checks_digest
    return summary


def _uid(value):
    return isinstance(value, str) and re.fullmatch("[A-Za-z0-9._:-]{1,253}", value)


def _hash(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def check(record, current):
    """Preserve older releases without evidence. Never infer a new qualification during rollback."""
    if KEY not in record:
        return None
    value = record[KEY]
    fields = {"revision", "planSha256", "roles"}
    if (not isinstance(value, dict) or value.keys() not in (fields, fields | {"checksSha256"})
            or "checksSha256" in value and not _hash(value["checksSha256"])):
        raise ValueError("Malformed site qualification summary")
    source, roles = value["revision"], value["roles"]
    if (not isinstance(source, str) or not inventory.REVISION.fullmatch(source)
            or int(source[1:]) > int(current["revision"][1:]) or not _hash(value["planSha256"])
            or not isinstance(roles, dict) or not roles):
        raise ValueError("Invalid site qualification identity")
    if source == current["revision"] or "deliveryPlanSha256" in record:
        if source != current["revision"] or record.get("deliveryPlanSha256") != value["planSha256"]:
            raise ValueError("Site qualification belongs to a different delivery plan")
    images = release_site.records({"current": current})
    for role, row in roles.items():
        if (role not in images or not isinstance(row, dict) or row.keys() != HASHES | {"jobUID", "pods", "manifest"}
                or row["manifest"] != images[role] or not _uid(row["jobUID"])
                or not all(_hash(row[key]) for key in HASHES) or not isinstance(row["pods"], dict) or not row["pods"]
                or any(not _uid(uid) or not isinstance(image, str) or not re.fullmatch("sha256:[a-f0-9]{64}", image)
                       for uid, image in row["pods"].items())):
            raise ValueError("Invalid site qualification for the accepted image")
    return value
