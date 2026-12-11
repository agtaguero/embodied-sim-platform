"""Read-only recovery of dataset relations from existing immutable evidence.

This projection never edits a manifest, version descriptor, or execution proof.
It is a control-plane view, not a new generation/runtime identity.
"""
from copy import deepcopy

from fastapi import HTTPException

from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS, RETIRED_BENCHMARKS
from local_platform.data_assets.registry import digest
from local_platform.data_assets.manifest import read_manifest


KNOWN_BENCHMARKS = set(ACTIVE_BENCHMARKS) | set(RETIRED_BENCHMARKS) | {"custom", "portable", "robodojo"}
ERRORS = (HTTPException, OSError, ValueError, KeyError, TypeError)


class DatasetProvenance:
    """Resolve recorded trajectory methods and frozen plans for a read request."""
    def __init__(self, generation):
        self.generation = generation
        self.plans = {}

    def plan(self, manifest):
        key = (manifest["id"], manifest["sha256"])
        if key not in self.plans:
            if not manifest.get("generation_id") or not manifest.get("plan_sha256"):
                return None
            job = self.generation.job(manifest["generation_id"])
            plan = self.generation.plan(job["plan_id"])
            if (job["id"] != manifest["generation_id"] or job.get("dataset_id") not in {None, manifest["id"]}
                    or plan["id"] != job["plan_id"] or plan["sha256"] != manifest["plan_sha256"]
                    or digest({k: v for k, v in plan.items() if k != "sha256"}) != plan["sha256"]
                    or plan["recipe"]["id"] != manifest.get("recipe_id")
                    or plan["recipe"]["task_id"] != manifest["task_id"]
                    or plan["request"].get("source_dataset_id") != manifest.get("source_dataset_id")):
                raise ValueError("Frozen generation provenance differs")
            self.plans[key] = plan
        return self.plans[key]

    def trajectory_method(self, manifest):
        if manifest.get("quality_origin") == "native_teleoperation":
            device = manifest.get("device")
            if device == "external":
                return "EXTERNAL_DEVICE_INPUT"
            return "HUMAN_TELEOPERATION" if device in ("keyboard_mouse", "gamepad") else None
        try:
            plan = self.plan(manifest)
            return plan["recipe"].get("method") if plan else None
        except ERRORS:
            return None


