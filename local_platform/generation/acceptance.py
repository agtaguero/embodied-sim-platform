"""Formal acceptance policy; native generation and historical evidence stay intact."""

FORMAL_POLICY = "generation-formal-10.v1"
MIN_FORMAL_EPISODES = 10


def validation_scope(target):
    return "formal" if target >= MIN_FORMAL_EPISODES else "diagnostic"


def formal_evidence_fields(accepted_episodes):
    if type(accepted_episodes) is not int or accepted_episodes < MIN_FORMAL_EPISODES:
        raise ValueError("Formal acceptance requires at least 10 successful complete episodes")
    return {"acceptance_policy": FORMAL_POLICY,
            "minimum_successful_episodes": MIN_FORMAL_EPISODES}


def evidence_meets_minimum(evidence, *, official_mimicgen=False):
    """Apply the new policy explicitly while retaining unmarked legacy evidence."""
    policy = evidence.get("acceptance_policy")
    if policy is not None and policy != FORMAL_POLICY:
        return False
    if evidence.get("validation_scope") == "diagnostic":
        return False
    if policy is not None and evidence.get("minimum_successful_episodes", MIN_FORMAL_EPISODES) != MIN_FORMAL_EPISODES:
        return False
    minimum = MIN_FORMAL_EPISODES if official_mimicgen or policy is not None else 1
    count = evidence.get("accepted_episodes", 0)
    return type(count) is int and count >= minimum
