"""Generation admission policy; formal targets and historical evidence stay intact."""
import re

FORMAL_POLICY = "generation-formal-10.v1"
ADMISSION_POLICY = "generation-positive-success.v1"
NATIVE_POLICY = "generation-native-lerobot.v1"
MIN_FORMAL_EPISODES = 10
OFFLINE_TARGET_BASIS = "current_policy_reference_not_original_run_target"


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


def _offline_admission_matches_original(evidence):
    """Check scalar provenance; the admission writer verifies reports and data."""
    target = evidence.get("assessment_target_episodes")
    original_target = evidence.get("original_target_episodes")
    original_count = evidence.get("original_accepted_episodes")
    original_status = evidence.get("original_status")
    diagnostics = evidence.get("diagnostic_native_executions", 0)
    if (evidence.get("validation_scope") != "offline_admission"
            or evidence.get("acceptance_policy") != ADMISSION_POLICY
            or type(target) is not int or target < MIN_FORMAL_EPISODES
            or target != evidence.get("formal_target_episodes")
            or evidence.get("target_basis") != OFFLINE_TARGET_BASIS
            or evidence.get("native_execution_performed") is not False
            or type(diagnostics) is not int or diagnostics < 0
            or evidence.get("original_validation_scope") != "diagnostic"
            or type(original_target) is not int or not 1 <= original_target < MIN_FORMAL_EPISODES
            or type(original_count) is not int or not 1 <= original_count <= original_target
            or original_count != evidence.get("accepted_episodes")
            or type(evidence.get("original_target_reached")) is not bool
            or original_status not in ("passed", "partial", "failed")):
        return False
    reached = original_count >= original_target
    return (evidence["original_target_reached"] == reached
            and (original_status != "passed" or reached)
            and (original_status != "partial" or not reached))


def native_result_verified(evidence):
    """Check the recorded outcome and readback, independent of the exporter version."""
    if evidence.get("acceptance_policy") != NATIVE_POLICY:
        return False
    count, target = evidence.get("accepted_episodes"), evidence.get("target_episodes")
    exported = evidence.get("export")
    if not isinstance(exported, dict) or not isinstance(exported.get("verification"), dict):
        return False
    report = exported["verification"]
    cameras = report.get("camera_keys")
    if evidence.get("state_observation") == "obs__policy_state":
        observations_verified = cameras == []
    else:
        observations_verified = isinstance(cameras, list) and bool(cameras)
    if (evidence.get("validation_scope") != "native_workbench" or evidence.get("native_execution_performed") is not True
            or type(count) is not int or count < 1 or type(target) is not int or target < 1
            or evidence.get("minimum_successful_episodes") != 1
            or type(evidence.get("target_reached")) is not bool
            or report.get("verified") is not True or report.get("lerobot_version") != "0.4.4"
            or report.get("episodes") != count or type(report.get("frames")) is not int
            or report["frames"] < count or not observations_verified):
        return False
    reached = count >= target
    shortfall = evidence.get("quantity_shortfall")
    if evidence["target_reached"] != reached:
        return False
    if reached:
        return evidence.get("status") == "passed" and shortfall is None
    return (evidence.get("status") == "accepted_partial" and isinstance(shortfall, dict)
            and shortfall.get("actual") == count and shortfall.get("target") == target
            and isinstance(shortfall.get("reason"), str) and bool(shortfall["reason"].strip()))


def evidence_meets_minimum(evidence, *, official_mimicgen=False):
    """Admit audited positive results while retaining historical policy semantics."""
    policy = evidence.get("acceptance_policy")
    scope = evidence.get("validation_scope")
    if policy == NATIVE_POLICY:
        if not native_result_verified(evidence):
            return False
        checksum = evidence["export"]["verification"].get("export_code_sha256")
        return isinstance(checksum, str) and re.fullmatch(r"[0-9a-f]{64}", checksum) is not None
    if scope not in (None, "formal", "offline_admission"):
        return False
    offline = scope == "offline_admission" or any(key in evidence for key in (
        "assessment_target_episodes", "original_validation_scope", "target_basis"))
    if offline and not _offline_admission_matches_original(evidence):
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
    if evidence.get("acceptance_policy") not in {ADMISSION_POLICY, NATIVE_POLICY} or not evidence_meets_minimum(evidence):
        return {}
    actual = evidence["accepted_episodes"]
    target = evidence["target_episodes"] if evidence["acceptance_policy"] == NATIVE_POLICY else evidence["formal_target_episodes"]
    partial = not evidence["target_reached"]
    note = (f"已验证{actual}条成功轨迹，未达到{target}条目标；已按部分成功准入。" if partial
            else f"已验证{actual}条成功轨迹，达到{target}条目标。")
    if evidence.get("validation_scope") == "offline_admission":
        original_target = evidence["original_target_episodes"]
        original_status = evidence["original_status"]
        verb = "完成" if original_status == "passed" else "记录"
        diagnostics = evidence.get("diagnostic_native_executions", 0)
        diagnostic_note = (f"另做{diagnostics}次原生诊断，诊断数据未计入准入。" if diagnostics
                           else "未新增原生运行。")
        note = (f"原诊断批次{verb}{actual}/{original_target}条成功轨迹（原状态：{original_status}）；"
                f"本次离线准入按{actual}/{target}条比较，数量目标未达，已按部分成功准入；"
                f"{diagnostic_note}")
    return {"validation_accepted_episodes": actual, "validation_target_episodes": target,
            "validation_quantity_shortfall": partial, "validation_note": note}
