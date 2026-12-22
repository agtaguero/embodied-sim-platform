"""Live first-site CPU checks. Only the publisher invokes these functions under its site lock."""

from hashlib import sha256
import json
from pathlib import Path

if __package__:
    from . import image_promotion as flow, plan_cpu_checks as checks, review_cpu_pilot as pilot
    from . import plan_image_release as release, release_inventory as inventory, release_site, site_build_evidence as evidence
else:
    import image_promotion as flow
    import plan_cpu_checks as checks
    import review_cpu_pilot as pilot
    import plan_image_release as release
    import release_inventory as inventory
    import release_site
    import site_build_evidence as evidence


GROUP = "cpuPilotQualificationSha256"
SITE = "cpuPilotSiteSha256"
INPUTS = "cpuPilotInputsSha256"
VALUES = "cpuPilotValuesSha256"
CONFIG = "cpuPilotConfigurationSha256"
SEED = "cpuPilotSeedSha256"
RECOVERY = "cpuPilotRecoverySha256"
ARCHIVE = "cpu-pilot-failed-r2.json"
STAGE = "cpuPilotStage"


def _raw_digest(path, value):
    if evidence.single.inventory.pending_receipt(path):
        raise ValueError("Unpublished build output cannot serve as CPU qualification evidence")
    raw = evidence.single._read(path)
    evidence._same(json.loads(raw, object_pairs_hook=evidence.single._unique), value, "pilot file")
    return sha256(raw).hexdigest()


def stage_binding(site, plan_path, plan, receipt_path, receipt):
    """The role record owns the exact sealed and r1 file bytes, not just the parsed objects."""
    if (plan["revision"] == "r1" and "rebuild" in plan and sorted(plan["images"]) == list(pilot.ROLES)
            and "local_oci" in receipt):
        return dict(site=release.fingerprint(site), plan=_raw_digest(plan_path, plan),
                    sealed=_raw_digest(receipt_path, receipt))
    return None


def marked(site, receipt):
    if receipt.get("role") not in pilot.ROLES or "candidateDirectory" not in site:
        return False
    path = flow._candidate_path(site, receipt)
    return path.exists() and STAGE in inventory.read(path)


def settings(site, plan, values):
    config = values["clusterConfiguration"]
    worker = checks.pilot_worker(config)
    expected = release_site.pin(site["formal"]["pull"], "worker-data", plan["images"]["worker-data"])
    if worker.image != expected:
        raise ValueError("The CPU pilot worker must use the reviewed worker-data image")
    return {VALUES: release.fingerprint(values), CONFIG: release.fingerprint(config)}


def snapshot(site, version):
    command = [*site["helm"], "-n", site["namespace"], "get", "values", site["release"], "--revision", str(version)]
    supplied = flow.command_json([*command, "-o", "json"])
    effective = flow.command_json([*command, "--all", "-o", "json"])
    manifest = flow.release_helm.recovery_inputs(site, version, effective)["manifest"]
    return supplied, effective, manifest


def checked_seed(site, plan, status, values):
    """Compare the formal values to the same effective seed snapshot that we pin."""
    if __package__:
        from . import seed_recovery
    else:
        import seed_recovery

    previous = snapshot(site, status["version"])
    binding = seed_recovery.seed_fingerprint(site, plan, status, *previous)
    claim = seed_recovery.seed_claim(site, *previous[1:])
    release_site.check_controller_claim(claim, values)
    # A superseded revision is still readable by number. Check the head after all three reads.
    current = flow.command_json([*site["helm"], "-n", site["namespace"], "status", site["release"], "-o", "json"])
    flow._check_seed(site, plan["revision"], current)
    return binding, claim


def confirmation_settings(site, revision, fields, verified_seed):
    """A standalone confirm must reopen the pinned predecessor, not today's Helm head."""
    if SEED not in fields:
        raise ValueError("Missing original CPU seed fingerprint")
    if verified_seed is None:
        if __package__:
            from . import seed_recovery
        else:
            import seed_recovery

        version = flow.revision_number(revision) - 1
        if version < 1:
            raise ValueError("Missing CPU seed revision")
        previous = snapshot(site, version)
        if seed_recovery._seed_digest(site, version, *previous) != fields[SEED]:
            raise ValueError("The CPU seed differs from the prepared release")
        claim = seed_recovery.seed_claim(site, *previous[1:])
    elif verified_seed[0] != fields[SEED]:
        raise ValueError("The CPU seed differs from the prepared release")
    else:
        claim = verified_seed[1]
    return fields[VALUES], fields[CONFIG], claim