class DataAssetRelations:
    def __init__(self, assets, db):
        self.assets, self.db = assets, db
        self.bridge = assets.dataset_assets
        self.manifests = {}
        self.provenance = DatasetProvenance(self.bridge.generation if self.bridge else None)

    def _manifest(self, version):
        binding = version["managed_binding"]
        key = (binding["dataset_id"], binding["manifest_sha256"])
        if key not in self.manifests:
            if self.bridge is None:
                raise ValueError("Storage unavailable")
            manifest = read_manifest(self.bridge.generation.dataset_directory(key[0]))
            if manifest["id"] != key[0] or manifest["sha256"] != key[1]:
                raise ValueError("Manifest differs from managed binding")
            self.manifests[key] = manifest
        manifest = self.manifests[key]
        refs = version["descriptor"]["process"].get("source_refs", {})
        for field in ("dataset_id", "manifest_sha256"):
            expected = manifest["id"] if field == "dataset_id" else manifest["sha256"]
            if refs.get(field) is not None and refs[field] != expected:
                raise ValueError("Descriptor source differs")
        for field in ("source_dataset_id", "parent_dataset_id"):
            if refs.get(field) is not None and refs[field] != manifest.get(field):
                raise ValueError("Descriptor parent differs")
        return manifest

    def scope(self, version):
        scope = deepcopy(version["descriptor"]["scope"])
        result = dict(scope, status="declared", evidence=[], reason=None)
        if "managed_binding" not in version:
            return result
        try:
            manifest = self._manifest(version)
            plan = self.provenance.plan(manifest)
            evidence = [{"kind": "dataset_manifest", "id": manifest["id"], "sha256": manifest["sha256"]}]
            if plan is not None:
                benchmark = plan["recipe"].get("benchmark_id")
                evidence.append({"kind": "generation_plan", "id": plan["id"], "sha256": plan["sha256"]})
            else:
                benchmark = manifest.get("benchmark_id")
            if benchmark not in KNOWN_BENCHMARKS:
                return dict(result, benchmark_id=None, status="unresolved", evidence=evidence,
                            reason="冻结来源没有可核对的 Benchmark 归属；未按任务名或配方名称猜测。")
            if (scope.get("benchmark_id") is not None and scope["benchmark_id"] != benchmark
                    or manifest.get("benchmark_id") is not None and manifest["benchmark_id"] != benchmark):
                return dict(result, benchmark_id=None, status="conflict", evidence=evidence,
                            reason="版本声明、数据集与冻结计划的 Benchmark 归属不一致。")
            # Keep scope.kind and publication untouched: a benchmark association
            # is not an official release or official-method qualification.
            return dict(result, benchmark_id=benchmark, status="verified", evidence=evidence)
        except ERRORS:
            return dict(result, benchmark_id=None, status="unresolved",
                        reason="数据集或冻结生成计划缺失、摘要变化或来源不一致，无法核实归属。")

    def _parent(self, relation, dataset_id=None, version_id=None, expected_sha256=None):
        result = dict(relation=relation, dataset_id=dataset_id, version_id=version_id,
                      asset_id=None, status="unbound", identity_verified=False, reason="来源数据集尚未关联数据资产版本。")
        if version_id is None:
            row = self.db.execute("SELECT version_id,manifest_sha256 FROM managed_bindings WHERE dataset_id=?", (dataset_id,)).fetchone()
            if row is None:
                return result
            result["version_id"] = version_id = row["version_id"]
            if expected_sha256 is not None and expected_sha256 != row["manifest_sha256"]:
                return dict(result, status="conflict", reason="来源数据集当前绑定与子计划冻结的源清单摘要不一致。")
        try:
            parent = self.assets._version(self.db, version_id)
            result["asset_id"] = parent["asset_id"]
            if "managed_binding" in parent:
                manifest = self._manifest(parent)
                result["dataset_id"] = manifest["id"]
                if expected_sha256 is not None and manifest["sha256"] != expected_sha256:
                    return dict(result, status="conflict", reason="父数据集与冻结源清单摘要不一致。")
                result["identity_verified"] = True
                # This verifies the frozen lineage identity, not today's file
                # integrity. Actual consumers validate bytes on admission.
                result["file_check_scope"] = "LAST_RECORDED_CHECK"
                result["last_file_check"] = parent.get("last_integrity_check")
            if parent["archived"]:
                return dict(result, status="unavailable", reason="父版本已归档，历史关系保留。")
            return dict(result, status="verified", identity_verified=True, reason=None)
        except ERRORS:
            return dict(result, status="unavailable", reason="父版本或父数据集缺失、损坏，关系尚未通过核验。")

    def parents(self, version):
        parents = []
        descriptor = version["descriptor"]
        if "managed_binding" in version:
            try:
                manifest = self._manifest(version)
                for field, relation in (("source_dataset_id", "source_dataset"), ("parent_dataset_id", "retry_parent")):
                    dataset_id = manifest.get(field)
                    if not dataset_id:
                        continue
                    if dataset_id == manifest["id"]:
                        parents.append(dict(relation=relation, dataset_id=dataset_id, version_id=None,
                                            asset_id=None, status="conflict", reason="数据集不能将自身声明为父来源。"))
                        continue
                    expected = None
                    if relation == "source_dataset" and manifest.get("generation_id"):
                        try:
                            plan = self.provenance.plan(manifest)
                            frozen = ((plan or {}).get("source") or {}).get("manifest")
                            if not frozen or frozen.get("id") != dataset_id or digest({k: v for k, v in frozen.items() if k != "sha256"}) != frozen["sha256"]:
                                raise ValueError("Frozen input absent")
                            expected = frozen["sha256"]
                        except ERRORS:
                            parents.append(dict(relation=relation, dataset_id=dataset_id, version_id=None,
                                                asset_id=None, status="conflict", reason="无法核对冻结生成计划中的源数据集身份。"))
                            continue
                    parents.append(self._parent(relation, dataset_id=dataset_id, expected_sha256=expected))
            except ERRORS:
                for field, relation in (("source_dataset_id", "source_dataset"), ("parent_dataset_id", "retry_parent")):
                    dataset_id = descriptor["process"].get("source_refs", {}).get(field)
                    if dataset_id:
                        parents.append(dict(relation=relation, dataset_id=dataset_id, version_id=None,
                                            asset_id=None, status="conflict", reason="子数据集清单无法核验，不能确认其来源关系。"))
        known = {item["version_id"] for item in parents if item["version_id"]}
        for version_id in descriptor["process"]["parent_version_ids"]:
            if version_id not in known:
                parents.append(self._parent("declared_parent", version_id=version_id))
        return parents

    def children(self, version_id):
        binding = self.db.execute("SELECT dataset_id FROM managed_bindings WHERE version_id=?", (version_id,)).fetchone()
        if binding is None:
            return []
        rows = self.db.execute("SELECT id FROM versions WHERE archived=0 AND "
            "(json_extract(descriptor,'$.process.source_refs.source_dataset_id')=? OR "
            "json_extract(descriptor,'$.process.source_refs.parent_dataset_id')=?)", (binding[0], binding[0])).fetchall()
        result = []
        for row in rows:
            child = self.assets._version(self.db, row[0])
            if any(item.get("identity_verified") and item["version_id"] == version_id for item in self.parents(child)):
                result.append(row[0])
        return result

    def present(self, version, *, parents=True):
        result = dict(version, resolved_scope=self.scope(version))
        if "managed_binding" in version:
            try:
                method = self.provenance.trajectory_method(self._manifest(version))
            except ERRORS:
                method = None
            if method:
                result["trajectory_method"] = method
        if parents:
            result["resolved_parent_versions"] = self.parents(version)
        return result
