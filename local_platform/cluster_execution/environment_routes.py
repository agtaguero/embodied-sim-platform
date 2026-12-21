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
        profile = configuration.profiles[profile_id]
        if not _HANDLERS.issubset(profile.handlers):
            raise ValueError(f"{route} requires probe, preflight and evaluation on the same profile")
        if not profile.resources.gpu_count or profile.policy or profile.external_host:
            raise ValueError(f"{route} requires a standalone GPU environment profile")
        routes[benchmark] = route
    return routes


def environment_profile(cluster, benchmark):
    routes = getattr(cluster, "environment_routes", {})
    if routes and benchmark not in routes:
        raise ValueError("本站未配置此基准的运行镜像")
    route = routes.get(benchmark, "generic_run")
    return route, cluster.profile_for("service.evaluation", route=route)
