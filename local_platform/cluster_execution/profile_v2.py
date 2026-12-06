"""Validate the placement and timing of a frozen Kubernetes execution profile."""

from __future__ import annotations

import re

from .models import dns_label

SCHEMA = "sim-platform-profile.v2"
BUDGET_LIMITS = {
    "queue_wait_seconds": 604800,
    "startup_seconds": 3600,
    "wall_seconds": 604800,
    "termination_seconds": 3600,
    "finalize_seconds": 604800,
}
PLACEMENT = {"nodeSelector", "tolerations", "affinity", "priorityClassName", "runtimeClassName"}
LIBERO_POLICY_ADAPTERS = {"pi05-libero", "groot17-libero10", "oft-libero10"}
REQUIRED = "requiredDuringSchedulingIgnoredDuringExecution"
MANISKILL_CPU_POLICIES = {"maniskill-ppo", "maniskill-rgb-sac"}
PREFERRED = "preferredDuringSchedulingIgnoredDuringExecution"


def fields(value, required, allowed):
    if not isinstance(value, dict) or set(value) - allowed or not required <= set(value):
        raise ValueError("Missing or unknown Kubernetes profile fields")


def label(value, *, key=False):
    if not isinstance(value, str):
        raise ValueError("Invalid Kubernetes label")
    if key and "/" in value:
        prefix, value = value.split("/", 1)
        if len(prefix) > 253 or any(
            not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", part) for part in prefix.split(".")
        ):
            raise ValueError("Invalid Kubernetes label prefix")
    if (key or value) and not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?", value):
        raise ValueError("Invalid Kubernetes label")


def selectors(value):
    if not isinstance(value, dict):
        raise ValueError("Kubernetes selector must be a label mapping")
    for key, item in value.items():
        label(key, key=True)
        label(item)


def expressions(terms, *, numeric=False):
    if not isinstance(terms, list):
        raise ValueError("Kubernetes match expressions must be a list")
    for term in terms:
        fields(term, {"key", "operator"}, {"key", "operator", "values"})
        label(term["key"], key=True)
        operator, values = term["operator"], term.get("values", [])
        if not isinstance(values, list):
            raise ValueError("Invalid selector values")
        for value in values:
            label(value)
        if (
            operator
            not in (
                {"In", "NotIn", "Exists", "DoesNotExist", "Gt", "Lt"}
                if numeric
                else {"In", "NotIn", "Exists", "DoesNotExist"}
            )
            or operator in {"In", "NotIn"}
            and not values
            or operator in {"Exists", "DoesNotExist"}
            and values
            or operator in {"Gt", "Lt"}
            and (len(values) != 1 or not values[0].isdecimal())
        ):
            raise ValueError("Invalid selector operator or values")


def affinity_term(kind, term):
    if kind == "nodeAffinity":
        fields(term, set(), {"matchExpressions", "matchFields"})
        if not term.get("matchExpressions") and not term.get("matchFields"):
            raise ValueError("Node affinity needs a nonempty selector term")
        for group in term.values():
            expressions(group, numeric=True)
        return
    fields(term, {"topologyKey"}, {"topologyKey", "namespaces", "namespaceSelector", "labelSelector"})
    label(term["topologyKey"], key=True)
    names = term.get("namespaces", [])
    if not isinstance(names, list):
        raise ValueError("Affinity namespaces must be a list")
    for name in names:
        dns_label(name, "affinity namespace")
    for key in ("namespaceSelector", "labelSelector"):
        if key in term:
            fields(term[key], set(), {"matchLabels", "matchExpressions"})
            selectors(term[key].get("matchLabels", {}))
            expressions(term[key].get("matchExpressions", []))


