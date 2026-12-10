"""SQLite snapshots of versioned plans, with no worker or runtime dependency.

Archived records retain every case. Copies keep the original protocol and planning
identity even when the installed catalog has changed; only new plans are expanded.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid

from fastapi import HTTPException

from local_platform.persistence.domain import connect_domain, local_schema
from ..evaluation_protocols import ProtocolError, digest, expand_plan, get_protocol, list_protocols, verify_plan
from .models import Create, Named, Selection


SCHEMA = "protocol-plan-record.v1"
MAX_PAGE = 100
MAX_CASE_PAGE = 200
MAX_OFFSET = 2**31 - 1


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def planner_identity():
    directory = Path(__file__).resolve().parents[1] / "evaluation_protocols"
    return digest({name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                   for name in ("catalog.py", "planning.py")})


def canonical_selection(plan):
    return {"protocol_id": plan["protocol"]["id"], "expected_sha256": plan["protocol"]["sha256"],
            "configuration_ids": plan["request"]["configuration_ids"], "overrides": plan["request"]["overrides"]}


def summary(plan):
    result = {key: deepcopy(value) for key, value in plan.items() if key != "cases"}
    result["denominators"] = {key: plan[key] for key in (
        "protocol_expected_cases", "reference_selected_cases", "requested_cases", "blocked_cases",
        "effective_case_denominator", "requested_base_tasks", "selected_configurations")}
    # Preview/download are planning evidence, never native execution evidence.
    result["execution_available"] = False
    blockers = {}
    for case in plan["cases"]:
        for blocker in case["blockers"]:
            blockers.setdefault(encoded(blocker), blocker)
    result["blockers"] = list(deepcopy(blockers).values())
    return result


def request_digest(name, selection, source=None):
    # Input order has no semantic effect; keep omitted selection distinct from a
    # caller-supplied list so an idempotency key never silently changes its request.
    selection = deepcopy(selection)
    if selection.get("configuration_ids") is not None:
        selection["configuration_ids"] = sorted(selection["configuration_ids"])
    for key in ("eval_seeds", "initial_state_indices"):
        if isinstance(selection.get("overrides", {}).get(key), list) and all(
                type(value) is int for value in selection["overrides"][key]):
            selection["overrides"][key] = sorted(selection["overrides"][key])
    request = {"name": name, "selection": selection}
    # Preserve keys created before optional derivation references existed.
    if source is not None:
        request["source"] = source
    return digest(request)


class ProtocolPlanService:
    def __init__(self, data_dir: Path):
        self.directory = Path(data_dir) / "protocol-plans"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "plans.sqlite3"
        with self.connection() as db:
            local_schema(db, """
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    created_at TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
                    document TEXT NOT NULL, document_sha256 TEXT NOT NULL,
                    summary TEXT NOT NULL, summary_sha256 TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS records_page ON records(kind, archived, created_at DESC, id DESC);
                CREATE TABLE IF NOT EXISTS idempotency (
                    scope TEXT NOT NULL, key TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                    record_id TEXT NOT NULL REFERENCES records(id), PRIMARY KEY(scope, key)
                );
            """)

    @contextmanager
    def connection(self, *, write=False):
        db = connect_domain(self.path, "protocols", timeout=30)

        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def catalog():
        try:
            return {"items": list_protocols()}
        except ProtocolError as exc:
            raise HTTPException(409, str(exc)) from exc

    @staticmethod
    def protocol(protocol_id):
        try:
            protocol = get_protocol(protocol_id)
        except ProtocolError as exc:
            raise HTTPException(404 if "Unknown" in str(exc) else 409, str(exc)) from exc
        result = deepcopy(protocol)
        result["configurations"] = [{**deepcopy(protocol["defaults"]), **deepcopy(item), "groups": {
            **protocol["defaults"].get("groups", {}), **item.get("groups", {})}} for item in protocol["configurations"]]
        return result

    @staticmethod
    def _expand(selection):
        selection = Selection.model_validate(selection).model_dump()
        try:
            plan = expand_plan(selection["protocol_id"], expected_sha256=selection["expected_sha256"],
                               configuration_ids=selection["configuration_ids"], overrides=selection["overrides"])
            verify_plan(plan)
            protocol = get_protocol(selection["protocol_id"], expected_sha256=selection["expected_sha256"])
        except ProtocolError as exc:
            status = 409 if "frozen binding" in str(exc) or "Pinned" in str(exc) else 422
            raise HTTPException(status, str(exc)) from exc
        return plan, protocol

    def preview(self, selection):
        plan, _ = self._expand(selection)
        return summary(plan)

    @staticmethod
    def _key(value):
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 200):
            raise HTTPException(422, "Idempotency-Key must contain 1–200 nonblank characters")
        return value

    @staticmethod
    def _kind(kind):
        if kind not in {"plan", "task_set"}:
            raise ValueError("Unknown record kind")
        return kind

    @staticmethod
    def _binding(record):
        try:
            current = get_protocol(record["selection"]["protocol_id"])
            catalog = "current" if current["sha256"] == record["selection"]["expected_sha256"] else "changed"
        except (ProtocolError, OSError):
            catalog = "unavailable"
        return {"catalog_status": catalog,
                "planner_status": "current" if record["provenance"]["planner_sha256"] == planner_identity() else "changed",
                "snapshot_preserved": True, "execution_available": False}

    @staticmethod
    def _decode(row, *, full=False):
        column = "document" if full else "summary"
        try:
            record = json.loads(row[column])
            if digest(record) != row[column + "_sha256"] or record["id"] != row["id"] or record["kind"] != row["kind"]:
                raise ProtocolError("Stored protocol record integrity changed")
            if record["schema"] != SCHEMA or record["created_at"] != row["created_at"]:
                raise ProtocolError("Stored protocol record metadata changed")
            plan = record["plan"]
            provenance = record["provenance"]
            if (provenance["protocol_id"] != plan["protocol"]["id"] or
                    provenance["protocol_version"] != plan["protocol"]["version"] or
                    provenance["protocol_sha256"] != plan["protocol"]["sha256"] or
                    provenance["evidence_kind"] != "metadata_plan_only"):
                raise ProtocolError("Frozen protocol provenance differs from its plan")
            if record["selection"] != canonical_selection(plan) or plan["request"]["dependency_blockers"] != {}:
                raise ProtocolError("Frozen canonical selection differs from its plan")
            if plan["status"] != "BLOCKED" or plan["official_execution_ready"] or plan["official_score_available"]:
                raise ProtocolError("Metadata plans cannot grant execution or scores")
            source = record.get("source")
            if source is not None:
                expected_ids = (source["id"], None) if source["kind"] == "plan" else (None, source["id"])
                if (source["kind"] not in {"plan", "task_set"} or source["relationship"] != "derived"
                        or (record["source_plan_id"], record["source_task_set_id"]) != expected_ids
                        or source["protocol_id"] != plan["protocol"]["id"]
                        or source["protocol_sha256"] != plan["protocol"]["sha256"]
                        or source["plan_changed"] is not (source["plan_sha256"] != plan["sha256"])
                        or source["planner_changed"] is not (source["planner_sha256"] != provenance["planner_sha256"])):
                    raise ProtocolError("Frozen source provenance differs from its derived plan")
            if full:
                if plan["sha256"] != digest({key: value for key, value in plan.items() if key != "sha256"}):
                    raise ProtocolError("Frozen case plan content changed")
                snapshot = record["protocol_snapshot"]
                if snapshot["sha256"] != digest({key: value for key, value in snapshot.items() if key != "sha256"}):
                    raise ProtocolError("Frozen protocol snapshot content changed")
                if snapshot["sha256"] != plan["protocol"]["sha256"] or snapshot["id"] != plan["protocol"]["id"]:
                    raise ProtocolError("Frozen protocol snapshot differs from its plan")
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Stored protocol record failed integrity verification: " + str(exc)) from exc
        record["archived"] = bool(row["archived"])
        record["binding"] = ProtocolPlanService._binding(record)
        if full and record["binding"]["catalog_status"] == record["binding"]["planner_status"] == "current":
            try:
                verify_plan(record["plan"])
            except ProtocolError as exc:
                raise HTTPException(409, str(exc)) from exc
        return record

    def _row(self, db, record_id, kind):
        row = db.execute("SELECT * FROM records WHERE id=? AND kind=?", (record_id, self._kind(kind))).fetchone()
        if row is None:
            raise HTTPException(404, "Protocol plan or task set does not exist")
        return row

    def _replay(self, db, scope, key, fingerprint, kind):
        if key is None:
            return None
        row = db.execute("SELECT request_sha256,record_id FROM idempotency WHERE scope=? AND key=?", (scope, key)).fetchone()
        if row is None:
            return None
        if row["request_sha256"] != fingerprint:
            raise HTTPException(409, "Idempotency-Key is already bound to a different request")
        return self._decode(self._row(db, row["record_id"], kind))

    def _insert(self, db, *, kind, name, plan, protocol, provenance, source_id, key, scope, fingerprint, source=None):
        replay = self._replay(db, scope, key, fingerprint, kind)
        if replay is not None:
            return replay
        record_id = ("pp-" if kind == "plan" else "pts-") + uuid.uuid4().hex
        record = {"schema": SCHEMA, "id": record_id, "kind": kind, "name": name,
                  "created_at": datetime.now(timezone.utc).isoformat(),
                  "source_plan_id": source_id if kind == "plan" else None,
                  "source_task_set_id": source_id if kind == "task_set" else None,
                  "selection": canonical_selection(plan), "plan": plan,
                  "protocol_snapshot": protocol, "provenance": provenance}
        if source is not None:
            record["source"] = source
            record["source_plan_id"] = source["id"] if source["kind"] == "plan" else None
            record["source_task_set_id"] = source["id"] if source["kind"] == "task_set" else None
        brief = {key: value for key, value in record.items() if key != "protocol_snapshot"}
        brief["plan"] = summary(plan)
        db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?)", (record_id, kind, record["created_at"], 0,
                   encoded(record), digest(record), encoded(brief), digest(brief)))
        if key is not None:
            db.execute("INSERT INTO idempotency VALUES(?,?,?,?)", (scope, key, fingerprint, record_id))
        return self._decode(self._row(db, record_id, kind))

    def _source(self, db, reference, plan, provenance):
        if reference is None:
            return None
        original = self._decode(self._row(db, reference["id"], reference["kind"]), full=True)
        frozen = original["plan"]
        if reference["plan_sha256"] != frozen["sha256"]:
            raise HTTPException(409, "Source plan identity differs from the inspected snapshot")
        if (frozen["protocol"]["id"], frozen["protocol"]["sha256"]) != (plan["protocol"]["id"], plan["protocol"]["sha256"]):
            raise HTTPException(409, "Derived plans must retain the source protocol identity; choose a fresh plan to change protocols")
        return {"kind": original["kind"], "id": original["id"], "name": original["name"],
                "plan_sha256": frozen["sha256"], "protocol_id": frozen["protocol"]["id"],
                "protocol_sha256": frozen["protocol"]["sha256"],
                "planner_sha256": original["provenance"]["planner_sha256"], "relationship": "derived",
                "plan_changed": frozen["sha256"] != plan["sha256"],
                "planner_changed": original["provenance"]["planner_sha256"] != provenance["planner_sha256"]}

    def create(self, payload, idempotency_key=None, *, kind="plan"):
        self._kind(kind)
        payload = Create.model_validate(payload).model_dump()
        key = self._key(idempotency_key)
        try:
            fingerprint = request_digest(payload["name"], payload["selection"], payload["source"])
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "Selection must contain finite JSON values") from exc
        scope = kind + ":create"
        with self.connection() as db:
            replay = self._replay(db, scope, key, fingerprint, kind)
            if replay is not None:
                return replay
        plan, protocol = self._expand(payload["selection"])
        provenance = {"protocol_id": protocol["id"], "protocol_version": protocol["version"],
                      "protocol_sha256": protocol["sha256"], "planner_sha256": planner_identity(),
                      "sources": deepcopy(protocol["sources"]), "evidence_kind": "metadata_plan_only"}
        with self.connection(write=True) as db:
            # Resolve the immutable source under the insertion transaction. Its
            # old planner is provenance, not authority to reuse old case output.
            source = self._source(db, payload["source"], plan, provenance)
            return self._insert(db, kind=kind, name=payload["name"], plan=plan, protocol=protocol,
                                provenance=provenance, source_id=None, key=key, scope=scope, fingerprint=fingerprint, source=source)

    def get(self, record_id, *, kind="plan", full=False):
        with self.connection() as db:
            record = self._decode(self._row(db, record_id, kind), full=True)
        if not full:
            del record["protocol_snapshot"]
            record["plan"] = summary(record["plan"])
        return record

    def header(self, record_id):
        """Read the same checked plan summary used by paginated selection lists."""
        with self.connection() as db:
            row = db.execute("SELECT id,kind,created_at,archived,summary,summary_sha256 FROM records "
                             "WHERE id=? AND kind='plan'", (record_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Protocol plan does not exist")
        return self._decode(row)

    def list(self, *, kind="plan", offset=0, limit=50, archived=None, protocol_ids=None):
        return self._list_records(kind, offset, limit, archived, protocol_ids)

    def _list_records(self, kind, offset, limit, archived, protocol_ids, *, visibility=None):
        self._kind(kind)
        self._page(offset, limit, MAX_PAGE)
        conditions, args = ["r.kind=?"], [kind]
        if visibility:
            conditions.append(visibility)
        if archived is not None:
            conditions.append("r.archived=?")
            args.append(int(archived))
        if protocol_ids is not None:
            conditions.append("json_extract(r.summary, '$.plan.protocol.id') IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(sorted(protocol_ids)))
        where = " AND ".join(conditions)
        with self.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM records r WHERE " + where, args).fetchone()[0]
            rows = db.execute("SELECT r.id,r.kind,r.created_at,r.archived,r.summary,r.summary_sha256 FROM records r WHERE " + where +
                              " ORDER BY r.created_at DESC,r.id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        return {"items": [self._decode(row) for row in rows], "total": total, "offset": offset, "limit": limit}

    @staticmethod
    def _page(offset, limit, maximum):
        if type(offset) is not int or not 0 <= offset <= MAX_OFFSET or type(limit) is not int or not 1 <= limit <= maximum:
            raise HTTPException(422, "Invalid pagination bounds")

    def cases(self, record_id, *, kind="plan", offset=0, limit=100):
        self._page(offset, limit, MAX_CASE_PAGE)
        record = self.get(record_id, kind=kind, full=True)
        plan = record["plan"]
        return {"items": plan["cases"][offset:offset + limit], "total": len(plan["cases"]),
                "offset": offset, "limit": limit, "plan_sha256": plan["sha256"],
                "denominators": summary(plan)["denominators"], "binding": record["binding"]}

    def copy(self, record_id, name, idempotency_key=None, *, kind="plan"):
        name = Named.model_validate({"name": name}).name
        key = self._key(idempotency_key)
        scope = kind + ":copy:" + record_id
        fingerprint = digest({"name": name, "source_id": record_id})
        with self.connection(write=True) as db:
            replay = self._replay(db, scope, key, fingerprint, kind)
            if replay is not None:
                return replay
            original = self._decode(self._row(db, record_id, kind), full=True)
            return self._insert(db, kind=kind, name=name, plan=original["plan"],
                                protocol=original["protocol_snapshot"], provenance=original["provenance"],
                                source_id=record_id, key=key, scope=scope, fingerprint=fingerprint)

    def archive(self, record_id, archived=True, *, kind="plan"):
        if type(archived) is not bool:
            raise HTTPException(422, "archived must be a boolean")
        with self.connection(write=True) as db:
            self._decode(self._row(db, record_id, kind))
            db.execute("UPDATE records SET archived=? WHERE id=? AND kind=?", (int(archived), record_id, kind))
            return self._decode(self._row(db, record_id, kind))
