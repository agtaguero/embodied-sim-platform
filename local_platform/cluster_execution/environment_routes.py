"""Explicit administrator routes for single-image environment checks."""

from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS

_HANDLERS = {"runtime.probe", "service.evaluation_preflight", "service.evaluation"}


def environment_routes(configuration):
    """Once scoped, the route list is exhaustive even with a single eligible image."""
    routes = {}
    for route, profile_id in getattr(configuration, "routes", {}).items():
        if not route.startswith("generic_run."):
            continue
        benchmark = route.removeprefix("generic_run.")
        if benchmark not in ACTIVE_BENCHMARKS:
            raise ValueError(f"Unknown environment benchmark in {route}")
        profile = configuration.profiles.get(profile_id)
        if profile is None:
            raise ValueError("Execution route references an unknown trusted profile")
        if not _HANDLERS.issubset(profile.handlers):
            raise ValueError(f"{route} requires probe, preflight and evaluation on the same profile")
        if not profile.resources.gpu_count or profile.policy or profile.external_host:
            raise ValueError(f"{route} requires a standalone GPU environment profile")
        if profile.source_artifact:
            from .artifact_store.source_layout import registration
            definition, _ = registration(profile.source_artifact["layout"])
            source = definition.get("source", {})
            if (definition.get("benchmark_id") or source.get("benchmark_id")) != benchmark:
                raise ValueError(f"{route} does not match the registered source benchmark")
        routes[benchmark] = route
    return routes


def source_replica_profiles(configuration):
    """Only standalone scoped environments may reuse a published source without a model."""
    names = {configuration.routes[route] for route in environment_routes(configuration).values()}
    return {name for name in names if set(configuration.profiles[name].handlers) == _HANDLERS
            and configuration.profiles[name].source_artifact and not configuration.profiles[name].model_artifact}


def environment_profile(cluster, benchmark):
    routes = getattr(cluster, "environment_routes", {})
    if routes and benchmark not in routes:
        raise ValueError("本站未配置此基准的运行镜像")
    route = routes.get(benchmark, "generic_run")
    return route, cluster.profile_for("service.evaluation", route=route)
