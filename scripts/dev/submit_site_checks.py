"""Review a pinned site Job batch locally. Only --execute creates Jobs and records their original UIDs."""

import argparse
from copy import deepcopy
import json
import subprocess

if __package__:
    from . import main_release, plan_site_checks as planner, site_check_jobs, site_delivery, site_qualifications as proofs
else:
    import main_release
    import plan_site_checks as planner
    import site_check_jobs
    import site_delivery
    import site_qualifications as proofs


def submit(args):
    request = planner.site_promotion.Request(args)
    with site_delivery.writer(request.ledger.parent):
        expected, _, guard = planner.assemble(request, args.role)
        planner.evidence._same(request.checks, expected, "pinned qualification batch")
        kubectl = site_check_jobs.client(request.site)
        records = proofs.submissions(request)
        guard()
        result = dict(plan_sha256=request.token, checks_sha256=request.checks_digest, roles=sorted(request.commands),
                      submitted=False, qualified=False, deployed=False)
        if not args.execute:
            return result

        seen = set()

        def readback(role, job):
            live = kubectl("get", "job", job["metadata"]["name"])
            site_check_jobs.verify_job(job, live)
            uid = records[role]["jobUID"]
            if live["metadata"]["uid"] != uid or uid in seen:
                raise ValueError("Qualification Job identity changed")
            seen.add(uid)

        # Check the entire batch for conflicts before the first create. Never adopt a matching object.
        jobs = deepcopy(expected["jobs"])
        for role, job in jobs.items():
            job["metadata"]["annotations"][proofs.MARKER] = request.checks_digest
            if role in records:
                readback(role, job)
            elif kubectl("get", "job", job["metadata"]["name"], "--ignore-not-found", optional=True) is not None:
                raise ValueError("Cannot adopt an existing qualification Job")
        for role, job in jobs.items():
            if role in records:
                continue
            guard()
            # An interrupted create leaves a durable claim. GET alone cannot prove the original UID.
            path = proofs.submission_path(request.ledger.parent, job["metadata"]["name"])
            path.parent.mkdir(mode=0o700)
            main_release.build_batch_progress._sync(request.ledger.parent)
            created = kubectl("create", "-f", "-", document=job)
            site_check_jobs.verify_job(job, created)
            record = proofs.receipt(request, role, created["metadata"]["uid"])
            if record["jobUID"] in seen:
                raise ValueError("Duplicate qualification Job UID")
            main_release._install(path, record)
            records[role] = record
            readback(role, job)
        guard()
        pin = planner.release.fingerprint(records)
        proofs.verified_submission(request, pin)
        return dict(result, submitted=True, submission_sha256=pin)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.set_defaults(command="submit-site-checks")
    planner.arguments(parser)
    parser.add_argument("--checks", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--execute", action="store_true", help="Create reviewed Jobs in the pinned qualification context")
    args = parser.parse_args(argv)
    try:
        result = submit(args)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        parser.error("Check the approved batch, explicit kubectl context and private submission receipts. "
                     "Reconcile any unresolved create before starting a new batch")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
