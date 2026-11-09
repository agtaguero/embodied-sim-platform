"""Interpret frozen legacy evidence without granting execution admission."""

PROFILE = "libero-full130-platform-adapter.v2"
REFERENCE_PROFILE = "libero-full130-reference.v1"
BENCHMARK_PROFILE = "libero-benchmark-default.v1"


def reference_scope(profile_id):
    if profile_id == BENCHMARK_PROFILE:
        return {"reference_pipeline_conformance": "BENCHMARK_SERIAL_CONTRACT",
                "reference_adaptations": ["explicit_task_session_seed", "model_owned_observation_preprocessing"],
                "reference_entrypoint": "libero/lifelong/metric.py:evaluate_one_task_success",
                "reference_parallelism": "use_mp_false"}
    return {"reference_pipeline_conformance": "NOT_VERIFIED" if profile_id == REFERENCE_PROFILE else "N/A",
            "reference_adaptations": ["per_case_policy_and_environment_seed", "post_warmup_observation",
                                      "serial_per_case_policy_reset", "native_camera_256_vs_reference_default_128"]
                                      if profile_id == REFERENCE_PROFILE else []}


def seed_binding(case, profile_id, reference_seed=None):
    """Bind explicit reference configuration seeds without rewriting saved cases."""
    if profile_id not in (PROFILE, REFERENCE_PROFILE, BENCHMARK_PROFILE):
        raise ValueError("Unknown retired LIBERO profile")
    if reference_seed is not None and (type(reference_seed) is not int or not 0 <= reference_seed < 2**31):
        raise ValueError("Reference seed must be an explicit integer in [0,2147483647]")
    if profile_id in (REFERENCE_PROFILE, BENCHMARK_PROFILE):
        seed = case["eval_seed"]
        if seed is not None and reference_seed is not None and seed != reference_seed:
            raise ValueError("Explicit reference seed conflicts with the frozen evaluation seed")
        seed = reference_seed if seed is None else seed
        rule = ("task_session_seed_once" if profile_id == BENCHMARK_PROFILE
                else "explicit_reference_seed_per_serial_case")
    else:
        if reference_seed is not None:
            raise ValueError("Reference seed is only supported by the LIBERO reference profile")
        seed, rule = case["policy_seed"], "frozen_case_policy_seed"
    if type(seed) is not int or not 0 <= seed < 2**31:
        raise ValueError("An explicit frozen reference/model policy seed is required")
    return {"rule": rule, "policy_seed": seed, "reference_seed": reference_seed,
            "frozen_policy_seed": case["policy_seed"], "frozen_eval_seed": case["eval_seed"]}
