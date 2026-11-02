"""Durable ordered RoboCasa cases, without importing simulation or ML packages.

The controller authorizes the model/runtime identities before binding. This
ledger preserves them; it does not qualify a model or verify artifact bytes.
Recovery requires an exclusive worker lease AND independent proof that the old
process exited. SQLite fences callbacks, but cannot prove process termination.
An abandoned result is never adopted: replay completed actions and restore the
prior policy RNG before attempting the interrupted case again.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
import uuid

from ..evaluation_protocols import digest, get_protocol
from .contract import IO_PROFILE, PROFILES


MAX_METADATA_BYTES = 8192
MAX_REFERENCES = 16
MAX_PAGE = 1000
COMPLETED_OUTCOMES = {"success", "task_failure"}
INTERRUPTED_OUTCOMES = {"cancelled", "error", "budget_exhausted"}
STATE_FIELDS = ("cursor", "status", "sequence", "epoch", "active_attempt")


class LedgerError(ValueError):
    """Invalid metadata, stale callback, or incompatible persisted binding."""


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise LedgerError("Ledger values must be finite JSON metadata") from exc


def _text(value, label, limit=240):
    if not isinstance(value, str) or not value or len(value) > limit or any(ord(c) < 32 for c in value):
        raise LedgerError(f"{label} must be nonempty text of at most {limit} characters")
    return value


def _integer(value, label, minimum=0, maximum=2**63 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise LedgerError(f"{label} must be an integer in [{minimum},{maximum}]")
    return value


def _hash(value, label):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise LedgerError(f"{label} must be a SHA256 digest")
    return value


def _metadata(value):
    value = {} if value is None else value
    if not isinstance(value, dict) or len(_json(value).encode()) > MAX_METADATA_BYTES:
        raise LedgerError("Metadata must be an object of at most 8192 bytes")
    return json.loads(_json(value))


def _references(value):
    value = [] if value is None else value
    if not isinstance(value, list) or len(value) > MAX_REFERENCES:
        raise LedgerError("At most sixteen artifact references are allowed")
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "size_bytes"}:
            raise LedgerError("Artifacts require path, sha256 and size_bytes")
        path = _text(item["path"], "artifact path", 1024)
        if (PurePosixPath(path).is_absolute() or "\\" in path or ":" in path
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise LedgerError("Artifact paths must be safe relative POSIX paths")
        if path in seen:
            raise LedgerError("Duplicate artifact reference")
        seen.add(path)
        result.append({"path": path, "sha256": _hash(item["sha256"], "artifact digest"),
                       "size_bytes": _integer(item["size_bytes"], "artifact size")})
    return result


def _contract(value, seed):
    """Check the complete frozen order, then select exactly one RNG stream."""
    if not isinstance(value, dict) or len(_json(value).encode()) > 64_000_000:
        raise LedgerError("Contract must be bounded JSON metadata")
    value = json.loads(_json(value))
    if value.get("sha256") != digest({k: v for k, v in value.items() if k != "sha256"}):
        raise LedgerError("Frozen contract digest changed")
    if value.get("schema") != "robocasa-reference-streams.v1" or value.get("protocol_id") not in PROFILES:
        raise LedgerError("Unsupported RoboCasa contract schema or protocol")
    protocol = get_protocol(value["protocol_id"])
    if (value.get("protocol_sha256") != protocol["sha256"] or value.get("profile") != IO_PROFILE
            or value.get("split") != protocol["defaults"]["groups"]["split"]
            or value.get("order") != "seed_then_official_task_then_native_reset_slot"
            or value.get("official_cases_per_task") != 50):
        raise LedgerError("Contract does not match the official RoboCasa protocol")
    if (value.get("numpy_seed_scope") != "once_before_first_task_per_seed"
            or value.get("model_rng_scope") != "one_fresh_key_0_stream_per_seed_across_tasks_and_episodes"
            or type(value.get("discarded_constructor_resets_per_task")) is not int
            or value["discarded_constructor_resets_per_task"] != 1):
        raise LedgerError("Contract changes the supported RNG or constructor reset semantics")
    _hash(value.get("plan_sha256"), "plan digest")
    seeds = value.get("eval_seeds")
    if not isinstance(seeds, list) or not 1 <= len(seeds) <= 100:
        raise LedgerError("Contract requires explicit evaluation seeds")
    for item in seeds:
        _integer(item, "eval_seed", 0, 2**31 - 1)
    if seeds != sorted(set(seeds)) or seed not in seeds:
        raise LedgerError("Selected seed is absent or contract seed order is invalid")
    order = value.get("task_order")
    if not isinstance(order, list) or not order or any(not isinstance(item, str) for item in order):
        raise LedgerError("Contract requires an official task order")
    official = {item["id"]: dict(protocol["defaults"], **item) for item in protocol["configurations"]}
    if order != [name for name in official if name in order]:
        raise LedgerError("Contract task order differs from official order")
    cases = value.get("cases")
    if (not isinstance(cases, list) or not 1 <= len(cases) <= 100_000
            or type(value.get("requested_cases")) is not int or value["requested_cases"] != len(cases)):
        raise LedgerError("Contract case count is invalid")
    ids, positions, lengths = set(), [], {}
    for case in cases:
        if not isinstance(case, dict):
            raise LedgerError("Invalid frozen case")
        case_id = _text(case.get("case_id"), "case_id")
        if case_id in ids:
            raise LedgerError("Duplicate frozen case ID")
        ids.add(case_id)
        name, case_seed = case.get("configuration_id"), case.get("eval_seed")
        if not isinstance(name, str) or name not in order or type(case_seed) is not int or case_seed not in seeds:
            raise LedgerError("Case lies outside its selected tasks or seeds")
        expected = official[name]
        if (case.get("task_id") != expected["task_id"] or type(case.get("max_steps")) is not int
                or case["max_steps"] != expected["max_steps"]):
            raise LedgerError("Case task or horizon differs from official configuration")
        scenario = case.get("scenario")
        if (not isinstance(scenario, dict) or scenario.get("kind") != "scenario_slots"
                or scenario.get("resolution") != "native_sequential_reset_position"):
            raise LedgerError("Case must represent a native sequential reset slot")
        slot = _integer(scenario.get("slot_index"), "slot_index", 0, 49)
        if type(case.get("episode_index")) is not int or case["episode_index"] != slot:
            raise LedgerError("Case episode index differs from slot")
        positions.append((case_seed, name, slot))
        lengths[(case_seed, name)] = lengths.get((case_seed, name), 0) + 1
    expected_positions = []
    for case_seed in seeds:
        for name in order:
            count = lengths.get((case_seed, name), 0)
            if not 1 <= count <= 50 or count != lengths.get((seeds[0], name)):
                raise LedgerError("Every task needs the same complete slot prefix across seeds")
            expected_positions.extend((case_seed, name, slot) for slot in range(count))
    if positions != expected_positions:
        raise LedgerError("Cases must follow seed, official task and complete slot prefix order")
    return value, [case for case in cases if case["eval_seed"] == seed]


def _checked_document(raw, sha, label):
    try:
        value = json.loads(raw)
        actual = digest(value)
    except (TypeError, ValueError, RecursionError) as exc:
        raise LedgerError(f"Persisted {label} is invalid") from exc
    if actual != sha:
        raise LedgerError(f"Persisted {label} digest changed")
    return value


def _token(value):
    fields = {"stream_id", "case_index", "case_id", "attempt_id", "owner_id", "epoch", "nonce"}
    if not isinstance(value, dict) or set(value) != fields:
        raise LedgerError("Invalid attempt token")
    for name in ("stream_id", "case_id", "attempt_id", "owner_id"):
        _text(value[name], name)
    _integer(value["case_index"], "case_index", 0, 2499)
    _integer(value["epoch"], "epoch", 1)
    if not isinstance(value["nonce"], str) or re.fullmatch(r"[0-9a-f]{32}", value["nonce"]) is None:
        raise LedgerError("Invalid attempt token nonce")
    return dict(value)


class RoboCasaLedger:
    """One serial cursor per execution/seed, with immutable attempts and bindings.

    ``begin`` allocates only the cursor case. Repeating its exact original
    request returns the original token; an old token never gains a new epoch.
    ``finish`` and ``recover`` keys share a stream-wide namespace. Exact replay
    returns the original response even if later work has advanced the stream.
    Artifact roles (initial/final state, actions and policy RNG) are supplied by
    the runner in metadata; their safe relative references are retained verbatim.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS robocasa_streams (
                    id TEXT PRIMARY KEY, binding TEXT NOT NULL, binding_sha256 TEXT NOT NULL,
                    cases TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'ready', sequence INTEGER NOT NULL DEFAULT 0,
                    epoch INTEGER NOT NULL DEFAULT 0, active_attempt TEXT, state_sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS robocasa_attempts (
                    stream_id TEXT NOT NULL REFERENCES robocasa_streams(id),
                    attempt_id TEXT NOT NULL, case_index INTEGER NOT NULL,
                    begin_sequence INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0,
                    document TEXT NOT NULL, sha256 TEXT NOT NULL,
                    PRIMARY KEY(stream_id,attempt_id));
                CREATE UNIQUE INDEX IF NOT EXISTS robocasa_completed_case
                    ON robocasa_attempts(stream_id,case_index) WHERE completed=1;
                CREATE INDEX IF NOT EXISTS robocasa_attempt_order
                    ON robocasa_attempts(stream_id,begin_sequence);
                CREATE TABLE IF NOT EXISTS robocasa_keys (
                    stream_id TEXT NOT NULL REFERENCES robocasa_streams(id), key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL, response TEXT NOT NULL, response_sha256 TEXT NOT NULL,
                    PRIMARY KEY(stream_id,key));
            """)

    @contextmanager
    def _connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @classmethod
    def _row(cls, db, stream_id):
        _text(stream_id, "stream_id")
        row = db.execute("SELECT * FROM robocasa_streams WHERE id=?", (stream_id,)).fetchone()
        if row is None:
            raise LedgerError("Unknown RoboCasa stream")
        binding = _checked_document(row["binding"], row["binding_sha256"], "binding")
        cases = _checked_document(row["cases"], binding["cases_sha256"], "cases")
        if row["state_sha256"] != digest({name: row[name] for name in STATE_FIELDS}):
            raise LedgerError("Persisted stream state digest changed")
        prefix = db.execute("SELECT COUNT(*) AS count,MIN(case_index) AS first,MAX(case_index) AS last "
                            "FROM robocasa_attempts WHERE stream_id=? AND completed=1", (stream_id,)).fetchone()
        if (prefix["count"] != row["cursor"] or (row["cursor"] and
                (prefix["first"] != 0 or prefix["last"] != row["cursor"] - 1))):
            raise LedgerError("Persisted completed case prefix is missing or inconsistent")
        if (row["status"] == "running") != (row["active_attempt"] is not None):
            raise LedgerError("Persisted active attempt state is inconsistent")
        if row["active_attempt"] is not None:
            active = cls._attempt(db, stream_id, row["active_attempt"])
            if (active is None or active["status"] != "running" or active["case_index"] != row["cursor"]
                    or active["epoch"] != row["epoch"] or row["cursor"] >= len(cases)
                    or active["case_id"] != cases[row["cursor"]]["case_id"]):
                raise LedgerError("Persisted active attempt is missing or inconsistent")
        return row, binding, cases

    @staticmethod
    def _state(row):
        return {"stream_id": row["id"], **{name: row[name] for name in STATE_FIELDS}}

    @staticmethod
    def _save_state(db, row, **changes):
        state = {name: row[name] for name in STATE_FIELDS}
        state.update(changes)
        db.execute("UPDATE robocasa_streams SET cursor=?,status=?,sequence=?,epoch=?,active_attempt=?,"
                   "state_sha256=? WHERE id=?", (*[state[name] for name in STATE_FIELDS], digest(state), row["id"]))

    @staticmethod
    def _attempt(db, stream_id, attempt_id):
        row = db.execute("SELECT * FROM robocasa_attempts WHERE stream_id=? AND attempt_id=?",
                         (stream_id, attempt_id)).fetchone()
        if row is None:
            return None
        record = _checked_document(row["document"], row["sha256"], "attempt")
        if (record["token"]["attempt_id"] != row["attempt_id"] or record["token"]["stream_id"] != row["stream_id"]
                or record["token"]["case_index"] != row["case_index"]
                or record["begin_sequence"] != row["begin_sequence"]
                or record["completed"] != bool(row["completed"])
                or any(record[name] != value for name, value in record["token"].items())):
            raise LedgerError("Persisted attempt index changed")
        return record

    def bind(self, *, execution_id, seed, contract, model_sha256, runtime_sha256):
        """Freeze an authorized contract/model/runtime tuple for one selected seed."""
        _text(execution_id, "execution_id")
        _integer(seed, "seed", 0, 2**31 - 1)
        _hash(model_sha256, "model digest")
        _hash(runtime_sha256, "runtime digest")
        contract, cases = _contract(contract, seed)
        binding = {"schema": "robocasa-ledger-binding.v1", "execution_id": execution_id, "seed": seed,
                   "contract_sha256": contract["sha256"], "model_sha256": model_sha256,
                   "runtime_sha256": runtime_sha256, "cases_sha256": digest(cases),
                   "contract": {k: v for k, v in contract.items() if k != "cases"}}
        stream_id = "rca-" + digest([execution_id, seed])
        with self._connection(write=True) as db:
            old = db.execute("SELECT id FROM robocasa_streams WHERE id=?", (stream_id,)).fetchone()
            if old:
                _, previous, _ = self._row(db, stream_id)
                if previous != binding:
                    raise LedgerError("Execution contract/model/runtime binding is immutable")
            else:
                initial = {"cursor": 0, "status": "ready", "sequence": 0, "epoch": 0, "active_attempt": None}
                db.execute("INSERT INTO robocasa_streams(id,binding,binding_sha256,cases,state_sha256) VALUES(?,?,?,?,?)",
                           (stream_id, _json(binding), digest(binding), _json(cases), digest(initial)))
        return stream_id

    def context(self, stream_id):
        """Return one consistent frozen case list and current recovery context."""
        with self._connection() as db:
            db.execute("BEGIN")
            row, binding, cases = self._row(db, stream_id)
            last = db.execute("SELECT attempt_id FROM robocasa_attempts WHERE stream_id=? AND completed=1 "
                              "ORDER BY case_index DESC LIMIT 1", (stream_id,)).fetchone()
            active = None if row["active_attempt"] is None else self._attempt(db, stream_id, row["active_attempt"])
            return {**self._state(row), "binding": binding, "cases": cases, "active_attempt": active,
                    "last_completed": None if last is None else self._attempt(db, stream_id, last["attempt_id"])}

    def begin(self, stream_id, *, attempt_id, owner_id, expected_sequence):
        _text(attempt_id, "attempt_id")
        _text(owner_id, "owner_id")
        _integer(expected_sequence, "expected_sequence")
        request = {"owner_id": owner_id, "expected_sequence": expected_sequence}
        with self._connection(write=True) as db:
            row, _, cases = self._row(db, stream_id)
            old = self._attempt(db, stream_id, attempt_id)
            if old is not None:
                if old["begin_request"] != request:
                    raise LedgerError("Attempt ID reused for a different begin request")
                return old["token"]
            if row["sequence"] != expected_sequence:
                raise LedgerError("Stale expected sequence")
            if row["active_attempt"] is not None or row["status"] == "running":
                raise LedgerError("Stream already has an active attempt")
            if row["cursor"] >= len(cases) or row["status"] == "completed":
                raise LedgerError("Stream is completed")
            token = {"stream_id": stream_id, "case_index": row["cursor"],
                     "case_id": cases[row["cursor"]]["case_id"], "attempt_id": attempt_id,
                     "owner_id": owner_id, "epoch": row["epoch"] + 1, "nonce": uuid.uuid4().hex}
            record = {**token, "token": token, "begin_request": request, "begin_sequence": row["sequence"] + 1,
                      "status": "running", "completed": False, "outcome": None, "steps": None,
                      "success": None, "metadata": {}, "references": [], "final_sequence": None}
            db.execute("INSERT INTO robocasa_attempts VALUES(?,?,?,?,?,?,?)", (stream_id, attempt_id,
                       row["cursor"], record["begin_sequence"], 0, _json(record), digest(record)))
            self._save_state(db, row, status="running", sequence=row["sequence"] + 1,
                             epoch=row["epoch"] + 1, active_attempt=attempt_id)
            return token

    @staticmethod
    def _cached(db, stream_id, key, request):
        row = db.execute("SELECT * FROM robocasa_keys WHERE stream_id=? AND key=?", (stream_id, key)).fetchone()
        if row is None:
            return None
        if row["request_sha256"] != digest(request):
            raise LedgerError("Idempotency key reused for a different request")
        return _checked_document(row["response"], row["response_sha256"], "idempotency response")

    @staticmethod
    def _cache(db, stream_id, key, request, response):
        db.execute("INSERT INTO robocasa_keys VALUES(?,?,?,?,?)", (stream_id, key, digest(request),
                   _json(response), digest(response)))

    def _active(self, db, row, token):
        record = self._attempt(db, row["id"], token["attempt_id"])
        if (row["status"] != "running" or row["active_attempt"] != token["attempt_id"]
                or row["cursor"] != token["case_index"] or row["epoch"] != token["epoch"]
                or record is None or record["token"] != token or record["status"] != "running"):
            raise LedgerError("Stale or mismatched attempt token")
        return record

    @staticmethod
    def _save_attempt(db, record):
        token = record["token"]
        db.execute("UPDATE robocasa_attempts SET completed=?,document=?,sha256=? WHERE stream_id=? AND attempt_id=?",
                   (int(record["completed"]), _json(record), digest(record), token["stream_id"], token["attempt_id"]))

    def finish(self, token, *, outcome, steps, success, metadata=None, references=None, key):
        """Advance only a success or exact-horizon task failure; otherwise interrupt."""
        token = _token(token)
        _text(key, "idempotency key")
        if not isinstance(outcome, str) or outcome not in COMPLETED_OUTCOMES | INTERRUPTED_OUTCOMES:
            raise LedgerError("Invalid attempt outcome")
        _integer(steps, "steps", 0, 20_000)
        if type(success) is not bool or success != (outcome == "success"):
            raise LedgerError("Success flag contradicts the outcome")
        metadata, references = _metadata(metadata), _references(references)
        request = {"operation": "finish", "token": token, "outcome": outcome, "steps": steps,
                   "success": success, "metadata": metadata, "references": references}
        with self._connection(write=True) as db:
            row, _, cases = self._row(db, token["stream_id"])
            cached = self._cached(db, row["id"], key, request)
            if cached is not None:
                return cached
            record = self._active(db, row, token)
            horizon = cases[row["cursor"]]["max_steps"]
            if (steps > horizon or (outcome == "success" and steps == 0)
                    or (outcome == "task_failure" and steps != horizon)):
                raise LedgerError("Completed cases require success in 1..horizon or failure at exact horizon")
            complete = outcome in COMPLETED_OUTCOMES
            record.update(status="completed" if complete else "interrupted", completed=complete, outcome=outcome,
                          steps=steps, success=success, metadata=metadata, references=references,
                          final_sequence=row["sequence"] + 1)
            self._save_attempt(db, record)
            cursor = row["cursor"] + int(complete)
            status = ("completed" if cursor == len(cases) else "ready") if complete else "interrupted"
            self._save_state(db, row, cursor=cursor, status=status, sequence=row["sequence"] + 1, active_attempt=None)
            self._cache(db, row["id"], key, request, record)
            return record

    def recover(self, stream_id, *, abandoned_attempt_id, expected_sequence, key, reason):
        """Interrupt an abandoned attempt only after the caller fenced its process.

        The caller MUST hold an exclusive worker lease and verify that the old
        process exited. No database flag or elapsed timeout establishes that.
        Persisted/orphan output is not adopted as completion. Recovery keeps the
        cursor and invalidates its token; the next begin reruns the same case.
        """
        _text(abandoned_attempt_id, "abandoned_attempt_id")
        _integer(expected_sequence, "expected_sequence")
        _text(key, "idempotency key")
        _text(reason, "recovery reason", 2048)
        request = {"operation": "recover", "abandoned_attempt_id": abandoned_attempt_id,
                   "expected_sequence": expected_sequence, "reason": reason}
        with self._connection(write=True) as db:
            row, _, _ = self._row(db, stream_id)
            cached = self._cached(db, stream_id, key, request)
            if cached is not None:
                return cached
            if row["sequence"] != expected_sequence or row["active_attempt"] != abandoned_attempt_id:
                raise LedgerError("Recovery target or expected sequence changed")
            record = self._attempt(db, stream_id, abandoned_attempt_id)
            if record is None:
                raise LedgerError("Recovery attempt is missing")
            self._active(db, row, record["token"])
            record.update(status="interrupted", outcome="interrupted", success=False,
                          metadata={"reason": reason}, final_sequence=row["sequence"] + 1)
            self._save_attempt(db, record)
            self._save_state(db, row, status="interrupted", sequence=row["sequence"] + 1,
                             epoch=row["epoch"] + 1, active_attempt=None)
            response = {**self._state(row), "status": "interrupted", "sequence": row["sequence"] + 1,
                        "epoch": row["epoch"] + 1, "active_attempt": None}
            self._cache(db, stream_id, key, request, response)
            return response

    def _page(self, stream_id, *, offset, limit, completed):
        _integer(offset, "offset", 0)
        _integer(limit, "limit", 1, MAX_PAGE)
        with self._connection() as db:
            db.execute("BEGIN")
            self._row(db, stream_id)
            where = " AND completed=1" if completed else ""
            order = "case_index" if completed else "begin_sequence"
            rows = db.execute(f"SELECT attempt_id FROM robocasa_attempts WHERE stream_id=?{where} "
                              f"ORDER BY {order} LIMIT ? OFFSET ?", (stream_id, limit, offset)).fetchall()
            return [self._attempt(db, stream_id, row["attempt_id"]) for row in rows]

    def completed(self, stream_id, *, offset=0, limit=100):
        """Read completed attempts in official case order, at most 1000 per page."""
        return self._page(stream_id, offset=offset, limit=limit, completed=True)

    def attempts(self, stream_id, *, offset=0, limit=100):
        """Read all attempts in begin order, including interrupted attempts."""
        return self._page(stream_id, offset=offset, limit=limit, completed=False)
