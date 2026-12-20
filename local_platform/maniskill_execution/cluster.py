"""Match ManiSkill plans and display rows to administrator-owned checkpoint routes."""

from local_platform.cluster_execution.profile_v2 import MANISKILL_CPU_POLICIES
from .contract import PROFILE, PROTOCOL_IDS, VISUAL_PROTOCOL


def _pair(profile):
    topology = (getattr(profile, "policy", None) or {}).get("topology")
    if not isinstance(topology, dict):
        return None
    if (topology.get("adapter") not in MANISKILL_CPU_POLICIES
            or not {"service.native", "service.native_preflight"}.issubset(profile.handlers)):
        raise ValueError("ManiSkill requires a compatible policy and both preflight and execution handlers")
    return topology


def for_plan(cluster, service, request, plan):
    routes = cluster.executor.configuration.routes
    prefix = service.source + "."
    explicit = any(key.startswith(prefix) for key in routes)
    default = None
    if not explicit:
        default = cluster.profile_for("service.native", route=service.source)
        if not _pair(default):
            return default

    if plan is None:
        plan = service.plans.get(request["plan_id"], full=True)["plan"]
    protocol = plan["protocol"]["id"]
    model = request.get("model_id")
    if protocol not in PROTOCOL_IDS or (protocol == VISUAL_PROTOCOL) != bool(model):
        raise ValueError("ManiSkill visual plans require a model and PPO plans use their own checkpoints")
    if protocol == VISUAL_PROTOCOL:
        adapter, checkpoint = "maniskill-rgb-sac", model
    else:
        checkpoints = {row["checkpoint_id"] for row in plan["configurations"]}
        adapter, checkpoint = "maniskill-ppo", next(iter(checkpoints)) if len(checkpoints) == 1 else None

    mapped = checkpoint and prefix + checkpoint in routes
    if mapped:
        selected = cluster.profile_for("service.native", route=prefix + checkpoint)
    else:
        # Never let the single-handler fallback silently select an unrelated pair.
        if explicit and service.source not in routes:
            raise ValueError("No ManiSkill execution route matches this plan")
        selected = default or cluster.profile_for("service.native", route=service.source)
    pair = _pair(selected)
    if not mapped and not pair:
        return selected
    if not pair or pair["adapter"] != adapter or pair["checkpoint_id"] != checkpoint:
        raise ValueError("ManiSkill model route differs from the frozen plan checkpoint")
    return selected


def catalog(cluster, service):
    """Resolve the display profile without inventing a default among several execution profiles."""
    from local_platform.cluster_execution.native_adapter import catalog_profile

    routes = cluster.executor.configuration.routes
    prefix = service.source + "."
    profiles = {key[len(prefix):]: cluster.profile_for("service.native", route=key)
                for key in routes if key.startswith(prefix)}
    default = cluster.native_profile(service, {}) if not profiles or service.source in routes else None
    default_pair = _pair(default) if default else None
    if (profiles or default_pair) and "native_catalog." + service.source not in routes:
        raise ValueError("Paired ManiSkill execution requires an explicit CPU catalog route")
    display = catalog_profile(cluster, service, default or next(iter(profiles.values())))
    legacy = default is not None and default_pair is None
    if legacy and getattr(default, "model_artifact", None) != getattr(display, "model_artifact", None):
        raise ValueError("ManiSkill catalog and default model revisions differ")
    if not profiles and legacy:
        return display, None
    if display.resources.gpu_count:
        raise ValueError("The paired ManiSkill catalog must use a CPU profile")
    if default_pair:
        profiles.setdefault(default_pair["checkpoint_id"], default)
    expected = {}
    for checkpoint, profile in profiles.items():
        pair = _pair(profile)
        if not pair or pair["checkpoint_id"] != checkpoint:
            raise ValueError("ManiSkill catalog route differs from its checkpoint")
        if profile.image != display.image:
            raise ValueError("ManiSkill catalog and execution must read the same immutable image")
        # The PPO catalog is built into the simulator. The visual registry is in the mounted revision.
        visual = pair["adapter"] == "maniskill-rgb-sac"
        if visual and profile.model_artifact != display.model_artifact:
            raise ValueError("ManiSkill catalog and visual model revisions differ")
        expected[checkpoint] = service.profile if visual else PROFILE
    return display, (expected, legacy)


def visible_models(items, selection):
    """Reapply current routes even on a display cache hit. Preflight still checks every input."""
    expected, legacy = selection
    result, found = [], set()
    if not isinstance(items, list):
        raise ValueError("Expected a ManiSkill checkpoint list")
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            raise ValueError("Invalid ManiSkill catalog entry")
        checkpoint = item["id"]
        if checkpoint in expected:
            family = expected[checkpoint]
            if (checkpoint in found or item.get("execution_profile") != family
                    or family != PROFILE and item.get("tasks") != ["PickCube-v1"]):
                raise ValueError("ManiSkill catalog contains an ambiguous or incompatible checkpoint")
            found.add(checkpoint)
        elif not legacy:
            continue
        result.append(item)
    if found != expected.keys():
        raise ValueError("ManiSkill catalog is missing a routed checkpoint")
    return result
