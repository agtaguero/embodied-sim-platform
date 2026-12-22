"""Fail closed on mixed plans and stale site readback at the candidate and promotion boundaries."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re

if __package__:
    from . import plan_image_release as release, release_chart, release_helm, release_inventory as inventory
    from . import release_site, site_build_evidence as evidence, site_delivery, site_qualifications, site_release_plan as plans
else:
    import plan_image_release as release
    import release_chart
    import release_helm
    import release_inventory as inventory
    import release_site
    import site_build_evidence as evidence
    import site_delivery
    import site_qualifications
    import site_release_plan as plans


JOURNAL = ("deliveryPlanSha256", "deliveryValuesSha256", "deliverySiteSha256")


PREPARED = "prepared-site-journal.json"
MODEL_RECEIPTS = "deliveryModelReceiptsSha256"
BASELINE = "deliveryBaselineValuesSha256"
DELIVERY_FIELDS = {*JOURNAL, MODEL_RECEIPTS, BASELINE}


def _digest(path):
    return sha256(evidence.single._read(path)).hexdigest()


def _completion(directory, state, receipt):
    # The old ledger is no longer available after commit. Bind the original
    # receipt and remaining overlay to the exact ledger that retired them.
    raw = evidence.single._read(directory / "releases.json")
    if not state or json.loads(raw, object_pairs_hook=site_delivery.unique) != state:
        raise ValueError("The site ledger changed during journal cleanup")
    observed = directory / ("observed-" + state["current"]["revision"] + ".json")
    return release.fingerprint({"receipt": receipt, "ledger": sha256(raw).hexdigest(),
                                "readback": _digest(observed) if os.path.lexists(observed) else None})


def _receipt(directory, state):
    raw = evidence.single._read(directory / PREPARED)
    receipt = json.loads(raw, object_pairs_hook=site_delivery.unique)
    if (not isinstance(receipt, dict)
            or not all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in receipt.values())):
        raise ValueError("Invalid prepared site journal receipt")
    completed = receipt.pop("completed", None)
    if completed:
        if completed != _completion(directory, state, receipt):
            raise ValueError("The completed site journal receipt or ledger changed")
        overlay = directory / "prepared-image-values.json"
        saved = receipt.pop("overlay", None)
        if not saved or os.path.lexists(overlay) and _digest(overlay) != saved:
            raise ValueError("The completed site journal overlay changed")
    if receipt.keys() not in ({"pending", "before"}, {"pending", "before", "observed"}):
        raise ValueError("Invalid prepared site journal receipt")
    return raw, receipt, completed


def check_available(directory, pending, state):
    """Never overwrite an unowned receipt or upgrade before noticing a conflict."""
    if not os.path.lexists(directory / PREPARED):
        return
    if not pending or pending.get("qualificationOnly") or pending.get("rollbackTarget"):
        raise ValueError("Reconcile the previous site journal receipt before preparing another release")
    confirmation_guard(directory, pending, state)


def finish_journal(directory, state, *, command=None):
    """Seal cleanup before removing pending. A retry without a pending command only verifies and finishes it."""
    seal = directory / PREPARED
    if not os.path.lexists(seal):
        if command == "confirm":
            raise ValueError("Missing prepared site journal receipt at commit")
        return False
    journal = directory / "pending.json"
    overlay = directory / "prepared-image-values.json"
    _, receipt, completed = _receipt(directory, state)
    if command:
        original = evidence._read(journal, receipt["pending"])
        revision = original["current"]["revision"]
        if state["current"] == original["rollback"]:
            evidence._read(directory / "releases.json", receipt["before"])
        if "observed" in receipt:
            evidence._read(directory / ("observed-" + revision + ".json"), receipt["observed"])
        if not completed:
            raw = evidence.single._read(overlay)
            values = json.loads(raw, object_pairs_hook=site_delivery.unique)
            if release_site.bindings_digest(revision, values) != original.get("preparedBindingsDigest"):
                raise ValueError("The prepared site journal overlay changed before cleanup")
            receipt["overlay"] = sha256(raw).hexdigest()
            receipt["completed"] = _completion(directory, state, receipt)
            inventory.write(seal, receipt)
        journal.unlink()
    elif not completed or os.path.lexists(journal):
        raise ValueError("Unrecognized site journal receipt after confirmation")
    overlay.unlink(missing_ok=True)
    seal.unlink()
    return True


def confirmation_guard(directory, pending, state):
    """Reopen a prepared delivery without relying on the promoting process or today's main."""
    seal = directory / PREPARED
    if not pending or pending.get("qualificationOnly") or pending.get("rollbackTarget"):
        return None
    if not DELIVERY_FIELDS.intersection(pending) and not os.path.lexists(seal):
        return None  # Manual and initial CPU releases use their own checks.
    if not set(JOURNAL) <= pending.keys() or not seal.is_file():
        raise ValueError("Missing prepared site journal receipt")
    raw, receipt, _ = _receipt(directory, state)
    selected = {key: pending[key] for key in ("current", "rollback")}
    # Confirmation can have committed the new ledger and then lost its response.
    if state != selected and (not state or state["current"] != selected["rollback"]):
        raise ValueError("The prepared rollback is not the accepted release")

    original = release.fingerprint(pending)

    observed = directory / ("observed-" + selected["current"]["revision"] + ".json")

    def recheck(*, record=None):
        """Return whether a prior confirmation already sealed its readback."""
        checked = evidence._read(directory / "pending.json", receipt["pending"])
        if evidence.single._read(seal) != raw or release.fingerprint(checked) != original:
            raise ValueError("The prepared site journal changed before confirmation")
        ledger = directory / "releases.json"
        if state == selected:
            if inventory.read(ledger) != selected:
                raise ValueError("The committed site release changed during confirmation")
        elif evidence._read(ledger, receipt["before"]) != state:
            raise ValueError("The accepted site release changed before confirmation")
        if "observed" in receipt:
            try:
                evidence._read(observed, receipt["observed"])
            except (OSError, ValueError) as exc:
                raise ValueError("Sealed site readback missing or changed") from exc
            return True
        if record is not None:
            # Before committing the ledger, pin the whole readback, including
            # whether an applied chart was recorded in this process.
            content = evidence.single._read(observed)
            if release.fingerprint(json.loads(content, object_pairs_hook=site_delivery.unique)) != release.fingerprint(record):
                raise ValueError("The site readback changed before commit")
            inventory.write(seal, dict(receipt, observed=sha256(content).hexdigest()))
        return False

    recheck()
    return recheck


