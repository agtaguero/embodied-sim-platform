"""Publish image-owned recipe checks through the ordinary durable worker queue."""
from copy import deepcopy
from datetime import datetime, timezone
import logging
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from fastapi import HTTPException

from local_platform.execution_errors import AttemptFenced
from local_platform.cluster_execution.artifacts import digest as artifact_digest
from local_platform.cluster_execution.artifact_store.generation_cache import pin
from local_platform.cluster_execution.generation_release import CACHE_MOUNT, binding, publication_route
from local_platform.cluster_execution.recipe_freeze import target_lock
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.generation.catalog import recipe_definitions
from local_platform.native.content import digest
from local_platform.persistence.business_queue import BusinessQueue
from local_platform.persistence.controller_lease import ControllerTermLost
from local_platform.read_cache import ReadCache
from .capabilities import declared_recipe


SCOPE = "generation_release"

class PreparingRelease(HTTPException):
    def __init__(self, version):
        super().__init__(409, "配方版本准备中：" + version)


class GenerationReleases:
    def __init__(self, service, cluster):
        self.service = service
        self.runner = RemoteWorkerRunner(cluster)
        self.config = self.runner.configuration
        if not Path(CACHE_MOUNT).is_dir():
            raise ValueError("Mount the generation input PVC on the control service at " + CACHE_MOUNT)
        self.store = self.runner.executor.store
        self.results = ReadCache(max_entries=128)
        self.catalog_cache = ReadCache(max_entries=2)
        self.stop = Event()
        self.thread = None

    def selected(self, recipe_id):
        try:
            row = declared_recipe(recipe_id)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        route = publication_route(self.config, row)
        try:
            profile = self.runner.executor.resolve_profile(route, "cli.generation")
            selected = binding(self.config, profile, row)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return route, profile, selected

    def task(self, selected):
        with self.store.unit_of_work(read_only=True):
            return self.store.db.execute(
                """SELECT id,revision,status,current_attempt_id,stop_reason,updated_at FROM tasks
                WHERE project_id='default' AND scope=%s AND source_id=%s""",
                (SCOPE, selected["target"]),
            ).fetchone()

    def publish(self, profile, selected):
        target = selected["target"]
        with target_lock(self.store, target):
            previous = self.task(selected)
            if previous is not None:
                if previous["status"] in {"FAILED", "EXPIRED", "CANCELLED"}:
                    self.store.request_retry(previous["id"], expected_revision=previous["revision"],
                                             project="default", actor="generation-publisher",
                                             key=f'{target}:{previous["revision"]}')
                return
            invocation = {"recipe_id": selected["recipe_id"], "generation_release": selected}
            with BusinessQueue(self.store).reserve("task:" + SCOPE, target,
                        queue_wait_seconds=profile.budget("queue_wait_seconds", None)):
                self.runner.accept_object_task(SCOPE, target, "generation.freeze", invocation, profile, {})

    def _publish_versions(self):
        for recipe_id in self.config.generation_publication["recipes"]:
            if self.stop.is_set():
                return
            try:
                _, profile, selected = self.selected(recipe_id)
                self.publish(profile, selected)
                # Serialize new native preparations on the same controller. Surviving tasks keep their IDs.
                while not self.stop.is_set():
                    row = self.task(selected)
                    if row and row["status"] in {"SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED", "RECOVERY_REQUIRED"}:
                        break
                    self.stop.wait(2)
            except ControllerTermLost:
                return
            except Exception as error:
                error_type = type(error).__name__
                logging.getLogger(__name__).error("Could not publish generation recipe %s (%s)", recipe_id, error_type)
                if self.stop.is_set():
                    return
                # Separate durable admission errors from a worker's terminal result.
                # A succeeding publication always takes precedence after a controller restart.
                try:
                    _, _, failed = self.selected(recipe_id)
                    reason = ("登记的源数据或权重与固定对象版本不匹配" if isinstance(error, (KeyError, ValueError))
                              else "发布队列未能接收准备任务")
                    self.service.records.write(self.service.root / "release-errors" / (failed["target"] + ".json"),
                                               {"reason": reason, "error_type": error_type})
                except ControllerTermLost:
                    return
                except HTTPException:
                    pass  # A missing route/version is already visible in selected().
                except Exception as record_error:
                    # Losing the diagnostic write must not strand later recipes.
                    logging.getLogger(__name__).error("Could not record publication failure for %s (%s)",
                                                      recipe_id, type(record_error).__name__)

    def start(self):
        self.stop.clear()
        self.thread = Thread(target=self._publish_versions, name="generation-release-publisher", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=20)

    def resolve(self, recipe_id, *, admission=True):
        route, profile, selected = self.selected(recipe_id)
        task = self.task(selected)
        if not task:
            failure = self.service.root / "release-errors" / (selected["target"] + ".json")
            if self.service.records.exists(failure):
                record = self.service.records.read(failure)
                raise HTTPException(409, f"配方版本准备失败：{record['reason']}（{record['error_type']}）")
        if not task or task["status"] in {"QUEUED", "STARTING", "RUNNING", "FINALIZING"}:
            raise PreparingRelease(selected["version"])
        if task["status"] != "SUCCEEDED":
            reason = task["stop_reason"] or task["status"]
            if task["current_attempt_id"]:
                failed = self.store.get(task["current_attempt_id"])
                error = str(failed.get("last_error") or "")
                if "mount" in error and "read-only file system" in error:
                    reason = "只读输入挂载失败"
                elif "digest" in error or "checksum" in error:
                    reason = "固定输入内容与登记摘要不匹配"
                elif failed.get("started_at") is None:
                    reason = "工作容器启动前失败，请核对输入初始化和挂载"
                elif failed["state"] == "failed":
                    reason = "原生依赖检查未完成"
            raise HTTPException(409, "配方版本准备失败：" + str(reason))
        attempt = self.store.get(task["current_attempt_id"])
        handle = RemoteHandle(self.runner, attempt)
        handle.assert_current(require_completed=True)
        expected = {"recipe_id": recipe_id, "generation_release": selected}
        envelope = attempt["envelope"]
        if (attempt["scope"] != SCOPE or envelope["handler"] != "generation.freeze"
                or envelope["payload"]["invocation"] != expected or envelope["profile_sha256"] != profile.sha256
                or envelope["image_digest"] != profile.image):
            raise HTTPException(409, "原生依赖核验来自不同的配方发布版本")

        def load():
            with self.runner.verify(handle, attempt) as checked:
                return deepcopy(checked.result)

        result = self.results.get((attempt["attempt_id"], attempt["result_sha256"]), load)
        release = result.get("generation_release", {})
        if (release != {**selected, "seal_sha256": result.get("stage", {}).get("seal_sha256"),
                        "execution_sha256": artifact_digest(result["recipe"]["execution"])}
                or result["recipe"].get("dependencies_ready") is not True):
            raise HTTPException(409, result["recipe"].get("dependency_reason") or "发布版本的原生依赖核验未通过")
        self.check_input(selected, release, admission=admission)
        recipe = self.service.bind_result(recipe_id, route, profile, result, attempt)
        recipe["cluster"]["generation_release"] = release
        return recipe

    def check_input(self, selected, release, *, admission):
        # A failed full check must also be visible on other catalog replicas. A new
        # release has its own marker. A repaired tree must pass a full check again.
        records = self.service.records
        marker = self.service.root / "release-input-health" / (selected["target"] + ".json")
        invalid = {"seal_sha256": release["seal_sha256"], "failed": True}
        known_bad = records.exists(marker) and records.read(marker) == invalid
        try:
            with pin(Path(CACHE_MOUNT) / selected["key"], release, verify=admission or known_bad):
                pass
        except (OSError, ValueError) as error:
            if admission and not known_bad:
                records.write(marker, invalid)
            raise HTTPException(409, "配方版本的已验输入缺失或已损坏，须重新准备") from error
        if admission and known_bad:
            records.write(marker, {**invalid, "failed": False})

    def _observed_catalog(self):
        def load():
            return self._catalog(), datetime.now(timezone.utc).isoformat()

        # Both views share the same observation and timestamp. An unchanged
        # response or a poll from the index must not extend the observation.
        return self.catalog_cache.get(int(monotonic() // 60), load)

    def catalog(self):
        catalog, _ = self._observed_catalog()
        return deepcopy(catalog)

    def _catalog(self):
        from .cluster_catalog import _catalog
        rows = []
        for declared, _ in recipe_definitions():
            recipe_id = declared["id"]
            version = self.config.generation_publication["recipes"].get(recipe_id)
            state = "unpublished"
            if version is None:
                reason = "此配方版本尚未发布"
            else:
                try:
                    recipe = self.resolve(recipe_id, admission=False)
                    rows.append({**recipe, "prepared_version": version, "preparation_state": "ready",
                                 "recipe_target": recipe["cluster"]["generation_release"]["target"]})
                    continue
                except HTTPException as error:
                    reason = str(error.detail)
                    state = "preparing" if isinstance(error, PreparingRelease) else "failed"
                except (OSError, ValueError, KeyError, AttemptFenced) as error:
                    logging.getLogger(__name__).warning("Generation evidence unavailable for %s (%s)",
                                                        recipe_id, type(error).__name__)
                    reason = "此配方的准备证据暂不可读"
                    state = "evidence_unavailable"
            rows.append({**declared, "available": False, "dependencies_ready": False, "reason": reason,
                         "dependency_reason": reason, "validation_status": "unavailable", "prepared_version": version,
                         "preparation_state": state})
        return _catalog(rows, published=True)

    def snapshot(self, known_revision):
        from local_platform.generation.catalog_snapshot import public_catalog
        catalog, checked_at = self._observed_catalog()
        value = public_catalog(catalog)
        revision = digest(value["items"])
        ready = sum(1 for row in value["items"] if row.get("dependencies_ready"))
        preparing = any(row.get("preparation_state") == "preparing" for row in value["items"])
        status = {"state": "ready", "stale": False, "refreshing": preparing, "declared_only": False,
                  "checked_recipe_count": ready, "checked_at": checked_at,
                  "error": None, "verification_scope": "PUBLISHED_INPUT_VERSION"}
        return {**({"unchanged": True} if revision == known_revision else value),
                "catalog_status": status, "catalog_revision": revision}