def journal(site, pending, *, accepted=False):
    """Keep the live site and accepted input identity across an interrupted first upgrade."""
    keys = (GROUP, SITE, INPUTS, VALUES, CONFIG)
    if pending and RECOVERY in pending:
        keys += (SEED, RECOVERY)
    elif pending and SEED in pending:
        keys += (SEED,)
    if not pending or not set(keys).intersection(pending):
        return {}
    # A completed historical observation may predate both pins. Never infer them for an open journal.
    if accepted and not {VALUES, CONFIG, SEED, RECOVERY}.intersection(pending):
        keys = (GROUP, SITE, INPUTS)
    fields = {key: pending.pop(key, None) for key in keys}
    if (any(not isinstance(v, str) or not checks.SHA.fullmatch(v) for v in fields.values())
            or fields[SITE] != release.fingerprint(site)):
        raise ValueError("Incomplete CPU pilot journal or a different site")
    return fields


def _inputs(args, plan):
    return release.fingerprint([args.cpu_review[1], args.cpu_plan[1], plan])


def confirmed(site, args, plan, directory, values):
    """A retry after commit may no longer have the staged receipts. Never requalify at this point."""
    evidence._read(*args.cpu_plan)
    evidence._read(*args.cpu_review)
    fields = journal(site, inventory.read(directory / ("observed-" + plan["revision"] + ".json")), accepted=True)
    if fields.get(INPUTS) != _inputs(args, plan):
        raise ValueError("A different CPU pilot owns this confirmed release")
    if VALUES in fields:
        submitted = dict(values, releaseImageBindings=release_site.image_bindings(values))
        if any(fields[k] != v for k, v in settings(site, plan, submitted).items()):
            raise ValueError("Confirmed CPU pilot settings differ from the requested release")


class Trial:
    def __init__(self, site, args, catalog):
        self.site, self.args = site, args
        self.review = evidence._read(*args.cpu_review)
        self.plan = evidence._read(*args.cpu_plan)
        self.configs, changes = checks._verify_review(inventory.ROOT, self.review, self.plan)
        pull, namespace = site["candidate"]["pull"], site["qualificationNamespace"]
        release_site.qualification_target(pull, namespace, pilot.ROLES, occupied=(site["namespace"],))
        self.files, self.common = {}, {}
        for role in pilot.ROLES:
            digest = self.plan["images"][role]
            path = flow._candidate_path(site, dict(role=role, manifest_digest=digest))
            record = inventory.read(path)
            receipt = record["receipt"]
            pins = self.review["evidence"]["receipts"][role]
            expected = dict(site=release.fingerprint(site), plan=args.cpu_plan[1], sealed=pins["sealed_sha256"])
            if (record.get(STAGE) != expected or record.get("plannedRevision") != "r1"
                    or record.get("retireLocal") or "deliveryPlanSha256" in record
                    or receipt["role"] != role or "local_oci" not in receipt
                    or receipt["local_id"] != self.configs[role]):
                raise ValueError("Stage the reviewed CPU receipt for the r1 plan at this site")
            release.verify_receipt(inventory.ROOT, self.plan, receipt, changes)
            _, _, recipe = flow.check_receipt(receipt, catalog)
            self.files[path] = _raw_digest(path, record)
            self.common[role] = dict(
                role=role, digest=digest, recipe=recipe, receipt=receipt, container=role, namespace=namespace,
                qualificationPlanSha256=args.cpu_plan[1], cpuReviewSha256=args.cpu_review[1],
                stagedRecordSha256=self.files[path], cpuReceipts=pins,
            )
        stages = {role: item["stagedRecordSha256"] for role, item in self.common.items()}
        self.jobs = checks._jobs(pull, namespace, self.plan, args.cpu_plan[1], args.cpu_review[1], stages=stages)
        for role, job in self.jobs.items():
            self.common[role].update(job=job["metadata"]["name"], cpuJobSha256=release.fingerprint(job),
                                     qualificationStageSha256=stages[role])

    def guard(self):
        evidence._same(inventory.read(self.args.site), self.site, "CPU qualification site")
        evidence._read(*self.args.cpu_review)
        evidence._read(*self.args.cpu_plan)
        for path, digest in self.files.items():
            evidence._read(path, digest)

    def remember(self, path, record):
        self.files[path] = _raw_digest(path, record)

    def verify(self, proofs):
        seen = set()
        for role in pilot.ROLES:
            result = proofs[role]
            checks._distinct(seen, result)
            pod, image = result["podUID"], result["imageID"]
            ref = self.jobs[role]["spec"]["template"]["spec"]["containers"][0]["image"]
            checks._image_id(image, ref, self.configs[role])
            evidence._same(result, dict(self.common[role], jobUID=result["jobUID"], podUID=pod, imageID=image,
                                        podImages={pod: image}), "live CPU qualification for " + role)
        self.guard()
        return release.fingerprint(proofs)