def journal(pending, site_file):
    """Pop only our journal keys. The public current/rollback ledger retains its original format."""
    if not pending or not DELIVERY_FIELDS.intersection(pending):
        return {}
    fields = {k: pending.pop(k, None) for k in JOURNAL}
    for key in (MODEL_RECEIPTS, BASELINE):
        if key in pending:
            fields[key] = pending.pop(key)
    if any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v) for v in fields.values()):
        raise ValueError("Incomplete pending site delivery")
    evidence._read(site_file, fields["deliverySiteSha256"])
    return fields


def select(args):
    if not getattr(args, "plan_sha256", None):
        if (getattr(args, "accepted_values", None) or getattr(args, "model_receipts", None) or getattr(args, "checks", None)
                or args.command == "qualify" and getattr(args, "for_plan", None)):
            raise ValueError("Pin the site plan before deriving accepted values")
        return None
    return Request(args)


class Request:
    """One immutable selection. No Helm secrets, file paths or command arguments go into the journal."""

    def __init__(self, args):
        intake = args.command in {"stage", "qualify"}
        self.path = getattr(args, "for_plan", None) if intake else args.plan
        self.token = args.plan_sha256
        if not self.path or not intake and (not args.accepted_values or args.values):
            raise ValueError("Supply a pinned site plan and use only --accepted-values for promotion")
        self.plan = evidence._read(self.path, self.token)
        lock = self.plan.get("rebuild", {})
        if not isinstance(lock.get("delivery"), dict):
            raise ValueError("The selected plan is not a site delivery")
        self.binding = lock["delivery"]
        self.build = self.binding["evidence"]
        self.commit = self.build["source_commit"]
        if not re.fullmatch(r"[0-9a-f]{40}", self.commit):
            raise ValueError("Expected the pinned site commit")
        self.revision = self.build["release_revision"]
        if not inventory.REVISION.fullmatch(self.revision) or not intake and args.expected != self.revision:
            raise ValueError("Unexpected starting Helm revision")
        self.site_file = args.site
        self.site = evidence._read(self.site_file, self.binding["site_file_sha256"])
        self.ledger = Path(self.site["stateDirectory"]) / "releases.json"
        self.commands = plans.check_site(self.site, self.ledger, self.build["receipts"])
        if (self.ledger != self.ledger.resolve() or not self.ledger.is_file()
                or site_delivery.site_key(self.ledger.parent) != self.build["site_sha256"]):
            raise ValueError("Expected an existing pinned site")
        self.values_file = None if intake else args.accepted_values
        self.fields = dict(deliveryPlanSha256=self.token, deliverySiteSha256=self.binding["site_file_sha256"],
                           deliveryValuesSha256=self.binding["next_values_fingerprint"],
                           deliveryBaselineValuesSha256=self.binding["accepted_values_fingerprint"])
        self.catalog = plans.catalog_at(inventory.ROOT, self.commit)
        self.journal_hash = None
        self.checks_pin = getattr(args, "checks", None)
        self.checks = evidence._read(*self.checks_pin) if self.checks_pin else None
        self.checks_digest = self.checks_pin[1] if self.checks_pin else None
        self.qualification_files = {}
        self.model_pin = None
        if getattr(args, "model_receipts", None):
            if args.command not in {"prepare", "promote"} or self.site.get("releaseHelm"):
                raise ValueError("Model receipts require a single primary release after reservation")
            path, digest = args.model_receipts
            self.model_pin = (Path(path), digest)
            self.renewal = evidence._read(*self.model_pin)
            if (set(self.renewal) != {"schema", "plan_sha256", "reservation_sha256", "models"}
                    or self.renewal["schema"] != "sim-platform-site-model-receipts.v1"
                    or self.renewal["plan_sha256"] != self.token
                    or not isinstance(self.renewal["reservation_sha256"], str)
                    or not re.fullmatch("[0-9a-f]{64}", self.renewal["reservation_sha256"])):
                raise ValueError("Model receipts must name the pinned plan and its original reservation")
            self.reserved = self.fields.copy()
            source = inventory.read(self.ledger)
            if source["current"]["revision"] == self.plan["revision"]:
                # A post-commit retry must reproduce the exact same settings from the earlier revision.
                source = dict(current=source["rollback"], rollback=None)
            if not source["current"] or source["current"]["revision"] != self.revision:
                raise ValueError("The model receipts have a different release baseline")
            observed = plans.observation(source, self.ledger.parent, self.binding["observed_sha256"])
            self.fields[MODEL_RECEIPTS] = digest
            self.fields["deliveryValuesSha256"] = release.fingerprint(self._render(source, observed))

    def expected_fields(self, state, pending):
        """Only the first prepare can replace the reserved model selections."""
        if not pending:
            return self.fields
        self._pin_journal(pending)
        if not self.model_pin:
            return self.fields
        if site_qualifications.KEY not in pending:
            raise ValueError("Model receipts require the original site qualification")
        if pending.get("qualificationOnly") is True:
            if self.journal_hash != self.renewal["reservation_sha256"]:
                raise ValueError("The model reservation changed")
            return self.reserved
        if "preparedBindingsDigest" not in pending or not confirmation_guard(self.ledger.parent, pending, state):
            raise ValueError("Expected the prepared release for these model receipts")
        return self.fields

    def check_journal(self):
        if self.checks_pin and sha256(evidence.single._read(self.checks_pin[0])).hexdigest() != self.checks_digest:
            raise ValueError("The pinned qualification batch changed")
        if self.model_pin:
            evidence._read(*self.model_pin)
        if self.journal_hash:
            evidence._read(self.ledger.with_name("pending.json"), self.journal_hash)

    def _pin_journal(self, record):
        """Do not replace a concurrent edit after a slow registration check or image copy."""
        raw = evidence.single._read(self.ledger.with_name("pending.json"))
        if release.fingerprint(json.loads(raw, object_pairs_hook=site_delivery.unique)) != release.fingerprint(record):
            raise ValueError("Site journal changed before publication")
        self.journal_hash = sha256(raw).hexdigest()

    def remember(self, record):
        """Pin the current command and retain a separate receipt for standalone confirmation."""
        self._pin_journal(record)
        if "preparedBindingsDigest" in record:
            seal = self.ledger.with_name(PREPARED)
            expected = {"pending": self.journal_hash, "before": self.build["state_sha256"]}
            if os.path.lexists(seal):
                if json.loads(evidence.single._read(seal), object_pairs_hook=site_delivery.unique) != expected:
                    raise ValueError("The prepared site journal receipt changed before publication")
            else:
                inventory.write(seal, expected)

    def _observed(self, state):
        observed = plans.observation(state, self.ledger.parent, self.binding["observed_sha256"])
        legacy = self.ledger.with_name("legacy-bindings.json")
        if (not legacy.is_file() or legacy != legacy.resolve()
                or json.loads(legacy.read_bytes(), object_pairs_hook=site_delivery.unique) != observed["legacyBindings"]):
            raise ValueError("Legacy consumers changed since the site observation")
        return observed

    def guard(self, *, pending=False):
        """Recheck mutable inputs after slow checks, while holding the site writer lock."""
        evidence._read(self.path, self.token)
        evidence._read(self.site_file, self.binding["site_file_sha256"])
        if self.values_file:
            evidence._read(self.values_file, self.binding["accepted_values_sha256"])
        state = plans.check_source(inventory.ROOT, self.ledger, self.plan, pending=self.token if pending else None)
        self.check_journal()
        return state, self._observed(state)

    def _verify(self, pending):
        state, observed = self.guard(pending=pending)
        inventory.validate(state, self.catalog)
        changes = release.verify_plan(inventory.ROOT, state, self.plan)
        return state, observed, changes

    def sealed(self, path):
        return self.sealed_batch([path])[0]

    def sealed_batch(self, paths, *, check_values=False):
        """Verify the same ledger, source and chart once for the entire batch."""
        state, observed, changes = self._verify(False)
        if check_values:
            self._render(state, observed)
        elif release_chart.identity(inventory.ROOT, self.commit, self.site) != self.binding["chart_sha256"]:
            raise ValueError("Wrong committed chart at candidate intake")
        receipts = [self._sealed_receipt(path, changes) for path in paths]
        self.guard()
        return receipts

    def _sealed_receipt(self, path, changes):
        raw = evidence.single._read(path)
        receipt = json.loads(raw, object_pairs_hook=site_delivery.unique)
        role = receipt["role"]
        if (role not in changes or evidence.single.inventory.pending_receipt(path)
                or sha256(raw).hexdigest() != self.build["receipts"][role]["sealed_sha256"]):
            raise ValueError("Expected the original sealed receipt from the named build")
        release.verify_receipt(inventory.ROOT, self.plan, receipt, changes)
        return receipt

    def _check_roles(self, summary):
        if summary["roles"].keys() != self.commands.keys() or any(
                row["sealedSha256"] != self.build["receipts"][role]["sealed_sha256"]
                or row["commandSha256"] != self.commands[role] for role, row in summary["roles"].items()):
            raise ValueError("Confirmed site qualification differs from the selected plan")

    def reservation(self, digest):
        """Recover the unchanged proposed settings while the reserved images await qualification."""
        self.journal_hash = digest
        pending = evidence._read(self.ledger.with_name("pending.json"), digest)
        state, _ = self.guard(pending=True)
        current = pending["current"]
        summary = site_qualifications.check(pending, current)
        if (not summary or summary["revision"] != current["revision"] or current["revision"] != self.plan["revision"]
                or pending.pop("qualificationOnly", None) is not True or journal(pending, self.site_file) != self.fields
                or pending["rollback"] != state["current"] or release_site.records(pending) != self.plan["images"]):
            raise ValueError("Expected the original fully qualified image reservation for this plan")
        self._check_roles(summary)
        pending.pop(site_qualifications.KEY)
        inventory.validate(pending, self.catalog)
        return self.derived()

    def derived(self):
        pending = os.path.lexists(self.ledger.with_name("pending.json"))
        if self.model_pin and not pending:
            raise ValueError("Reserve this site update before supplying model receipts")
        state, observed, _ = self._verify(pending)
        updated = self._render(state, observed)
        if self.model_pin and release.fingerprint(updated) != self.fields["deliveryValuesSha256"]:
            raise ValueError("Renewed model settings changed")
        return updated

    def _render(self, state, observed):
        values = evidence._read(self.values_file, self.binding["accepted_values_sha256"])
        updated, match = plans.derive(inventory.ROOT, self.ledger, state, self.site, values, observed, self.plan)
        if any(self.binding[k] != v for k, v in match.items()):
            raise ValueError("The site update no longer matches the original plan")
        if self.model_pin:
            plans.site_image_values.renew_models(values, updated, self.renewal["models"])
        return updated

    def live(self, *, pending):
        """Match all effective settings and the original ConfigMap instance before modifying live bindings."""
        version, values = release_helm.read(self.site)
        if ("r" + str(version) != self.revision
                or release.fingerprint(values) != self.binding["accepted_values_fingerprint"]):
            raise ValueError("Live Helm revision or settings changed. Reconcile pending work before retrying")
        cm = release_site.command_json([*self.site["kubectl"], "-n", self.site["namespace"], "get", "configmap",
                                        values["clusterConfigMap"], "-o", "json"])
        _, observed = self.guard(pending=pending)
        if (cm["metadata"]["uid"] != observed["configMapUID"]
                or release.fingerprint(json.loads(cm["data"]["cluster.json"], object_pairs_hook=site_delivery.unique))
                != release.fingerprint(values["clusterConfiguration"])):
            raise ValueError("Live ConfigMap identity or configuration changed")
        # A slow model or registry check must not admit a replaced proof or a retired stage.
        for path, digest in self.qualification_files.items():
            if release.fingerprint(inventory.read(path)) != digest:
                raise ValueError("Site qualification changed before publication")

    def confirmed(self, state):
        """An interrupted post-commit retry must identify the same plan, even for identical image sets."""
        site_delivery.current_main(inventory.ROOT, self.commit)
        if site_delivery.epoch(self.ledger.parent) != self.build["delivery_epoch"]:
            raise ValueError("The confirmed plan belongs to a different delivery epoch")
        path = self.ledger.with_name("observed-" + self.plan["revision"] + ".json")
        observed = json.loads(evidence.single._read(path), object_pairs_hook=site_delivery.unique)
        inventory.validate(state, self.catalog)
        if (self.plan["revision"] != observed["revision"] or release_site.records(state) != self.plan["images"]
                or observed.get("imageBindingsDigest") != self.binding["bindings_digest"]
                or observed.get(MODEL_RECEIPTS) != self.fields.get(MODEL_RECEIPTS)
                or any(observed.get(k) != v for k, v in self.fields.items())):
            raise ValueError("A different site plan owns this confirmed revision")
        summary = site_qualifications.check(observed, state["current"])
        if (summary or {}).get("checksSha256") != self.checks_digest:
            raise ValueError("Supply the original approved qualification batch for this release")
        if summary:
            self._check_roles(summary)
        if os.path.lexists(self.ledger.with_name("pending.json")):
            raise ValueError("Complete the interrupted site confirmation before retrying")
        return self.binding["bindings_digest"]