def validate_placement(placement):
    fields(placement, {"priorityClassName"}, PLACEMENT)
    if not placement["priorityClassName"]:
        raise ValueError("Profile v2 requires an existing non-preempting PriorityClass")
    selectors(placement.get("nodeSelector", {}))
    for key in ("runtimeClassName", "priorityClassName"):
        if placement.get(key) is not None:
            name = placement[key]
            if not isinstance(name, str) or len(name) > 253:
                raise ValueError("Invalid Kubernetes placement class")
            for part in name.split("."):
                dns_label(part, key)
    tolerations = placement.get("tolerations", [])
    if not isinstance(tolerations, list):
        raise ValueError("Kubernetes tolerations must be a list")
    for entry in tolerations:
        fields(entry, {"key", "operator", "effect"}, {"key", "operator", "effect", "value", "tolerationSeconds"})
        label(entry["key"], key=True)
        label(entry.get("value", ""))
        if (
            entry["operator"] not in {"Exists", "Equal"}
            or entry["effect"] not in {"NoSchedule", "PreferNoSchedule", "NoExecute"}
            or entry["operator"] == "Exists"
            and entry.get("value")
            or "tolerationSeconds" in entry
            and (
                entry["effect"] != "NoExecute"
                or type(entry["tolerationSeconds"]) is not int
                or entry["tolerationSeconds"] < 0
            )
        ):
            raise ValueError("Invalid Kubernetes toleration")
    affinity = placement.get("affinity", {})
    fields(affinity, set(), {"nodeAffinity", "podAffinity", "podAntiAffinity"})
    for kind, rules in affinity.items():
        fields(rules, set(), {REQUIRED, PREFERRED})
        if REQUIRED in rules:
            terms = rules[REQUIRED]
            if kind == "nodeAffinity":
                fields(terms, {"nodeSelectorTerms"}, {"nodeSelectorTerms"})
                terms = terms["nodeSelectorTerms"]
            if not isinstance(terms, list) or not terms:
                raise ValueError("Required affinity needs a list of terms")
            for term in terms:
                affinity_term(kind, term)
        preferences = rules.get(PREFERRED, [])
        if not isinstance(preferences, list):
            raise ValueError("Preferred affinity needs a list of weighted terms")
        for entry in preferences:
            key = "preference" if kind == "nodeAffinity" else "podAffinityTerm"
            fields(entry, {"weight", key}, {"weight", key})
            if type(entry["weight"]) is not int or not 1 <= entry["weight"] <= 100:
                raise ValueError("Affinity weight must be an integer in 1..100")
            affinity_term(kind, entry[key])


def validate(topology, budgets, placement, identity, *, frozen=False):
    if topology != "single-worker":
        from local_platform.execution_capacity.resources import Resources

        role = peer_role(topology)
        keys = {"kind", "adapter", role + "_image", role + "_resources"}
        if topology["adapter"] == "octo-simpler":
            from .artifact_store.simpler_inputs import checkpoint_ids
            keys.add("checkpoint_id")
            if not isinstance(topology.get("checkpoint_id"), str) or not frozen and topology["checkpoint_id"] not in checkpoint_ids():
                raise ValueError("Select a registered Octo checkpoint for the paired profile")
        if topology["adapter"] == "maniskill-ppo":
            from local_platform.evaluation_protocols import get_protocol
            keys.add("checkpoint_id")
            if not isinstance(topology.get("checkpoint_id"), str) or not frozen and topology["checkpoint_id"] not in {
                    row["checkpoint_id"] for row in get_protocol("maniskill-ppo-checkpoints.v1")["configurations"]}:
                raise ValueError("Select a registered ManiSkill PPO checkpoint")
        if topology["adapter"] == "maniskill-rgb-sac":
            keys.add("checkpoint_id")
            if topology.get("checkpoint_id") != "rgb-sac":
                raise ValueError("Select the registered ManiSkill RGB SAC checkpoint")
        if topology["adapter"] == "pi05-robodojo":
            from local_platform.robodojo.contract import MODEL_IDS
            keys.add("checkpoint_id")
            if topology.get("checkpoint_id") not in MODEL_IDS.values():
                raise ValueError("Select a fixed RoboDojo training checkpoint")
        if topology["adapter"] == "pi05-robotwin":
            from local_platform.cluster_execution.paired_peer_source import transport_sha256
            keys.add("transport_sha256")
            if (not isinstance(topology.get("transport_sha256"), str) or not re.fullmatch("[0-9a-f]{64}", topology["transport_sha256"])
                    or not frozen and topology["transport_sha256"] != transport_sha256()):
                raise ValueError("RoboTwin profile requires the installed transport digest")
        fields(topology, keys, keys)
        image = topology[role + "_image"]
        if not isinstance(image, str) or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image):
            raise ValueError("Companion image must be pinned by digest")
        companion = Resources.from_dict(topology[role + "_resources"])
        needs_gpu = topology["adapter"] not in LIBERO_POLICY_ADAPTERS and topology["adapter"] not in MANISKILL_CPU_POLICIES
        if bool(companion.gpu_count) != needs_gpu:
            raise ValueError("Companion device requirements differ from its registered adapter")
    fields(budgets, set(BUDGET_LIMITS), set(BUDGET_LIMITS))
    for key, maximum in BUDGET_LIMITS.items():
        if type(budgets[key]) is not int or not 1 <= budgets[key] <= maximum:
            raise ValueError("Invalid trusted profile budget " + key)
    names = {"run_as_user", "run_as_group", "fs_group"}
    fields(identity, names, names)
    if any(type(v) is not int or not 1 <= v <= 2**31 - 1 for v in identity.values()):
        raise ValueError("Profile v2 requires non-root worker and filesystem identities")
    validate_placement(placement)