def observe(trial, registry):
    """Verify all three registry and Job identities without issuing or replacing proofs."""
    proofs = {}
    for role, expected in trial.jobs.items():
        common = trial.common[role]
        repo = "sim-platform-build/" + role
        digest, _, body = registry.manifest(repo, flow.candidate_tag(common["receipt"]))
        if (digest != common["digest"] or digest != "sha256:" + sha256(body).hexdigest()
                or registry.manifest(repo, digest)[2] != body
                or json.loads(body)["config"]["digest"] != trial.configs[role]):
            raise ValueError("The candidate registry differs from the reviewed CPU image")
        job, listing = flow.job_observations(trial.site, common["job"])
        result = checks._replay(expected, job, listing, trial.configs[role], trial.args.cpu_plan[1])
        proofs[role] = {**common, **result}
    return proofs


def qualify(site, args, catalog):
    """Print the expected Jobs or verify them with live observations. Never submit workloads."""
    trial = Trial(site, args, catalog)
    if args.print_jobs:
        trial.guard()
        print(json.dumps(checks.report(trial.jobs, args.cpu_plan[1], args.cpu_review[1]), sort_keys=True, indent=2))
        return
    proofs = observe(trial, flow.client(site["candidate"]))
    # Individual files retain the normal discard lifecycle. An interrupted write cannot
    # combine old and new observations into a valid three-role qualification.
    token = trial.verify(proofs)
    for role, proof in proofs.items():
        dest = flow.proof_path(Path(site["stateDirectory"]), role, proof["digest"])
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        inventory.write(dest, {**proof, GROUP: token})


def check_publication(site, args, catalog, state, plan, proofs):
    """A formal revision follows the seed. Only its revision may differ from the reviewed plan."""
    requested = getattr(args, "cpu_review", None) or getattr(args, "cpu_plan", None)
    local_pilot = (state is None and sorted(plan["images"]) == list(pilot.ROLES)
                   and any("local_oci" in p["receipt"] for p in proofs.values()))
    if not requested and not local_pilot and not any(
            GROUP in p or state is None and marked(site, p["receipt"]) for p in proofs.values()):
        return None
    if (state is not None or not getattr(args, "cpu_review", None) or not getattr(args, "cpu_plan", None)
            or sorted(proofs) != list(pilot.ROLES)):
        raise ValueError("Initial CPU publication requires the complete pinned pilot review and plan")
    trial = Trial(site, args, catalog)
    evidence._same(plan, dict(trial.plan, revision=plan["revision"]), "formal CPU release plan")
    token = trial.verify({role: {k: v for k, v in p.items() if k != GROUP} for role, p in proofs.items()})
    if any(proof.get(GROUP) != token for proof in proofs.values()):
        raise ValueError("Mixed or incomplete CPU pilot qualification")
    for role, proof in proofs.items():
        trial.remember(flow.proof_path(Path(site["stateDirectory"]), role, proof["digest"]), proof)
    trial.fields = {GROUP: token, SITE: release.fingerprint(site), INPUTS: _inputs(args, plan)}
    return trial
