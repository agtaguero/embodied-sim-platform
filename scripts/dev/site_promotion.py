"""Fail closed on mixed plans and stale site readback at the candidate and promotion boundaries."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re

if __package__:
    from . import plan_image_release as release, release_chart, release_helm, release_inventory as inventory
    from . import release_site, site_build_evidence as evidence, site_delivery, site_release_plan as plans
else:
    import plan_image_release as release
    import release_chart
    import release_helm
    import release_inventory as inventory
    import release_site
    import site_build_evidence as evidence
    import site_delivery
    import site_release_plan as plans


JOURNAL = ("deliveryPlanSha256", "deliveryValuesSha256", "deliverySiteSha256")


def journal(pending, site_file):
    """Pop only our journal keys. The public current/rollback ledger retains its original format."""
    if not pending or not set(JOURNAL).intersection(pending):
        return {}
    fields = {k: pending.pop(k, None) for k in JOURNAL}
    if any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v) for v in fields.values()):
        raise ValueError("Incomplete pending site delivery")
    evidence._read(site_file, fields["deliverySiteSha256"])
    return fields


def select(args):
    if not getattr(args, "plan_sha256", None):
        if getattr(args, "accepted_values", None) or args.command == "qualify" and getattr(args, "for_plan", None):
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
        plans.check_site(self.site, self.ledger)
        if (self.ledger != self.ledger.resolve() or not self.ledger.is_file()
                or site_delivery.site_key(self.ledger.parent) != self.build["site_sha256"]):
            raise ValueError("Expected an existing pinned site")
        self.values_file = None if intake else args.accepted_values
        self.fields = dict(deliveryPlanSha256=self.token, deliverySiteSha256=self.binding["site_file_sha256"],
                           deliveryValuesSha256=self.binding["next_values_fingerprint"])
        self.catalog = plans.catalog_at(inventory.ROOT, self.commit)
        self.journal_hash = None

    def check_journal(self):
        if self.journal_hash:
            evidence._read(self.ledger.with_name("pending.json"), self.journal_hash)

    def remember(self, record):
        """After writing the journal, keep it immutable until the same command finishes."""
        raw = evidence.single._read(self.ledger.with_name("pending.json"))
        if release.fingerprint(json.loads(raw, object_pairs_hook=site_delivery.unique)) != release.fingerprint(record):
            raise ValueError("Site journal changed before publication")
        self.journal_hash = sha256(raw).hexdigest()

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
        _, _, changes = self._verify(False)
        if release_chart.identity(inventory.ROOT, self.commit, self.site) != self.binding["chart_sha256"]:
            raise ValueError("Wrong committed chart at candidate intake")
        raw = evidence.single._read(path)
        receipt = json.loads(raw, object_pairs_hook=site_delivery.unique)
        role = receipt["role"]
        if (role not in changes or evidence.single.inventory.pending_receipt(path)
                or sha256(raw).hexdigest() != self.build["receipts"][role]["sealed_sha256"]):
            raise ValueError("Expected the original sealed receipt from the named build")
        release.verify_receipt(inventory.ROOT, self.plan, receipt, changes)
        self.guard()
        return receipt

    def derived(self):
        state, observed, _ = self._verify(os.path.lexists(self.ledger.with_name("pending.json")))
        values = evidence._read(self.values_file, self.binding["accepted_values_sha256"])
        updated, match = plans.derive(inventory.ROOT, self.ledger, state, self.site, values, observed, self.plan)
        if any(self.binding[k] != v for k, v in match.items()):
            raise ValueError("The site update no longer matches the original plan")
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
                or any(observed.get(k) != v for k, v in self.fields.items())):
            raise ValueError("A different site plan owns this confirmed revision")
        if os.path.lexists(self.ledger.with_name("pending.json")):
            raise ValueError("Complete the interrupted site confirmation before retrying")
        return self.binding["bindings_digest"]
