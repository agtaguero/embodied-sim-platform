"""HTTP choices for fixed-family models. Worker admission still reads the actual proof."""

from importlib import import_module

from local_platform.benchmarks.context import training_provenance
from local_platform.cluster_execution.model_profile import registered_profile
from local_platform.execution_errors import VersionReadUnavailable


def _registrations(models, algorithm, profile):
    """Return the newest registration and possible fallback IDs for this family only."""
    with models.lock:
        latest = models.latest_native_registration(algorithm, profile)
        if not latest:
            return []
        ready = models.db.execute("""SELECT id, json_extract(payload,'$.cluster_profile_id') FROM models
            WHERE json_extract(payload,'$.algorithm')=? AND json_extract(payload,'$.execution_profile')=?
            AND json_extract(payload,'$.status')='READY' AND id<>? ORDER BY rowid DESC""",
            (algorithm, profile, latest)).fetchall()
    return [(latest, None), *ready]


def serial_model_options(service):
    cluster = getattr(service.manager, "cluster_execution", None)
    if cluster is None:
        return service.option_models()

    kind = {"robotwin_serial_native": "robotwin", "robocasa_serial_native": "robocasa"}[service.source]
    family = import_module("local_platform." + kind + "_execution.model_registry")
    registry = service.registry
    candidates = _registrations(registry.models, family.ALGORITHM, family.PROFILE)
    if not candidates:
        robot = {"robotwin": "Aloha AgileX", "robocasa": "PandaOmron"}[kind]
        row = dict(id=None, name=f"Official {registry.qualification_name} Pi0.5 {robot}",
                   algorithm=family.ALGORITHM, model_kind="vision_language_action",
                   benchmark_id=kind, execution_profile=family.PROFILE, model_ready=False,
                   native_control_verified=False, training_provenance=training_provenance(kind),
                   status="BLOCKED", error="等待在集群目标镜像中执行真实输入和前向验证")
        try:
            cluster.model_qualifications._profile(kind)
        except ValueError:
            row.update(status="NOT_INSTALLED", error="集群尚未配置可用的模型资格验证路由")
        return [row]

    config = cluster.executor.configuration
    releases = getattr(config, "release_model_qualifications", {})
    warmups = getattr(config, "evaluation_warmup_seconds", {})
    seen, options = set(), []
    for identifier, original in candidates:
        selected = releases.get(identifier, {}).get("profile_id", original)
        if options and (selected in seen or selected not in config.profiles):
            continue
        try:
            item = registry.model(identifier)
        except VersionReadUnavailable:
            if options:
                continue
            item = dict(registry._owned(identifier), status="BLOCKED", model_ready=False,
                        qualified_status="READY", error="暂时无法读取已登记的资格证明，请稍后重试")
        profile = registered_profile(config, item)
        if profile:
            if profile.id in seen:
                continue
            seen.add(profile.id)
            if profile.id in warmups:
                item = dict(item, warmup_idle_seconds=warmups[profile.id])
        elif options:
            continue
        options.append(item)
    return options
