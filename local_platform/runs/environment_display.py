"""Assemble independent runtime observations without combining host inventories."""
from copy import deepcopy
from uuid import uuid4

from local_platform import runtimes
from .codec import now


def inspect_routes(cluster, cancelled):
    """Synchronous, strict checks. One missing result invalidates the snapshot."""
    from local_platform.cluster_execution.runner import RemoteWorkerRunner

    runner = RemoteWorkerRunner(cluster)
    observations = {}
    for key, route in cluster.environment_routes.items():
        with runner.run("runtime_inspection", "runtime-" + uuid4().hex, "runtime.probe",
                        {"config": {}}, route=route, cancelled=cancelled) as inspected:
            inspected.handle.cleanup_inputs()
            observations[key] = ({"checked_at": now()}, inspected.result)
    return merge(cluster.environment_routes, observations, runtimes.display_catalog({}),
                 runtimes.display_system({}), strict=True)


def observe_routes(probes, routes, config, refresh):
    observations = {}
    for key, route in routes.items():
        try:
            observations[key] = probes.observe(
                "runtime_inspection", "runtime.probe", {"config": {}}, route=route,
                fingerprint=config, start=refresh, refresh=refresh, max_age=30,
            )
        except ValueError as exc:
            observations[key] = ({"error": str(exc)[:1000]}, None)
    return observations


def _one(rows, key):
    if isinstance(rows, list):
        matches = [item for item in rows if isinstance(item, dict) and item.get("id") == key]
        if len(matches) == 1:
            return matches[0]
    raise ValueError(f"{key} 的运行环境检查结果缺失或重复")


def _extract(result, item):
    key = item["id"]
    if not isinstance(result, dict) or not isinstance(result.get("system"), dict):
        raise ValueError(f"{key} 的运行环境检查结果无效")
    found = _one(result.get("catalog"), key)
    row = _one(result["system"].get("runtimes"), key)
    if (not item["manifest_sha256"] or item["manifest_sha256"] != found.get("manifest_sha256")
            or not isinstance(found.get("tasks"), list) or not isinstance(found.get("backends"), list)
            or len(found["backends"]) != 1 or not isinstance(found["backends"][0], dict)
            or found["backends"][0].get("runtime_id") != key):
        raise ValueError(f"{key} 的运行镜像与当前任务清单或后端不一致")
    return deepcopy(found), deepcopy(row)


def merge(routes, observations, catalog, system, *, strict=False):
    # Use the controller's static inventory as the shape, never any other image's
    # negative or positive observations. Only configured profiles affect progress.
    states = []
    rows = []
    for index, item in enumerate(catalog):
        key = item["id"]
        row = _one(system["runtimes"], key)
        info, result = observations.get(key, ({}, None))
        status = {"checked_at": None, "refreshing": False, "stale": False, "error": None, **info}
        if key not in routes:
            status["error"] = "本站未配置此基准的运行镜像"
        elif result is not None or status["checked_at"]:
            try:
                if status["error"] or not status["checked_at"]:
                    raise ValueError(f"{key} 的运行环境检查缺少完成记录")
                catalog[index], row = _extract(result, item)
            except ValueError as exc:
                if strict:
                    raise
                status.update(checked_at=None, error=str(exc), refreshing=False)
        if status["error"]:
            for entry in [row, *item["backends"], *item["tasks"]]:
                entry.update(available=False, reason=status["error"])
            item["available_task_count"] = 0
        status["state"] = "error" if status["error"] else "checked" if status["checked_at"] else "unchecked"
        catalog[index]["runtime_inspection"] = status
        rows.append(row)
        if key in routes:
            states.append((key, status))
    if len(states) != len(routes):
        raise ValueError("本站基准路由与当前任务目录不一致")
    if len(states) == 1:
        summary = dict(states[0][1])
    else:
        error = "；".join(f"{key}：{s['error']}" for key, s in states if s["error"])
        stamps = [s["checked_at"] for _, s in states]
        summary = dict(state="error" if error else "checked" if all(stamps) else "unchecked",
                       checked_at=min(stamps) if all(stamps) else None, error=error or None,
                       stale=any(s["stale"] for _, s in states),
                       refreshing=any(s["refreshing"] for _, s in states))
    system.update(runtimes=rows, mode="kubernetes", hardware_scope="controller", runtime_inspection=summary)
    return catalog, system
