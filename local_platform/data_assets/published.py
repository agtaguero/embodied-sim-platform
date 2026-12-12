"""Verified, immutable links from published generation datasets to data assets.

Storage locations stay owned by GenerationService. A link freezes an ID and a
manifest digest, never accepts a client path, and never rewrites old manifests.
The generation source-family ledger is authoritative for both modules.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import zipfile

from fastapi import HTTPException

from local_platform.data_assets.models import PublishedDataset
from local_platform.data_assets.registry import canonical
from local_platform.data_assets.service import BindingUnavailable, identifier, now
from local_platform.data_assets.manifest import read_manifest
from local_platform.execution_errors import AdmissionPaused, QueueFull, UploadTooLarge, VersionReadUnavailable
from local_platform.native.content import safe_path


class _InspectionRequired(ValueError):
    """The current cluster inspector has no applicable receipt for this binding."""


class _RejectedInspection(ValueError):
    """A completed worker inspection rejected the named dataset."""

    def __init__(self, availability, receipt):
        super().__init__("托管文件缺失" if availability == "MISSING" else "托管文件、摘要、格式或来源家族不一致")
        self.availability = availability
        self.receipt = receipt


class PublishedDatasetAssets:
    def __init__(self, data_assets, generation, resources=None):
        self.data_assets, self.generation, self.resources = data_assets, generation, resources
        self.lock = generation.lock
        self.active_checks = {}
        self.compositions = None
        data_assets.dataset_assets = self
        generation.dataset_assets = self

    def start(self):
        # Reconciliation writes the shared lineage ledger. App construction is
        # not ownership: a second control plane must fail before this can run.
        self.generation.manager.compute_lock.assert_owner()
        with self.lock, self.data_assets.repository.lock:
            self._ledger(self.data_assets.repository.db)

    def _ledger(self, db):
        additions = dict(db.execute("SELECT family_id,split FROM family_splits"))
        merged = self.generation._merge_families(additions)
        if merged != self.generation._families():
            self.generation.records.write(self.generation.root / "source-families.json", merged)
        return merged

    def reserve_families(self, families):
        with self.lock, self.data_assets.repository.lock:
            self._ledger(self.data_assets.repository.db)
            if any(not isinstance(family, str) or not family or split not in {"TRAIN", "DEV", "TEST"}
                   for family, split in families.items()):
                raise HTTPException(422, "来源家族或数据划分无效")
            merged = self.generation._merge_families(families)
            if merged != self.generation._families():
                self.generation.records.write(self.generation.root / "source-families.json", merged)

    def reserve_asset_split(self, db, families, split):
        ledger = self._ledger(db)
        existing = {ledger[family] for family in families if family in ledger}
        if len(existing) > 1 or (split is not None and existing - {split}):
            raise HTTPException(409, "同一来源家族或其派生版本不能跨 TRAIN/DEV/TEST 划分")
        effective = split or next(iter(existing), None)
        if effective is not None:
            self.reserve_families(dict.fromkeys(families, effective))
        return effective

    @contextmanager
    def _checking(self, dataset_id):
        with self.lock:
            self.active_checks[dataset_id] = self.active_checks.get(dataset_id, 0) + 1
        try:
            yield
        finally:
            with self.lock:
                self.active_checks[dataset_id] -= 1
                if not self.active_checks[dataset_id]:
                    del self.active_checks[dataset_id]

    @contextmanager
    def _bound_read(self, version_id):
        with self.lock, self.data_assets.repository.lock:
            db = self.data_assets.repository.db
            version = self.data_assets._version(db, version_id)
            row = db.execute("SELECT * FROM managed_bindings WHERE version_id=?", (version_id,)).fetchone()
            if row is None:
                raise HTTPException(409, "该版本没有托管文件绑定")
            lease = self._checking(row["dataset_id"])
            lease.__enter__()
        try:
            yield version, row
        finally:
            lease.__exit__(None, None, None)

    def _inspect(self, dataset_id, manifest_sha256):
        from .dataset_inspection import inspect_dataset
        return inspect_dataset(self.generation.dataset_directory(dataset_id), dataset_id, manifest_sha256)

    def _cluster(self):
        return getattr(self.generation.manager, 'cluster_execution', None)

    def _verify_inspected_files(self, dataset_id, manifest_sha256, inspection):
        from local_platform.cluster_execution.artifacts import file_identity, ordinary
        manifest, files, _metadata, _families = inspection
        directory = self.generation.dataset_directory(dataset_id)
        if manifest['id'] != dataset_id or manifest['sha256'] != manifest_sha256 or read_manifest(directory) != manifest:
            raise ValueError('Dataset manifest changed after inspection')
        names = set()
        for entry in files:
            if entry['path'] in names or file_identity(ordinary(directory, entry['path'])) != {
                    key: entry[key] for key in ('size_bytes', 'sha256')}:
                raise ValueError('Dataset bytes changed after inspection')
            names.add(entry['path'])

    def validation_inspection(self, dataset_id, manifest_sha256, registration_id):
        with self.data_assets.repository.lock:
            row = self.data_assets.repository.db.execute(
                "SELECT manifest_sha256,current_state FROM managed_bindings WHERE dataset_id=?", (dataset_id,)
            ).fetchone()
        if row and row["manifest_sha256"] != manifest_sha256:
            raise ValueError("Published dataset is bound to a different manifest")
        receipt = json.loads(row["current_state"]).get("remote_inspection") if row else None
        if receipt is not None:
            from local_platform.execution_errors import AttemptFenced
            try:
                return self._sealed_inspection(dataset_id, manifest_sha256, receipt), receipt
            except VersionReadUnavailable:
                raise
            except (FileNotFoundError, ValueError, KeyError, AttemptFenced) as error:
                import logging
                logging.getLogger(__name__).info("Replacing unusable inspection for %s (%s)",
                                                 dataset_id, type(error).__name__)
        return self._remote_inspect(dataset_id, manifest_sha256, run_id=registration_id)

    def _remote_inspect(self, dataset_id, manifest_sha256, *, run_id=None):
        from local_platform.worker_resources import cpu_lease
        from local_platform.cluster_execution.runner import stage_tree
        from .dataset_inspection import code_identity
        with self.data_assets.repository.lock:
            if self.data_assets.repository.db.in_transaction:
                raise RuntimeError('Remote inspection cannot wait inside a metadata transaction')
        identity = code_identity()
        directory = self.generation.dataset_directory(dataset_id)
        with cpu_lease(self.generation.manager.compute_lock, 'dataset_inspection', run_id or identifier('inspect'),
                       cancel=self.generation.stop) as lease:
            with lease.run('dataset.inspect', {'request': {'directory': {'$input': 'dataset'},
                'dataset_id': dataset_id, 'manifest_sha256': manifest_sha256, 'implementation_sha256': identity},
                'result_path': {'$output': 'inspection.json'}}, inputs=stage_tree(directory, 'dataset'), route='dataset_inspection') as result:
                envelope = result.attempt['envelope']
                receipt = {'attempt_id': result.attempt['attempt_id'], 'result_sha256': result.attempt['result_sha256'],
                    'profile_id': envelope['profile_id'], 'profile_sha256': envelope['profile_sha256'],
                    'image_digest': envelope['image_digest'], 'implementation_sha256': identity}
                return self._read_inspection(result, 'inspection.json', dataset_id, manifest_sha256, receipt), receipt

    def _read_inspection(self, verified, report, dataset_id, manifest_sha256, receipt):
        response = verified.json(report, 32 * 1024**2)
        value = response['result']
        if response.get('ok') is not True or value.get('implementation_sha256') != receipt['implementation_sha256']:
            raise ValueError('Dataset inspection report differs from its frozen implementation')
        if 'failure' in value:
            if (value['failure'] not in ('MISSING', 'CORRUPT') or value.get('dataset_id') != dataset_id
                    or value.get('manifest_sha256') != manifest_sha256):
                raise ValueError('Dataset rejection differs from its binding')
            verified.assert_current()
            raise _RejectedInspection(value['failure'], receipt)
        inspection = tuple(value[key] for key in ('manifest', 'files', 'metadata', 'families'))
        self._verify_inspected_files(dataset_id, manifest_sha256, inspection)
        verified.assert_current()
        return inspection

    def import_inspection_receipt(self, verified, manifest):
        from .dataset_inspection import code_identity

        attempt = verified.attempt
        envelope = attempt['envelope']
        request = envelope['payload']['invocation']['request']
        profile = self._cluster().profile_for('dataset.inspect', route='dataset_inspection')
        identity = code_identity()
        value = verified.result['value']
        if (attempt['scope'] != 'dataset_import' or envelope['handler'] != 'dataset.import_inspected'
                or request.get('operation') != 'import_inspected' or request.get('import_id') != attempt['run_id']
                or request.get('inspection_sha256') != identity or value['manifest'] != manifest
                or (envelope['profile_id'], envelope['profile_sha256'], envelope['image_digest'])
                   != (profile.id, profile.sha256, profile.image)
                or value.get('inspection_sha256') != verified.file_row('data/inspection.json')['sha256']):
            raise ValueError('Imported inspection differs from its frozen work or report')
        verified.assert_current()
        return {'attempt_id': attempt['attempt_id'], 'result_sha256': attempt['result_sha256'],
                'profile_id': profile.id, 'profile_sha256': profile.sha256,
                'image_digest': profile.image, 'implementation_sha256': identity}

    def _sealed_inspection(self, dataset_id, manifest_sha256, receipt):
        from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
        from .dataset_inspection import code_identity
        cluster = self._cluster()
        if not isinstance(receipt, dict):
            raise ValueError('Invalid dataset inspection receipt')
        attempt = cluster.executor.store.get(receipt['attempt_id'])
        if (attempt.get('result_sha256') != receipt['result_sha256'] or
                any(attempt['envelope'].get(key) != receipt[key]
                    for key in ('profile_id', 'profile_sha256', 'image_digest'))):
            raise ValueError('Dataset inspection receipt changed')
        code_field = {'dataset_inspection': 'implementation_sha256', 'dataset_import': 'inspection_sha256'}.get(attempt['scope'])
        if code_field is None:
            raise ValueError('Attempt was not an enrolled dataset inspection')
        request = attempt['envelope']['payload']['invocation']['request']
        if request[code_field] != receipt['implementation_sha256']:
            raise ValueError('Dataset inspection receipt differs from its frozen request')
        profile = cluster.profile_for('dataset.inspect', route='dataset_inspection')
        if (receipt['profile_id'] != profile.id or receipt['profile_sha256'] != profile.sha256
                or receipt['image_digest'] != profile.image or receipt['implementation_sha256'] != code_identity()):
            raise _InspectionRequired('托管检查器或执行配置已变化，请重新核验托管文件')
        runner = RemoteWorkerRunner(cluster)
        handle = RemoteHandle(runner, attempt)
        with runner.verify(handle, attempt) as verified:
            if attempt['scope'] == 'dataset_import':
                manifest = verified.result['value']['manifest']
                if (manifest['id'] != dataset_id or manifest['sha256'] != manifest_sha256
                        or self.import_inspection_receipt(verified, manifest) != receipt):
                    raise ValueError('Inspection belongs to another dataset import')
                report = 'data/inspection.json'
            else:
                report = 'inspection.json'
            return self._read_inspection(verified, report, dataset_id, manifest_sha256, receipt)

    def _state(self, dataset_id, manifest_sha256, expected_files=None, *, receipt=None, metadata_only=False):
        remote = self._cluster() is not None
        try:
            with self._checking(dataset_id):
                if remote:
                    if metadata_only:
                        if receipt is None:
                            raise _InspectionRequired("当前目标镜像尚无托管文件检查，请重新核验托管文件")
                        inspection = self._sealed_inspection(dataset_id, manifest_sha256, receipt)
                    else:
                        inspection, receipt = self._remote_inspect(dataset_id, manifest_sha256)
                    manifest, files, metadata, families = inspection
                else:
                    manifest, files, metadata, families = self._inspect(dataset_id, manifest_sha256)
                if expected_files is not None and files != expected_files:
                    raise ValueError("Managed file inventory changed")
            return ({"availability": "AVAILABLE", "current_availability": "AVAILABLE", "integrity": "PASSED",
                     "readability": "PASSED", "observed_at": now(), "file_count": len(files), "errors": [],
                     **({"remote_inspection": receipt} if receipt is not None else {})},
                    (manifest, files, metadata, families))
        except VersionReadUnavailable:
            raise
        except (QueueFull, AdmissionPaused) as exc:
            reason = "托管核验队列已满" if isinstance(exc, QueueFull) else "集群已暂停接收托管核验"
            raise HTTPException(exc.http_status, reason + "，请稍后重试", headers={"Retry-After": "2"}) from exc
        except UploadTooLarge as exc:
            raise HTTPException(exc.http_status, "托管核验输入超出项目上传限额") from exc
        except _InspectionRequired as exc:
            return ({"availability": "UNKNOWN", "current_availability": "UNKNOWN",
                     "integrity": "NOT_CHECKED", "readability": "NOT_CHECKED", "observed_at": now(),
                     "file_count": 0, "errors": [str(exc)],
                     **({"remote_inspection": receipt} if receipt is not None else {})}, None)
        except (OSError, ValueError, KeyError, TypeError, EOFError, RuntimeError, zipfile.BadZipFile, HTTPException) as exc:
            # The durable queue may have already translated its admission error.
            if isinstance(exc, HTTPException) and exc.status_code in (429, 503):
                headers = {"Retry-After": "2", **(exc.headers or {})}
                raise HTTPException(exc.status_code, exc.detail, headers=headers) from exc
            if isinstance(exc, HTTPException) and exc.status_code == 413:
                raise
            # Fencing an existing receipt invalidates it. A stopped worker
            # attempting a new inspection supplied no verdict about the bytes.
            if isinstance(exc, (InterruptedError, TimeoutError)) or (
                    remote and not metadata_only and isinstance(exc, RuntimeError)):
                raise HTTPException(503, "托管核验未能完成，请稍后重试", headers={"Retry-After": "2"}) from exc
            missing = isinstance(exc, FileNotFoundError) or isinstance(exc, HTTPException) and exc.status_code == 404
            if isinstance(exc, _RejectedInspection):
                receipt = exc.receipt
                missing = exc.availability == "MISSING"
            state = "MISSING" if missing else "CORRUPT"
            # Never expose runtime paths or arbitrary parser messages in business objects.
            return ({"availability": state, "current_availability": state, "integrity": "FAILED",
                     "readability": "FAILED", "observed_at": now(), "file_count": 0,
                     "errors": ["托管文件缺失" if missing else "托管文件、摘要、格式、检查身份或来源家族不一致"],
                     **({"remote_inspection": receipt} if receipt is not None else {})}, None)

    def refresh(self, db, *, version_id=None, asset_id=None):
        clause, args = "", ()
        if version_id is not None:
            clause, args = " WHERE b.version_id=?", (version_id,)
        elif asset_id is not None:
            clause, args = " WHERE v.asset_id=?", (asset_id,)
        rows = db.execute("SELECT b.*,v.descriptor FROM managed_bindings b JOIN versions v ON v.id=b.version_id" + clause,
                          args).fetchall()
        for row in rows:
            state, _ = self._state(row["dataset_id"], row["manifest_sha256"], json.loads(row["descriptor"])["files"],
                                   receipt=json.loads(row["current_state"]).get("remote_inspection"), metadata_only=True)
            db.execute("UPDATE managed_bindings SET current_state=? WHERE version_id=?",
                       (canonical(state), row["version_id"]))

    def require_available(self, db, version_id, _visited=None):
        # Registered-only versions retain their existing registration semantics.
        visited = set() if _visited is None else _visited
        if version_id in visited:
            return
        visited.add(version_id)
        version = self.data_assets._version(db, version_id)
        self.refresh(db, version_id=version_id)
        row = db.execute("SELECT current_state FROM managed_bindings WHERE version_id=?", (version_id,)).fetchone()
        if row is not None:
            state = json.loads(row[0])
            if state["availability"] != "AVAILABLE":
                raise BindingUnavailable("managed_bindings", version_id, "托管数据当前不可用，不能增加消费者或派生版本。" + "；".join(state["errors"]))
        for parent in version["descriptor"]["process"]["parent_version_ids"]:
            self.require_available(db, parent, visited)

    @staticmethod
    def _record_check(db, version_id, state):
        report = dict(state, version_id=version_id, checked_at=state["observed_at"])
        cursor = db.execute("INSERT INTO managed_checks (version_id,checked_at,report) VALUES (?,?,?) RETURNING id",
                            (version_id, report["checked_at"], canonical(report)))
        return dict(report, check_id=cursor.fetchone()[0])

    @staticmethod
    def _resource_refs(value):
        """Copy immutable identity fields only, never host installation paths."""
        if not isinstance(value, dict):
            return {}
        keys = {"id", "kind", "resource_id", "version_id", "content_sha256", "descriptor_sha256", "task_version_id", "task_descriptor_sha256",
                "scene_version_id", "scene_descriptor_sha256", "asset_version_id", "asset_descriptor_sha256",
                "source_family_id", "provider", "adapter_id", "schema_version", "sha256", "method_id",
                "identity_sha256", "adapter_identity_sha256", "snapshot_sha256", "path", "size_bytes"}
        nested = {"instance", "task", "scene", "asset", "instances", "assets", "references", "source_refs", "files"}
        result = {}
        for key, item in value.items():
            if key in keys and (item is None or isinstance(item, (str, int, bool))):
                result[key] = item
            elif key in nested and isinstance(item, dict):
                result[key] = PublishedDatasetAssets._resource_refs(item)
            elif key in nested and isinstance(item, list):
                result[key] = [PublishedDatasetAssets._resource_refs(entry) for entry in item if isinstance(entry, dict)]
        return result

    def ensure_published(self, manifest, *, name=None, receipt=None):
        dataset_id, manifest_sha256 = manifest["id"], manifest["sha256"]
        with self._checking(dataset_id):
            with self.lock, self.data_assets.repository.lock:
                db = self.data_assets.repository.db
                existing = db.execute("SELECT * FROM managed_bindings WHERE dataset_id=?", (dataset_id,)).fetchone()
                if existing and existing["manifest_sha256"] != manifest_sha256:
                    raise HTTPException(409, "数据集 ID 已绑定另一不可变清单")
                expected = (self.data_assets._version(db, existing["version_id"])["descriptor"]["files"]
                            if existing else None)
            state, inspection = self._state(dataset_id, manifest_sha256, expected, receipt=receipt, metadata_only=receipt is not None)
            if inspection is None:
                raise HTTPException(409, state["errors"][0])
            return self._associate_inspection(manifest, state, inspection, name=name)

    def _associate_inspection(self, manifest, state, inspection, *, name=None):
        dataset_id, manifest_sha256 = manifest["id"], manifest["sha256"]
        with self.lock, self.data_assets.repository.transaction() as db:
            existing = db.execute("SELECT * FROM managed_bindings WHERE dataset_id=?", (dataset_id,)).fetchone()
            actual, files, metadata, families = inspection
            if existing and (existing["manifest_sha256"] != manifest_sha256 or
                    self.data_assets._version(db, existing["version_id"])["descriptor"]["files"] != files):
                raise HTTPException(409, "检查期间数据集绑定发生变化")
            self._verify_inspected_files(dataset_id, manifest_sha256, inspection)
            if state.get("remote_inspection"):
                self._sealed_inspection(dataset_id, manifest_sha256, state["remote_inspection"])
            self.reserve_families(families)
            if existing:
                version_id = existing["version_id"]
                db.execute("UPDATE managed_bindings SET current_state=? WHERE version_id=?", (canonical(state), version_id))
                asset_id = db.execute("SELECT asset_id FROM versions WHERE id=?", (version_id,)).fetchone()[0]
            else:
                asset_id, version_id = identifier("data-asset"), identifier("data-version")
                composition = actual.get("composition")
                if composition:
                    if self.compositions is None:
                        raise HTTPException(409, "组合发布服务尚未连接")
                    self.compositions.validate_publication(db, actual)
                    if actual.get("generation_id"):
                        raise HTTPException(409, "数据组合不能冒充原生生成作业")
                generated = bool(actual.get("generation_id"))
                derived = generated or bool(composition)
                parents = [item["version_id"] for item in composition["parents"]] if composition else []
                profiles = [item["profile"] for item in metadata]
                source_refs = {"dataset_id": dataset_id, "manifest_sha256": manifest_sha256,
                               "generation_id": actual.get("generation_id"), "plan_sha256": actual.get("plan_sha256"),
                               "source_dataset_id": actual.get("source_dataset_id"), "parent_dataset_id": actual.get("parent_dataset_id"),
                               "source_archive_sha256": actual.get("source_archive_sha256")}
                if composition:
                    source_refs["composition"] = composition
                resource_refs = self._resource_refs(actual.get("resource_binding") or actual.get("execution", {}).get("resource_binding"))
                descriptor = {"schema_version": "data-asset-version.v1",
                    "scope": {"kind": "CUSTOM", "benchmark_id": actual.get("benchmark_id"),
                              "task_ids": [actual["task_id"]],
                              "robot_ids": sorted({p["robot_id"] for p in profiles if isinstance(p.get("robot_id"), str)}),
                              "control_modes": sorted({p["control_mode"] for p in profiles if isinstance(p.get("control_mode"), str)})},
                    "publication": {"kind": "PLATFORM_DERIVED" if derived else "CUSTOM_SOURCE", "official_source_id": None,
                                    "publisher": "platform" if derived else "import", "source_url": None,
                                    "release_revision": None, "claimed_official": False,
                                    "evidence": {"kind": "VERIFIED_PUBLISHED_DATASET", "official_claim_verified": False}},
                    "process": {"kind": "COMPOSITION" if composition else "GENERATION" if generated else "DIRECT_IMPORT", "method_id": "managed-byte-dedup.v1" if composition else actual.get("recipe_id") or "",
                                "provider": actual.get("provider"),
                                "parameters": {key: actual[key] for key in ("target_episodes", "attempted_candidates", "rejected_candidates") if key in actual},
                                "parent_version_ids": parents, "source_refs": source_refs, "resource_refs": resource_refs},
                    "usage": {"declared_purposes": [], "platform_purposes": [], "declared_split": actual["split"],
                              "platform_split": actual["split"]},
                    "files": files,
                    "lineage": {"family_ids": sorted({family for group in composition["episodes"] for source in group["sources"] for family in source.get("source_family_ids", [source["source_family_id"]])} if composition else {entry["source_family_id"] for entry in actual["episodes"]}),
                                "assurance": "VERIFIED_PUBLISHED_FILES", "episode_sha256": [entry["sha256"] for entry in actual["episodes"]]}}
                # New associations may freeze verified metadata. Existing
                # descriptors above remain byte-for-byte historical records;
                # their equivalent relations are exposed as a read projection.
                from local_platform.data_assets.relations import DataAssetRelations
                resolved = DataAssetRelations(self.data_assets, db).present({"descriptor": descriptor,
                    "managed_binding": {"dataset_id": dataset_id, "manifest_sha256": manifest_sha256}})
                if resolved["resolved_scope"]["status"] == "verified":
                    descriptor["scope"]["benchmark_id"] = resolved["resolved_scope"]["benchmark_id"]
                descriptor["process"]["parent_version_ids"] = sorted(set(parents) | {
                    item["version_id"] for item in resolved["resolved_parent_versions"] if item["status"] == "verified"})
                db.execute("INSERT INTO assets VALUES (?,?,?,?)", (asset_id, name or dataset_id, "已发布数据集的只读托管关联", now()))
                self.data_assets._insert_version(db, asset_id, version_id, 1, descriptor)
                db.execute("INSERT INTO managed_bindings VALUES (?,?,?,?,?)",
                           (version_id, dataset_id, manifest_sha256, now(), canonical(state)))
                self._record_check(db, version_id, state)
            return {"asset_id": asset_id, "version_id": version_id, "dataset_id": dataset_id,
                    "manifest_sha256": manifest_sha256, "status": "LINKED"}

    def bind_existing(self, request):
        spec = PublishedDataset.model_validate(request).model_dump()
        with self.lock:
            actual = self.generation.dataset(spec["dataset_id"])
            if actual["sha256"] != spec["manifest_sha256"]:
                raise HTTPException(409, "数据集清单摘要已变化，请重新读取后关联")
            result = self.ensure_published(actual, name=spec["name"])
            self.generation._record_dataset_binding(actual, {
                "data_asset_binding": result, "data_asset_registration_error": None})
            return self.data_assets.asset(result["asset_id"])

    def check(self, version_id):
        with self._bound_read(version_id) as (version, row):
            state, _ = self._state(row["dataset_id"], row["manifest_sha256"], version["descriptor"]["files"])
            with self.lock, self.data_assets.repository.transaction() as db:
                current = db.execute("SELECT dataset_id,manifest_sha256 FROM managed_bindings WHERE version_id=?", (version_id,)).fetchone()
                if current is None or tuple(current) != (row["dataset_id"], row["manifest_sha256"]):
                    raise HTTPException(409, "检查期间数据集绑定发生变化")
                db.execute("UPDATE managed_bindings SET current_state=? WHERE version_id=?", (canonical(state), version_id))
                return self._record_check(db, version_id, state)

    def read_file(self, version_id, relative):
        with self._bound_read(version_id) as (version, row):
            entry = next((item for item in version["descriptor"]["files"] if item["path"] == relative), None)
            if entry is None:
                raise HTTPException(404, "文件未包含在冻结清单中")
            try:
                directory = self.generation.dataset_directory(row["dataset_id"])
                if read_manifest(directory)["sha256"] != row["manifest_sha256"]:
                    raise ValueError("数据集清单摘要变化")
                payload = safe_path(directory, relative).read_bytes()
                import hashlib
                if len(payload) != entry["size_bytes"] or hashlib.sha256(payload).hexdigest() != entry["sha256"]:
                    raise ValueError("读取期间文件发生变化")
                return payload
            except (OSError, ValueError) as exc:
                raise HTTPException(409, str(exc)) from exc

    def deletion_references(self, dataset_id):
        with self.lock, self.data_assets.repository.lock:
            db = self.data_assets.repository.db
            row = db.execute("SELECT version_id FROM managed_bindings WHERE dataset_id=?", (dataset_id,)).fetchone()
            refs = [] if row is None else [{"kind": "data_asset_" + item["kind"].lower(), "id": item["id"]}
                                          for item in self.data_assets._references(db, row[0])]
            if self.compositions is not None:
                for operation in db.execute("SELECT record FROM composition_operations"):
                    value = json.loads(operation[0])
                    if value['dataset_id'] == dataset_id and value['status'] in {'QUEUED', 'RUNNING', 'PUBLISHING'}:
                        refs.append({'kind': 'active_dataset_composition', 'id': value['id']})
            if self.active_checks.get(dataset_id):
                refs.append({"kind": "active_data_asset_check", "id": dataset_id})
            return refs

    @staticmethod
    def deleted_state():
        return canonical({"availability": "MISSING", "current_availability": "MISSING", "integrity": "FAILED",
                          "readability": "FAILED", "observed_at": now(), "file_count": 0, "errors": ["托管数据集已删除"]})

    def after_deleted(self, dataset_id):
        with self.lock, self.data_assets.repository.transaction() as db:
            db.execute("UPDATE managed_bindings SET current_state=? WHERE dataset_id=?", (self.deleted_state(), dataset_id))

    def release_deleted_references(self, dataset_id):
        # Retired resource synthesis can leave dataset-owned instance pins.
        # Release only this deleted dataset's pins; plan/job history stays protected.
        if self.resources is not None:
            with self.resources.repository.transaction():
                self.resources.repository.unpin("generation_dataset", dataset_id)

    def release_archived_plan_references(self, plan_id):
        if self.resources is not None:
            with self.resources.repository.transaction():
                self.resources.repository.unpin("generation_plan", plan_id)
