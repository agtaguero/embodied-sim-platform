"""Use the existing domain validators on the migrated bytes and frozen relationships."""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from psycopg import sql
from psycopg.rows import dict_row

from local_platform.data_assets.dataset import iter_episodes, read_manifest
from local_platform.data_assets.service import digest as asset_digest
from local_platform.integration.external_bindings import descriptor_digest, validate_descriptor
from local_platform.native.execution_service import NativeExecutionService
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.resources.service import content, digest as resource_digest
from .files import hydrate


def verify_documents(db):
    counts = defaultdict(int)
    with db.cursor(row_factory=dict_row) as c:
        for row in c.execute("SELECT * FROM sim_protocols.records"):
            ProtocolPlanService._decode(row, full=True)
            ProtocolPlanService._decode(row, full=False)
            counts["protocol_records"] += 1
        for row in c.execute("SELECT descriptor,descriptor_sha256 FROM sim_assets.versions"):
            if asset_digest(json.loads(row["descriptor"])) != row["descriptor_sha256"]:
                raise ValueError("Data asset descriptor digest changed")
            counts["data_asset_versions"] += 1
        for row in c.execute("SELECT id,resource_id,revision,document FROM sim_resources.versions"):
            value = json.loads(row["document"])
            if (row["id"], row["resource_id"], row["revision"]) != (
                value["version_id"],
                value["resource_id"],
                value["revision"],
            ) or resource_digest(content(value)) != value["content_sha256"]:
                raise ValueError("Resource version identity changed")
            counts["resource_versions"] += 1
        for row in c.execute("SELECT descriptor,algorithm,content_sha256 FROM sim_model_registry.versions"):
            declaration = json.loads(row["descriptor"])
            model = validate_descriptor(declaration)
            if (
                declaration != model
                or model["algorithm"] != row["algorithm"]
                or descriptor_digest(model) != row["content_sha256"]
            ):
                raise ValueError("External model content identity changed")
            counts["managed_model_versions"] += 1
        for family in ("libero", "maniskill", "simpler", "robotwin_serial", "robocasa_serial", "robodojo"):
            executions = sql.Identifier("sim_runs", family + "_executions")
            streams = sql.Identifier("sim_runs", family + "_stream_runs")
            attempts = sql.Identifier("sim_runs", family + "_attempt_state")
            for row in c.execute(sql.SQL("SELECT id,document,sha256 FROM {}").format(executions)):
                NativeExecutionService.decode_definition(row["id"], row["document"], row["sha256"])
                counts["native_executions"] += 1
            for row in c.execute(
                sql.SQL("""SELECT e.id,e.document,e.sha256 AS execution_digest,
                    s.stream_id,s.run_id,a.result,a.sha256 FROM {} s JOIN {} e ON s.execution_id=e.id
                    JOIN {} a ON a.run_id=s.run_id WHERE a.result IS NOT NULL""").format(streams, executions, attempts)
            ):
                execution = NativeExecutionService.decode_definition(
                    row["id"], row["document"], row["execution_digest"]
                )
                stream = NativeExecutionService._stream(execution, row["stream_id"])
                NativeExecutionService._result(row, execution, stream, row["run_id"])
                counts["native_result_records"] += 1
    return dict(counts)


def verify_datasets(vault, manifest):
    datasets = defaultdict(list)
    for record in manifest["files"]:
        path = Path(record["path"])
        if len(path.parts) >= 3 and path.parts[0] == "datasets":
            datasets[path.parts[1]].append(record)
    episodes = 0
    for identifier, records in datasets.items():
        with TemporaryDirectory(prefix="dataset-read-", dir=vault.parent) as tmp:
            root = Path(tmp)
            hydrate(vault, root, records)
            folder = root / "datasets" / identifier
            value = read_manifest(folder)
            if identifier != value["id"]:
                raise ValueError("Dataset directory differs from its manifest ID")
            episodes += sum(1 for _ in iter_episodes(folder, value))
    return {"datasets": len(datasets), "episodes": episodes}
