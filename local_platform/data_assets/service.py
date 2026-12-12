"""Metadata registration and lineage, with optional server-owned file bindings."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import contextmanager, nullcontext
import json
import uuid

from fastapi import HTTPException

from .models import ArchiveVersion, DeriveVersion, Reference, RegisterAsset
from .registry import OfficialSourceRegistry, canonical, digest
from .repository import Repository


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(prefix):
    return prefix + "-" + uuid.uuid4().hex


class BindingUnavailable(HTTPException):
    """An admission refusal with a fresh observation for one bound version."""

    def __init__(self, table, version_id, detail):
        super().__init__(409, detail)
        self.table = table
        self.version_id = version_id


class DataAssetService:
    def __init__(self, directory, *, registry=None):
        self.registry = registry if registry is not None else OfficialSourceRegistry()
        self.repository = Repository(directory)
        self.dataset_assets = None
        self.acquisitions = None
        self.rollouts = None

    def _guard(self):
        return self.dataset_assets.lock if self.dataset_assets is not None else nullcontext()

    def _refresh_managed(self, db, **selection):
        if self.rollouts is not None:
            self.rollouts.refresh(db, **selection)
        else:
            db.execute("UPDATE rollout_bindings SET current_state=?", (canonical({
                "availability":"UNKNOWN", "integrity":"NOT_CHECKED", "readability":"NOT_CHECKED",
                "task_result":"NOT_CHECKED", "errors":["模型 rollout 存储服务尚未连接"]}),))
        if self.acquisitions is not None:
            self.acquisitions.refresh(db, **selection)
        else:
            db.execute("UPDATE official_bindings SET current_state=?", (canonical({
                "availability":"UNKNOWN", "integrity":"NOT_CHECKED", "readability":"NOT_CHECKED",
                "task_result":"NOT_CHECKED", "errors":["官方原文件存储服务尚未连接"]}),))
        if self.dataset_assets is not None:
            self.dataset_assets.refresh(db, **selection)
        else:
            # Reopening metadata without its storage resolver cannot preserve a
            # previous process's claim that files are still available now.
            state = {"availability": "UNKNOWN", "current_availability": "UNKNOWN",
                     "integrity": "NOT_CHECKED", "readability": "NOT_CHECKED", "observed_at": now(),
                     "file_count": 0, "errors": ["托管存储服务尚未连接"]}
            db.execute("UPDATE managed_bindings SET current_state=?", (canonical(state),))

    @contextmanager
    def _transaction(self):
        # The generation lock serializes dataset deletion with new consumers.
        # Always take it before the metadata lock, including registration.
        with self._guard():
            with self.repository.transaction() as db:
                yield db

    @contextmanager
    def _admission_transaction(self):
        blocked = None
        with self._transaction() as db:
            # Retain the domain writer lock while undoing the refused operation.
            db.execute("SAVEPOINT asset_admission")
            try:
                yield db
            except BindingUnavailable as exc:
                state = db.execute(f"SELECT current_state FROM {exc.table} WHERE version_id=?",
                                   (exc.version_id,)).fetchone()[0]
                db.execute("ROLLBACK TO SAVEPOINT asset_admission")
                db.execute(f"UPDATE {exc.table} SET current_state=? WHERE version_id=?", (state, exc.version_id))
                blocked = exc
        if blocked is not None:
            raise blocked

    @contextmanager
    def _read(self):
        # A GET reads the last recorded check, never repairs storage or takes
        # the generation lock. Mutating admission still uses _transaction.
        with self.repository.lock:
            yield self.repository.db

    def close(self):
        self.repository.close()

    def sources(self):
        return self.registry.list()

    @staticmethod
    def _version(db, version_id):
        row = db.execute("SELECT * FROM versions WHERE id=?", (version_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "数据资产版本不存在")
        try:
            descriptor = json.loads(row["descriptor"])
            if digest(descriptor) != row["descriptor_sha256"]:
                raise ValueError("Version descriptor checksum differs")
        except (ValueError, TypeError, RecursionError) as exc:
            raise HTTPException(409, "数据资产版本描述与冻结摘要不一致，不能读取或派生") from exc
        result = {"id": row["id"], "asset_id": row["asset_id"], "version": row["version"],
            "created_at": row["created_at"], "descriptor_sha256": row["descriptor_sha256"],
            "descriptor": descriptor, "archived": bool(row["archived"]),
            "availability": "REGISTERED", "integrity": "NOT_CHECKED", "readability": "NOT_CHECKED",
            "task_result": "NOT_CHECKED", "notice": "仅登记元数据；尚未获取、核验文件、回放或验证训练兼容性。"}
        binding = db.execute("SELECT * FROM managed_bindings WHERE version_id=?", (version_id,)).fetchone()
        if binding:
            state = json.loads(binding["current_state"])
            result.update(state)
            result["managed_binding"] = {"dataset_id": binding["dataset_id"],
                "manifest_sha256": binding["manifest_sha256"], "storage_kind": "PUBLISHED_DATASET"}
            check = db.execute("SELECT report FROM managed_checks WHERE version_id=? ORDER BY id DESC LIMIT 1",
                               (version_id,)).fetchone()
            result["last_integrity_check"] = json.loads(check[0]) if check else None
            result["notice"] = "托管文件状态来自本次读取；历史检查单独保留。文件可读不代表重新完成原生回放或训练兼容验证。"
        official = db.execute("SELECT * FROM official_bindings WHERE version_id=?", (version_id,)).fetchone()
        if official:
            result.update(json.loads(official["current_state"]))
            result.pop("fingerprint", None)
            result["official_binding"] = {"operation_id":official["operation_id"],
                "file_name":official["file_name"], "storage_kind":"OFFICIAL_ORIGINAL"}
            report = db.execute("SELECT report FROM official_checks WHERE version_id=? ORDER BY id DESC LIMIT 1", (version_id,)).fetchone()
            result["last_official_check"] = json.loads(report[0]) if report else None
            if result["last_official_check"]:
                result["last_official_check"].pop("fingerprint", None)
            result["notice"] = "固定官方原文件已独立绑定；来源与格式检查不代表本次原生回放、任务成功或训练兼容。"
        rollout = db.execute("SELECT * FROM rollout_bindings WHERE version_id=?", (version_id,)).fetchone()
        if rollout:
            result.update(json.loads(rollout["current_state"]))
            result["rollout_binding"] = {"dataset_id":rollout["dataset_id"], "storage_kind":"MODEL_ROLLOUT",
                "report":json.loads(rollout["report"])}
            check = db.execute("SELECT report FROM rollout_checks WHERE version_id=? ORDER BY id DESC LIMIT 1", (version_id,)).fetchone()
            result["last_rollout_check"] = json.loads(check[0]) if check else None
            result["notice"] = "独立模型 rollout：原生 outcome 与文件检查分别记录；不是旧成功示范格式，也未授予训练兼容性。"
        return result

    @classmethod
    def _asset(cls, db, asset_id, *, detailed=True):
        row = db.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "数据资产不存在")
        versions = [cls._version(db, value[0]) for value in db.execute(
            "SELECT id FROM versions WHERE asset_id=? ORDER BY version DESC" + ("" if detailed else " LIMIT 1"), (asset_id,))]
        result = dict(row)
        result.update(version_count=db.execute("SELECT COUNT(*) FROM versions WHERE asset_id=?", (asset_id,)).fetchone()[0], latest_version=versions[0])
        if detailed:
            result["versions"] = versions
        return result

    def asset(self, asset_id):
        with self._read() as db:
            return self._present_asset(db, self._asset(db, asset_id))

    def version(self, version_id):
        with self._read() as db:
            return self._present_version(db, self._version(db, version_id))

    def _present_version(self, db, version, resolver=None, *, parents=True):
        from local_platform.data_assets.relations import DataAssetRelations
        result = (resolver or DataAssetRelations(self, db)).present(version, parents=parents)
        if any(key in result for key in ("managed_binding", "official_binding", "rollout_binding")):
            result["verification_scope"] = "LAST_RECORDED_CHECK"
            result["last_checked_at"] = result.get("observed_at") or next((
                report.get("checked_at") or report.get("observed_at") for key in
                ("last_integrity_check", "last_official_check", "last_rollout_check")
                if (report := result.get(key))), None)
            result["current_availability"] = "UNKNOWN"
            result["notice"] = "显示上次检查结果及时间；本次查询未重新检查文件。执行、发布和导出另行校验。"
        return result

    def _present_asset(self, db, asset, resolver=None):
        from local_platform.data_assets.relations import DataAssetRelations
        resolver = resolver or DataAssetRelations(self, db)
        asset = dict(asset)
        if "versions" in asset:
            asset["versions"] = [self._present_version(db, version, resolver) for version in asset["versions"]]
            asset["latest_version"] = asset["versions"][0]
        else:
            asset["latest_version"] = self._present_version(db, asset["latest_version"], resolver)
        return asset

    def list_assets(self, *, query="", benchmark_id="", publication_kind="", page=1, page_size=20):
        if (type(page) is not int or type(page_size) is not int or page < 1 or not 1 <= page_size <= 100
                or len(query) > 200 or len(benchmark_id) > 100
                or publication_kind not in {"", "OFFICIAL_RELEASE", "CUSTOM_SOURCE", "PLATFORM_DERIVED"}):
            raise HTTPException(422, "无效分页或筛选条件")
        clauses, values = [], []
        if query.strip():
            clauses.append("instr(lower(a.name || ' ' || a.description || ' ' || v.descriptor),lower(?))>0")
            values.append(query.strip())
        if publication_kind:
            clauses.append("v.publication_kind=?")
            values.append(publication_kind)
        if benchmark_id:
            # The frozen column is authoritative; descriptors are never re-resolved here.
            clauses.append("v.benchmark_id=?")
            values.append(benchmark_id)
        source = " FROM assets a JOIN versions v ON v.asset_id=a.id AND v.version=(SELECT MAX(version) FROM versions WHERE asset_id=a.id)"
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._read() as db:
            from local_platform.data_assets.relations import DataAssetRelations
            resolver = DataAssetRelations(self, db)
            total = db.execute("SELECT COUNT(*)" + source + where, values).fetchone()[0]
            offset = (page - 1) * page_size
            items = []
            if offset < total:
                ids = db.execute("SELECT a.id" + source + where + " ORDER BY a.created_at DESC,a.id DESC LIMIT ? OFFSET ?",
                                 (*values, page_size, offset)).fetchall()
                items = [self._present_asset(db, self._asset(db, row[0], detailed=False), resolver) for row in ids]
        return {"items": items, "total": total, "page": page, "page_size": page_size,
                "pages": (total + page_size - 1) // page_size}

    @staticmethod
    def _idempotent(db, operation, key, request):
        if key is None:
            return None
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        row = db.execute("SELECT * FROM idempotency WHERE operation=? AND key=?", (operation, key)).fetchone()
        if row:
            if row["request_sha256"] != digest(request):
                raise HTTPException(409, "同一幂等键不能用于不同请求")
            return json.loads(row["response_json"])
        return None

    @staticmethod
    def _remember(db, operation, key, request, response):
        if key is not None:
            db.execute("INSERT INTO idempotency VALUES (?,?,?,?)", (operation, key, digest(request), canonical(response)))

    def _reserve_split(self, db, families, split):
        if self.dataset_assets is not None:
            return self.dataset_assets.reserve_asset_split(db, families, split)
        existing = {row[0] for family in families for row in db.execute(
            "SELECT split FROM family_splits WHERE family_id=?", (family,))}
        if len(existing) > 1 or (split is not None and existing - {split}):
            raise HTTPException(409, "同一来源家族或其派生版本不能跨 TRAIN/DEV/TEST 划分")
        effective = split or next(iter(existing), None)
        if effective is not None:
            for family in families:
                db.execute("INSERT INTO family_splits VALUES (?,?) ON CONFLICT DO NOTHING", (family, effective))
        return effective

    @staticmethod
    def _insert_version(db, asset_id, version_id, version_number, descriptor):
        payload = canonical(descriptor)
        if len(payload.encode()) > 512 * 1024:
            raise HTTPException(422, "版本描述超过 512 KiB")
        db.execute("INSERT INTO versions (id,asset_id,version,created_at,descriptor,descriptor_sha256,benchmark_id,publication_kind) VALUES (?,?,?,?,?,?,?,?)",
            (version_id, asset_id, version_number, now(), payload, digest(descriptor),
             descriptor["scope"]["benchmark_id"], descriptor["publication"]["kind"]))
        for parent in descriptor["process"]["parent_version_ids"]:
            db.execute("INSERT INTO parents VALUES (?,?)", (version_id, parent))

    def register(self, request, key=None):
        spec = RegisterAsset.model_validate(request).model_dump()
        with self._transaction() as db:
            previous = self._idempotent(db, "register", key, spec)
            if previous is not None:
                return self._present_asset(db, previous)
            source_id = spec["official_source_id"]
            if source_id:
                source = self.registry.get(source_id)
                if source is None:
                    raise HTTPException(422, "官方来源未在可信登记目录中")
                existing = db.execute("SELECT version_id FROM official_registrations WHERE source_id=?", (source_id,)).fetchone()
                if existing:
                    raise HTTPException(409, "官方来源已登记，请使用现有版本：" + existing[0])
                publication = {"kind": "OFFICIAL_RELEASE", "official_source_id": source_id,
                    "publisher": source["publisher"], "source_url": source["source_url"],
                    "release_revision": source["release_revision"], "claimed_official": False,
                    "evidence": source["evidence"]}
            else:
                source = spec["custom_source"]
                publication = {"kind": "CUSTOM_SOURCE", "official_source_id": None,
                    "publisher": source["publisher"], "source_url": source["source_url"],
                    "release_revision": source["release_revision"], "claimed_official": source["claimed_official"],
                    "evidence": {"kind": "USER_DECLARATION", "official_claim_verified": False}}
            declared_split = source.get("declared_split")
            if spec["split"] is not None and declared_split is not None and spec["split"] != declared_split:
                raise HTTPException(409, "平台使用划分不能改变已声明的原始数据划分")
            asset_id, version_id = identifier("data-asset"), identifier("data-version")
            families = sorted({"file-sha256-" + file["sha256"] for file in source["files"] if file.get("sha256")})
            if not families:
                families = ["registered-origin-" + version_id]
            split = self._reserve_split(db, families, spec["split"] or declared_split)
            descriptor = {"schema_version": "data-asset-version.v1",
                "scope": {"kind": "OFFICIAL_BENCHMARK" if source_id else "CUSTOM",
                    "benchmark_id": source["benchmark_id"], "task_ids": source["task_ids"],
                    "robot_ids": source["robot_ids"], "control_modes": source["control_modes"]},
                "publication": publication,
                "process": {"kind": "DIRECT_IMPORT", "method_id": "", "parameters": {}, "parent_version_ids": []},
                "usage": {"declared_purposes": source.get("declared_purposes", []),
                    "platform_purposes": spec["purposes"], "declared_split": declared_split, "platform_split": split},
                "files": source["files"], "lineage": {"family_ids": families, "assurance": "REGISTRATION_ONLY"}}
            db.execute("INSERT INTO assets VALUES (?,?,?,?)", (asset_id, spec["name"], spec["description"], now()))
            self._insert_version(db, asset_id, version_id, 1, descriptor)
            if source_id:
                db.execute("INSERT INTO official_registrations VALUES (?,?)", (source_id, version_id))
            result = self._asset(db, asset_id)
            self._remember(db, "register", key, spec, result)
            return self._present_asset(db, result)

    def derive(self, asset_id, request, key=None):
        spec = DeriveVersion.model_validate(request).model_dump()
        operation = "derive:" + asset_id
        with self._admission_transaction() as db:
            previous = self._idempotent(db, operation, key, spec)
            if previous is not None:
                return self._present_version(db, previous)
            self._asset(db, asset_id, detailed=False)
            if self.dataset_assets is not None:
                for parent_id in spec["parent_version_ids"]:
                    self.dataset_assets.require_available(db, parent_id)
            if self.rollouts is not None:
                for parent_id in spec["parent_version_ids"]:
                    self.rollouts.require_available(db, parent_id)
            parents = [self._version(db, parent_id) for parent_id in spec["parent_version_ids"]]
            if self.acquisitions is not None:
                for parent_id in spec["parent_version_ids"]:
                    self.acquisitions.require_available(db, parent_id)
            if any(parent["archived"] for parent in parents):
                raise HTTPException(409, "不能从已归档版本登记派生版本")
            descriptors = [parent["descriptor"] for parent in parents]
            families = sorted({family for item in descriptors for family in item["lineage"]["family_ids"]})
            split = self._reserve_split(db, families, spec["split"])
            scopes = [item["scope"] for item in descriptors]
            # No registered transformation is yet execution-verified. Keep the
            # official parent identity, without claiming this output obeys the
            # benchmark's official generation or task semantics.
            benchmarks = {item["benchmark_id"] for item in scopes}
            scope = {"kind": "CUSTOM", "benchmark_id": next(iter(benchmarks)) if len(benchmarks) == 1 else None,
                **{field: sorted({value for item in scopes for value in item[field]})
                   for field in ("task_ids", "robot_ids", "control_modes")}}
            descriptor = {"schema_version": "data-asset-version.v1", "scope": scope,
                "publication": {"kind": "PLATFORM_DERIVED", "official_source_id": None,
                    "publisher": "platform", "source_url": None, "release_revision": None,
                    "claimed_official": False, "evidence": {"kind": "REGISTERED_PARENT_RELATION"}},
                "process": {"kind": spec["process_kind"], "method_id": spec["method_id"],
                    "parameters": spec["parameters"], "parent_version_ids": spec["parent_version_ids"]},
                "usage": {"declared_purposes": [], "platform_purposes": spec["purposes"],
                    "declared_split": None, "platform_split": split}, "files": [],
                "lineage": {"family_ids": families, "assurance": "REGISTRATION_ONLY"}}
            version_id = identifier("data-version")
            number = db.execute("SELECT MAX(version)+1 FROM versions WHERE asset_id=?", (asset_id,)).fetchone()[0]
            self._insert_version(db, asset_id, version_id, number, descriptor)
            result = self._version(db, version_id)
            self._remember(db, operation, key, spec, result)
            return self._present_version(db, result)

    def _references(self, db, version_id):
        children = [{"kind": "DERIVED_VERSION", "id": row[0]} for row in db.execute(
            "SELECT p.child_id FROM parents p JOIN versions v ON v.id=p.child_id WHERE p.parent_id=? AND v.archived=0 ORDER BY p.child_id", (version_id,))]
        external = [{"kind": row[0], "id": row[1]} for row in db.execute(
            "SELECT owner_kind,owner_id FROM external_references WHERE version_id=? ORDER BY owner_kind,owner_id", (version_id,))]
        from local_platform.data_assets.relations import DataAssetRelations
        known = {item["id"] for item in children}
        children.extend({"kind": "DERIVED_VERSION", "id": child}
                        for child in DataAssetRelations(self, db).children(version_id) if child not in known)
        return children + external

    def references(self, version_id):
        with self._read() as db:
            self._version(db, version_id)
            return {"version_id": version_id, "items": self._references(db, version_id)}

    def add_reference(self, version_id, request):
        spec = Reference.model_validate(request).model_dump()
        with self._admission_transaction() as db:
            if self.rollouts is not None:
                self.rollouts.require_available(db, version_id)
            if self.acquisitions is not None:
                self.acquisitions.require_available(db, version_id)
            if self.dataset_assets is not None:
                self.dataset_assets.require_available(db, version_id)
            if self._version(db, version_id)["archived"]:
                raise HTTPException(409, "不能引用已归档版本")
            db.execute("INSERT INTO external_references VALUES (?,?,?) ON CONFLICT DO NOTHING",
                       (version_id, spec["owner_kind"], spec["owner_id"]))
            return {"version_id": version_id, "items": self._references(db, version_id)}

    def remove_reference(self, version_id, request):
        spec = Reference.model_validate(request).model_dump()
        with self._transaction() as db:
            self._version(db, version_id)
            db.execute("DELETE FROM external_references WHERE version_id=? AND owner_kind=? AND owner_id=?",
                       (version_id, spec["owner_kind"], spec["owner_id"]))
            return {"version_id": version_id, "items": self._references(db, version_id)}

    def archive(self, version_id, request):
        spec = ArchiveVersion.model_validate(request).model_dump()
        with self._admission_transaction() as db:
            self._refresh_managed(db, version_id=version_id)
            version = self._version(db, version_id)
            if self.rollouts is not None:
                self.rollouts.require_idle(version_id)
                if not spec["archived"]:
                    self.rollouts.require_available(db, version_id)
            if spec["archived"] and self._references(db, version_id):
                raise HTTPException(409, "该版本仍被派生版本或外部操作引用")
            if not spec["archived"]:
                if self.acquisitions is not None:
                    self.acquisitions.require_available(db, version_id)
                from local_platform.data_assets.relations import DataAssetRelations
                parents = set(version["descriptor"]["process"]["parent_version_ids"])
                parents.update(item["version_id"] for item in DataAssetRelations(self, db).parents(version)
                               if item.get("identity_verified"))
                if any(self._version(db, parent)["archived"] for parent in parents):
                    raise HTTPException(409, "请先恢复父版本")
                if self.dataset_assets is not None:
                    self.dataset_assets.require_available(db, version_id)
            db.execute("UPDATE versions SET archived=? WHERE id=?", (int(spec["archived"]), version_id))
            return self._present_version(db, self._version(db, version_id))
