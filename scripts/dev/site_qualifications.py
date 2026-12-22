"""Keep the original qualification identity in private release records after candidate retirement."""

import re

if __package__:
    from . import release_inventory as inventory, release_site
    from .plan_image_release import fingerprint
else:
    import release_inventory as inventory
    import release_site
    from plan_image_release import fingerprint


KEY = "deliveryQualifications"
HASHES = {"proofSha256", "sealedSha256", "stageSha256", "commandSha256"}
GROUP = "qualificationBatchSha256"
CHECKS = "qualificationChecksSha256"
JOB = "qualificationJobSha256"


def batched(proof):
    return bool({GROUP, CHECKS, JOB}.intersection(proof))


def batch_id(request, proofs):
    """Bind all successful completions together, including their original Job and Pod identities."""
    checks = request.checks
    if (not checks or checks["plan_sha256"] != request.token or checks["revision"] != request.plan["revision"]
            or checks["roles"].keys() != request.commands.keys() or checks["jobs"].keys() != request.commands.keys()
            or proofs.keys() != request.commands.keys()):
        raise ValueError("Supply the complete pinned site qualification batch")
    seen = set()
    for role, proof in proofs.items():
        row, job = checks["roles"][role], checks["jobs"][role]
        if (proof.get(CHECKS) != request.checks_digest or proof.get(JOB) != row["job_sha256"]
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
