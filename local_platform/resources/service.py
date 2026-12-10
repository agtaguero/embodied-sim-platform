"""Immutable resource versions and validated dependency graphs; metadata only."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException

from local_platform.persistence.domain import integrity_errors
from .models import MetadataBundle, ResourceContent
from .repository import ResourceRepository

CONTENT_FIELDS = tuple(ResourceContent.model_fields)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def reference(record):
    return {key: record[key] for key in ("kind", "resource_id", "version_id", "content_sha256")}


def content(record):
    return {key: record[key] for key in CONTENT_FIELDS}


def references(record):
    result = []
    if record.get("derived_from"):
        result.append(("derived_from", record["derived_from"]))
    data, kind = record["data"], record["kind"]
    if kind == "adaptation":
        result.append(("data.asset", data["asset"]))
    elif kind == "scene":
        for index, node in enumerate(data["objects"]):
            result.append((f"data.objects.{index}.asset", node["asset"]))
            if node["adaptation"]:
                result.append((f"data.objects.{index}.adaptation", node["adaptation"]))
    elif kind in {"task", "instance"}:
        field = "scene" if kind == "task" else "task"
        result.append(("data." + field, data[field]))
    return result


def public(record):
    return {**record, "metadata_only": True, "executable": False,
            "official_identity": "unverified_claim" if record["source"]["origin"] == "official" else "not_official",
            "validation": {"status": "not_checked", "reason": "此记录保存元数据；文件检查和原生执行证据请查看各自工作台"}}


class ResourceService:
    def __init__(self, data_dir: Path):
        self.repository = ResourceRepository(data_dir)

    def close(self):
        self.repository.close()

    def _get(self, resource_id, version_id=None):
        record = self.repository.get(resource_id, version_id)
        if record is None:
            raise HTTPException(404, "资源或版本不存在")
        if digest(content(record)) != record["content_sha256"]:
            raise HTTPException(409, "资源元数据摘要与保存版本不一致")
        return record

    def get(self, resource_id, version_id=None):
        return public(self._get(resource_id, version_id))

    def list(self, *, kind=None, query="", tag="", page=1, page_size=20, asset_type=None, origin=None):
        if not 1 <= page_size <= 100 or page < 1:
            raise HTTPException(422, "分页参数无效")
        if asset_type is not None and (asset_type not in {'robot', 'gripper', 'object', 'furniture', 'environment', 'material'}
                                       or kind not in {None, 'asset'}):
            raise HTTPException(422, "资产子类型筛选仅适用于资产库")
        items, total = self.repository.list(kind, query, tag, page, page_size, asset_type, origin)
        return {"items": [public(item) for item in items], "total": total, "page": page,
                "page_size": page_size, "total_pages": (total + page_size - 1) // page_size}

    def versions(self, resource_id):
        self._get(resource_id)
        return {"items": [public(item) for item in self.repository.versions(resource_id)]}

    def _check_dependencies(self, value, lookup=None):
        def resolve(ref):
            record = lookup(ref) if lookup else self._get(ref["resource_id"], ref["version_id"])
            if reference(record) != ref or digest(content(record)) != ref["content_sha256"]:
                raise HTTPException(409, "引用类型、资源、版本或内容摘要不匹配")
            return record
        for _, ref in references(value):
            resolve(ref)
        data = value["data"]
        if value["kind"] == "scene":
            for node in data["objects"]:
                if node["adaptation"] and resolve(node["adaptation"])["data"]["asset"] != node["asset"]:
                    raise HTTPException(409, "场景适配版本不属于所引用的资产版本")
        if value["kind"] == "task" and data["robot_node_id"]:
            scene = resolve(data["scene"])
            node = next((node for node in scene["data"]["objects"] if node["node_id"] == data["robot_node_id"]), None)
            if node is None or resolve(node["asset"])["data"]["asset_type"] != "robot":
                raise HTTPException(409, "任务机器人必须引用场景内的机器人资产节点")
        if value["kind"] == "instance":
            task = resolve(data["task"])
            scene = resolve(task["data"]["scene"])
            nodes = {node["node_id"] for node in scene["data"]["objects"]}
            state = data["initial_state"]
            if not (set(state["object_poses"]) | set(state["joint_positions"])) <= nodes:
                raise HTTPException(409, "实例初态必须引用任务场景中的节点")

    def _create(self, value, resource_id=None):
        value = ResourceContent.model_validate(value).model_dump(mode="json")
        self._check_dependencies(value)
        resource_id = resource_id or "res_" + uuid4().hex
        record = {**value, "schema_version": "resource-version.v1", "resource_id": resource_id,
                  "version_id": "ver_" + uuid4().hex, "revision": self.repository.next_revision(resource_id),
                  "content_sha256": digest(value), "created_at": datetime.now(timezone.utc).isoformat()}
        self.repository.insert(record, references(record))
        return public(record)

    def create(self, request):
        value = request.model_dump(mode="json") if isinstance(request, ResourceContent) else request
        with self.repository.transaction():
            return self._create(value)

    def new_version(self, resource_id, expected_version_id, request):
        value = request.model_dump(mode="json") if isinstance(request, ResourceContent) else request
        value = ResourceContent.model_validate(value).model_dump(mode="json")
        with self.repository.transaction():
            current = self._get(resource_id)
            if current["version_id"] != expected_version_id:
                raise HTTPException(409, "资源已有新版本，请刷新后重试")
            if value["kind"] != current["kind"]:
                raise HTTPException(422, "新版本不能改变资源类型")
            if current["source"]["origin"] == "official":
                value["source"]["origin"] = "custom"
                value["derived_from"] = reference(current)
                return self._create(value)
            if value["source"]["origin"] != current["source"]["origin"]:
                raise HTTPException(422, "不能通过修改版本把自定义资源提升为官方来源")
            return self._create(value, resource_id)

    def copy(self, resource_id, name, version_id=None):
        with self.repository.transaction():
            original = self._get(resource_id, version_id)
            value = content(original)
            value["name"] = name
            value["source"] = {**value["source"], "origin": "custom"}
            value["derived_from"] = reference(original)
            return self._create(value)

    def incoming(self, resource_id, version_id=None):
        self._get(resource_id, version_id)
        ids = [version_id] if version_id else [item["version_id"] for item in self.repository.versions(resource_id)]
        return {"items": [{"source": reference(item), "path": path} for item, path in self.repository.incoming(ids)],
                "external_items": self.repository.external_incoming(ids)}

    def delete(self, resource_id, version_id=None):
        with self.repository.transaction():
            self._get(resource_id, version_id)
            ids = [version_id] if version_id else [item["version_id"] for item in self.repository.versions(resource_id)]
            incoming = [(item, path) for item, path in self.repository.incoming(ids) if item["version_id"] not in ids]
            if self.repository.external_incoming(ids):
                raise HTTPException(409, "资源版本仍被试运行、计划、作业或数据集引用，请先查看引用关系并处理对应记录")
            if incoming:
                raise HTTPException(409, f"资源版本仍被 {len(incoming)} 处引用，不能删除；请先查看引用关系")
            # Preserve deletion provenance independently of version cascades and byte GC.
            for identifier in ids:
                record = self.repository.by_version(identifier)
                deletion = {"id": "rdel-" + uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
                            "reason": "user_deleted_resource_version", "resource": record}
                self.repository.db.execute("INSERT INTO resource_deletions VALUES(?,?,?)",
                    (deletion["id"], deletion["created_at"], json.dumps(deletion, ensure_ascii=False)))
            self.repository.delete_versions(ids)
        return {"deleted": True}

    def compare(self, resource_id, left, right):
        before, after = self._get(resource_id, left), self._get(resource_id, right)
        changes = []
        def walk(a, b, path=""):
            if isinstance(a, dict) and isinstance(b, dict):
                for key in sorted(a.keys() | b.keys()):
                    child = path + "/" + key.replace("~", "~0").replace("/", "~1")
                    if key not in a or key not in b:
                        changes.append({"path": child, "before": a.get(key), "after": b.get(key)})
                    else:
                        walk(a[key], b[key], child)
            elif a != b:
                changes.append({"path": path, "before": a, "after": b})
        walk(content(before), content(after))
        return {"left": reference(before), "right": reference(after), "changes": changes}

    def export(self, resource_id, version_id=None, *, max_bytes=8 * 1024**2):
        with self.repository.lock:
            root = self._get(resource_id, version_id)
            found = {}
            total_bytes = 0
            def visit(record):
                nonlocal total_bytes
                if record["version_id"] in found:
                    return
                if len(found) >= 500:
                    raise HTTPException(413, "资源依赖闭包超过500版本")
                total_bytes += len(json.dumps(record, ensure_ascii=False).encode())
                if total_bytes > max_bytes:
                    raise HTTPException(413, "资源依赖闭包超过字节限制")
                found[record["version_id"]] = record
                for _, ref in references(record):
                    dependency = self._get(ref["resource_id"], ref["version_id"])
                    if reference(dependency) != ref:
                        raise HTTPException(409, "依赖引用摘要不一致")
                    visit(dependency)
            visit(root)
            result = {"schema_version": "resource-metadata-bundle.v1", "includes_files": False,
                      "roots": [reference(root)], "versions": sorted(found.values(), key=lambda item: item["version_id"])}
            result = {**result, "sha256": digest(result)}
            if len(json.dumps(result, ensure_ascii=False).encode()) > max_bytes:
                raise HTTPException(413, "资源依赖闭包超过字节限制")
            return result

    def import_bundle(self, bundle, *, publish=None):
        value = MetadataBundle.model_validate(bundle).model_dump(mode="json")
        if digest({key: item for key, item in value.items() if key != "sha256"}) != value["sha256"]:
            raise HTTPException(409, "元数据包摘要不一致")
        records = {record["version_id"]: record for record in value["versions"]}
        if len(records) != len(value["versions"]):
            raise HTTPException(422, "元数据包版本ID重复")
        def lookup(ref):
            record = records.get(ref["version_id"])
            if record is None or reference(record) != ref:
                raise HTTPException(409, "元数据包缺少精确依赖版本")
            return record
        ordered, visiting, visited = [], set(), set()
        def visit(ref):
            record = lookup(ref)
            key = record["version_id"]
            if key in visiting:
                raise HTTPException(422, "资源引用不能包含循环")
            if key in visited:
                return
            visiting.add(key)
            if digest(content(record)) != record["content_sha256"]:
                raise HTTPException(409, "导入版本内容摘要不一致")
            self._check_dependencies(record, lookup)
            for _, child in references(record):
                visit(child)
            visiting.remove(key); visited.add(key); ordered.append(record)
        for root in value["roots"]:
            visit(root)
        if visited != records.keys():
            raise HTTPException(422, "元数据包包含根资源不依赖的额外版本")
        imported = existing = 0
        try:
            with self.repository.transaction():
                for record in ordered:
                    saved = self.repository.by_version(record["version_id"])
                    if saved is not None:
                        if saved != record:
                            raise HTTPException(409, "版本ID已存在且内容不同")
                        existing += 1
                        continue
                    current = self.repository.get(record["resource_id"])
                    if current and current["kind"] != record["kind"]:
                        raise HTTPException(409, "资源ID已登记为其他类型")
                    if current and (current["source"]["origin"] != record["source"]["origin"]
                                    or current["source"]["origin"] == "official"):
                        raise HTTPException(409, "不能通过导入修改官方资源或提升来源身份；请创建自定义派生资源")
                    self.repository.insert(record, references(record))
                    imported += 1
                if publish is not None:
                    publish()
        except integrity_errors() as exc:
            raise HTTPException(409, "资源版本编号或引用发生冲突；未导入任何版本") from exc
        return {"roots": [public(lookup(ref)) for ref in value["roots"]],
                "imported_versions": imported, "existing_versions": existing}
