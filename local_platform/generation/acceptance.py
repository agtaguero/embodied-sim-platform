"""Generation admission policy; formal targets and historical evidence stay intact."""

FORMAL_POLICY = "generation-formal-10.v1"
ADMISSION_POLICY = "generation-positive-success.v1"
MIN_FORMAL_EPISODES = 10


def validation_scope(target):
    return "formal" if target >= MIN_FORMAL_EPISODES else "diagnostic"


def formal_evidence_fields(accepted_episodes):
    if type(accepted_episodes) is not int or accepted_episodes < MIN_FORMAL_EPISODES:
        raise ValueError("Formal acceptance requires at least 10 successful complete episodes")
    return {"acceptance_policy": FORMAL_POLICY,
            "minimum_successful_episodes": MIN_FORMAL_EPISODES}


def admission_evidence_fields(accepted_episodes, target_episodes=MIN_FORMAL_EPISODES, *, shortfall_reason=None):
    """Describe separately audited evidence without changing a job or manifest."""
    if type(accepted_episodes) is not int or accepted_episodes < 1:
        raise ValueError("Admission requires at least one successful complete episode")
    if type(target_episodes) is not int or target_episodes < MIN_FORMAL_EPISODES:
        raise ValueError("Admission evidence requires a formal target of at least 10")
    reached = accepted_episodes >= target_episodes
    if not reached and (not isinstance(shortfall_reason, str) or not shortfall_reason.strip()):
        raise ValueError("Partial admission requires its actual quantity shortfall reason")
    return {"status": "passed" if reached else "accepted_partial",
            "acceptance_policy": ADMISSION_POLICY, "minimum_successful_episodes": 1,
            "formal_target_episodes": target_episodes, "target_reached": reached,
            "quantity_shortfall": None if reached else {
                "actual": accepted_episodes, "target": target_episodes, "reason": shortfall_reason}}


def evidence_meets_minimum(evidence, *, official_mimicgen=False):
    """Admit audited positive results while retaining historical policy semantics."""
    policy = evidence.get("acceptance_policy")
    if evidence.get("validation_scope") == "diagnostic":
        return False
    count = evidence.get("accepted_episodes", 0)
    if policy == ADMISSION_POLICY:
        target = evidence.get("formal_target_episodes")
        shortfall = evidence.get("quantity_shortfall")
        if (type(count) is not int or count < 1 or type(target) is not int
                or target < MIN_FORMAL_EPISODES or type(evidence.get("minimum_successful_episodes")) is not int
                or evidence["minimum_successful_episodes"] != 1
                or type(evidence.get("target_reached")) is not bool):
            return False
        reached = count >= target
        if evidence["target_reached"] != reached:
            return False
        if reached:
            return evidence.get("status") == "passed" and shortfall is None
        return (evidence.get("status") == "accepted_partial" and isinstance(shortfall, dict)
                and type(shortfall.get("actual")) is int and shortfall["actual"] == count
                and type(shortfall.get("target")) is int and shortfall["target"] == target
                and isinstance(shortfall.get("reason"), str) and bool(shortfall["reason"].strip()))
    if policy is not None and policy != FORMAL_POLICY:
        return False
    if evidence.get("status") != "passed":
        return False
    if policy is not None and evidence.get("minimum_successful_episodes", MIN_FORMAL_EPISODES) != MIN_FORMAL_EPISODES:
        return False
    minimum = MIN_FORMAL_EPISODES if official_mimicgen or policy is not None else 1
    return type(count) is int and count >= minimum


def admission_display_fields(evidence):
    """Expose only scalar presentation facts, without relabelling old evidence."""
    if evidence.get("acceptance_policy") != ADMISSION_POLICY or not evidence_meets_minimum(evidence):
        return {}
    actual, target = evidence["accepted_episodes"], evidence["formal_target_episodes"]
    partial = not evidence["target_reached"]
    note = (f"已验证{actual}条成功轨迹，未达到{target}条目标；已按部分成功准入。" if partial
            else f"已验证{actual}条成功轨迹，达到{target}条目标。")
    return {"validation_accepted_episodes": actual, "validation_target_episodes": target,
            "validation_quantity_shortfall": partial, "validation_note": note}