def effective_placement(profile):
    placement = {k: v for k, v in profile.policy["placement"].items() if v not in ({}, [], None)}
    placement["preemptionPolicy"] = "Never"
    if profile.gpu_class:
        placement["nodeSelector"] = {**profile.gpu_class.node_selector, **placement.get("nodeSelector", {})}
    return placement


def verify_placement(actual, expected):
    from .models import AttemptFenced

    default_taints = ("node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable")
    remaining = list(actual.get("tolerations", []))
    for entry in expected.get("tolerations", []):
        if entry not in remaining:
            raise AttemptFenced("Worker Pod lacks a frozen toleration")
        remaining.remove(entry)
    if any(
        t.get("key") not in default_taints
        or t.get("effect") != "NoExecute"
        or t.get("operator") != "Exists"
        or set(t) != {"key", "effect", "operator", "tolerationSeconds"}
        or t["tolerationSeconds"] != 300
        for t in remaining
    ):
        raise AttemptFenced("Worker Pod has an unapproved toleration")
    for field in (PLACEMENT - {"tolerations"}) | {"preemptionPolicy"}:
        if actual.get(field) != expected.get(field):
            raise AttemptFenced("Worker Pod differs from frozen placement: " + field)

def peer_role(topology):
    if isinstance(topology, dict):
        pair = topology.get("kind"), topology.get("adapter")
        if pair[0] == "policy-simulator" and (pair[1] in LIBERO_POLICY_ADAPTERS or pair[1] == "octo-simpler"):
            return "simulator"
        if pair in {("simulator-policy", "pi05-robotwin"), ("simulator-policy", "pi05-robocasa"),
                    ("simulator-policy", "pi05-robodojo"), ("simulator-policy", "maniskill-ppo"),
                    ("simulator-policy", "maniskill-rgb-sac")}:
            return "policy"
    raise ValueError("Unsupported paired execution adapter")


def container_resources(aggregate, topology):
    """The scheduler reserves the sum. Each container verifies its own cgroup."""
    from local_platform.execution_capacity.resources import Resources

    if not isinstance(topology, dict):
        return aggregate
    companion = topology[peer_role(topology) + "_resources"]
    return Resources.from_dict({key: value - companion[key] for key, value in aggregate.items()}).to_dict()


def policy_vram(aggregate, topology):
    if isinstance(topology, dict) and peer_role(topology) == "policy":
        return topology["policy_resources"]["gpu_memory_mib"]
    return container_resources(aggregate, topology)["gpu_memory_mib"]


def paired_topology(envelope):
    topology = (envelope.get("profile_snapshot") or {}).get("topology")
    return topology if isinstance(topology, dict) else None
