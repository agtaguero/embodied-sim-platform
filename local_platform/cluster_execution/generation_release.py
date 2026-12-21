"""Administrator-published generation versions and their immutable worker input bindings."""
import json
from pathlib import Path
import re

from .artifacts import digest
from .models import dns_label, document_digest


CACHE_MOUNT = "/var/run/sim-generation-inputs"
SHA = re.compile(r"[0-9a-f]{64}")


def validate_publication(value, configuration):
    if value is None:
        return
    if (not isinstance(value, dict) or set(value) - {"routes"} != {"claim", "recipes"}
            or configuration.artifact_backend != "s3" or configuration.volumes):
        raise ValueError("Generation publication requires fixed image and S3 inputs and a dedicated cache PVC")
    dns_label(value["claim"], "generation input PVC")
    recipes = value["recipes"]
    if (not isinstance(recipes, dict) or len(recipes) > 2048
            or any(not isinstance(k, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,160}", k)
                   or not isinstance(v, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", v)
                   for k, v in recipes.items())):
        raise ValueError("Generation publications must identify specific recipe versions")
    routes = value.get("routes", {})
    if (not isinstance(routes, dict) or any(key not in recipes or not isinstance(route, str)
                                            or route not in configuration.routes for key, route in routes.items())):
        raise ValueError("Publication routes must bind a published recipe to an existing execution route")


def publication_route(config, recipe):
    overrides = config.generation_publication.get("routes", {})
    return overrides.get(recipe["id"], "generation." + recipe["provider"])


def binding(config, profile, recipe):
    publication = config.generation_publication
    version = publication["recipes"].get(recipe["id"])
    if version is None:
        raise ValueError("此配方版本尚未发布")
    route = publication_route(config, recipe)
    if (config.routes.get(route) != profile.id or profile.external_host is not None
            or not {"generation.freeze", "cli.generation"} <= set(profile.handlers)):
        raise ValueError("配方发布的固定镜像、执行配置或路由不匹配")
    # Several recipes can share a provider. The source archive belongs to
    # exactly one task even when the publication route and image are identical.
    from .artifact_store import libero_inputs, maniskill_inputs, source_layout
    layout = (profile.source_artifact or {}).get("layout", "")
    suite = recipe["provider"] == "libero_suite_source_replay"
    if layout.startswith(libero_inputs.PREFIX) != suite:
        raise ValueError("LIBERO 套件回放需要专用的示范来源")
    public = recipe["provider"] == maniskill_inputs.PROVIDER
    if layout.startswith(maniskill_inputs.PREFIX) != public:
        raise ValueError("ManiSkill 公开回放需要专用的轨迹来源")
    if public:
        maniskill_inputs.check_recipe(*source_layout.registration(layout), recipe, profile)
    elif suite:
        source, _ = source_layout.registration(layout)
        if (recipe.get("benchmark_id") != source["benchmark_id"] or recipe.get("task_id") != source["task_id"]
                or recipe.get("official_source_id") != source["id"]):
            raise ValueError("LIBERO 配方与固定来源的任务或源数据不匹配")
    elif layout.startswith(source_layout.PREFIX):
        definition, _ = source_layout.registration(layout)
        if (recipe.get("benchmark_id") != "robocasa" or recipe.get("task_id") != source_layout.task_id(layout)
                or recipe.get("official_source_id") != definition["source"]["id"]):
            raise ValueError("RoboCasa 配方与固定来源的任务或源数据不匹配")
    fixed = config.immutable_input_identity(profile)
    if fixed is None:
        raise ValueError("配方发布需要不可变输入")
    inputs = ["prepared-generation-inputs.v1", config.namespace, publication["claim"],
              profile.image, profile.source_artifact, profile.model_artifact]
    if layout.startswith("robotwin-native/") and config.runtime_root != "/app":
        inputs.append(config.runtime_root)
    key = document_digest(inputs)
    target = document_digest(["generation-release.v1", recipe, version, route, fixed, key])
    return {"recipe_id": recipe["id"], "version": version, "target": target, "key": key}


def worker_binding(config, profile, handler, invocation, *, lookup_recipe):
    if not config.generation_publication or handler not in {"generation.freeze", "cli.generation"}:
        return None
    release = invocation.get("generation_release")
    if not isinstance(release, dict):
        raise ValueError("生成任务缺少当前发布版本的准备证据")
    if lookup_recipe is None:
        raise ValueError("生成发布需要已配置的配方目录")
    current = binding(config, profile, lookup_recipe(release.get("recipe_id")))
    expected = dict(current)
    if handler == "cli.generation":
        for name in ("seal_sha256", "execution_sha256"):
            checksum = release.get(name)
            if not isinstance(checksum, str) or not SHA.fullmatch(checksum):
                raise ValueError("执行缺少已发布解包输入或运行身份的封存摘要")
            expected[name] = checksum
    elif invocation.get("recipe_id") != current["recipe_id"]:
        raise ValueError("发布任务配方不匹配")
    if release != expected:
        raise ValueError("配方、源数据、权重、镜像或配置版本已改变")
    return {**expected, "claim": config.generation_publication["claim"]}


def require_publication(executor, profile, prepared):
    """Only the current successful publisher may authorize a frozen execution document."""
    from .artifact_store.sealed_files import SealedFiles

    release = {k: v for k, v in prepared.items() if k != "claim"}
    selected = {k: release[k] for k in ("recipe_id", "version", "target", "key")}
    invocation = {"recipe_id": selected["recipe_id"], "generation_release": selected}
    with executor.store.unit_of_work(read_only=True):
        public = executor.store.db.execute(
            """SELECT a.result::jsonb AS completion FROM tasks t
            JOIN remote_attempts a ON a.attempt_id = t.current_attempt_id
            JOIN publications p ON p.task_id = t.id AND p.attempt_id = a.attempt_id
            WHERE t.project_id='default' AND t.scope='generation_release' AND t.source_id=%s
              AND t.status='SUCCEEDED' AND t.desired_state='RUN' AND p.result_slot='execution-output'
              AND a.state='succeeded' AND a.cleanup_complete=1
              AND a.envelope::jsonb->>'handler'='generation.freeze' AND a.envelope::jsonb->>'profile_sha256'=%s
              AND a.envelope::jsonb#>'{payload,invocation}'=%s::jsonb""",
            (selected["target"], profile.sha256, json.dumps(invocation)),
        ).fetchone()
    if public is None:
        raise ValueError("所选发布版本缺少当前项目的原生准备证据")
    completion = public["completion"]
    revision = executor.artifacts.resolve("default", completion["artifact_ref"])
    if revision["sha256"] != completion["artifact_manifest_sha256"]:
        raise ValueError("配方准备回执与已发布对象版本不符")
    # Only the small evidence document is read. Bulk source and weight objects are never opened here.
    files = SealedFiles(executor.artifacts.objects, revision["files"])
    name = "attempt-result.json"
    row = files.row(name)
    if completion["result_file"] != {k: row[k] for k in ("path", "sha256", "size_bytes")}:
        raise ValueError("配方准备回执摘要已改变")
    result = json.loads(files.read(name, 16 * 1024 * 1024))
    if (result.get("generation_release") != release or result["recipe"].get("dependencies_ready") is not True
            or digest(result["recipe"]["execution"]) != release["execution_sha256"]):
        raise ValueError("所选执行配置或封存摘要未通过当前版本的原生检查")


def retire_cache(store, config, key, *, lookup_recipe):
    """Maintenance runs with this project's PVC mounted read-write at the container cache mount."""
    from .artifact_store.generation_cache import reclaim

    if not config.generation_publication or not SHA.fullmatch(key):
        raise ValueError("A generation publication and exact cache key are required")
    for recipe_id in config.generation_publication["recipes"]:
        recipe = lookup_recipe(recipe_id)
        profile = config.profiles[config.routes[publication_route(config, recipe)]]
        if binding(config, profile, recipe)["key"] == key:
            raise ValueError("当前发布版本仍引用此输入")
    with store.unit_of_work(read_only=True):
        active = store.db.execute(
            """SELECT 1 FROM tasks t LEFT JOIN remote_attempts a ON a.attempt_id=t.current_attempt_id
            WHERE t.project_id='default' AND t.spec::jsonb#>>'{payload,prepared_generation,key}'=%s
              AND (t.status NOT IN ('SUCCEEDED','FAILED','EXPIRED','CANCELLED') OR a.cleanup_complete=0)
            LIMIT 1""", (key,),
        ).fetchone()
    if active:
        raise ValueError("尚有作业在等待或使用此已验输入")
    reclaim(Path(CACHE_MOUNT), key)
    return {"retired_input_key": key}
