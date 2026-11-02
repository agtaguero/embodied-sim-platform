"""Durable, ordered RoboTwin admission, separate from immutable metadata plans.

Use the existing platform SQLite file. The simulator remains the producer of
evidence; this module never infers an actual seed from a requested slot. Every
mutation needs a caller-generated idempotency key. A run token fences stale
workers, and unfinished candidates can only restart through explicit resume.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3


SEED_MAX = 2**32 - 1
SLOTS_PER_CONFIGURATION = 100
MAX_METADATA_BYTES = 8192
MAX_REFERENCES = 8
STAGES = ("candidate_started", "expert_validated", "evaluation_ready",
          "policy_prepared", "policy_reset", "rollout_started")
REJECTIONS = {"expert_unstable", "expert_error", "expert_invalid",
              "setup_unstable", "setup_error", "zero_action_error"}
HALTS = {"prepare_error", "reset_error", "instruction_error", "worker_error",
         "interrupted", "cancelled"}
IDENTITIES = ("protocol_sha256", "configuration_sha256", "model_sha256", "runtime_sha256")


class LedgerError(ValueError):
    """Invalid evidence, stale worker, or incompatible persisted binding."""


class LedgerLimitError(LedgerError):
    """An operational storage limit was reached; no candidate was skipped."""


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LedgerError("Ledger values must be finite JSON metadata") from exc


def _sha(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _text(value, label, limit=240):
    if not isinstance(value, str) or not value or len(value) > limit:
        raise LedgerError(f"{label} must be nonempty text of at most {limit} characters")
    return value


def _integer(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise LedgerError(f"{label} must be an integer in [{minimum},{maximum}]")
    return value


def _hash(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise LedgerError(f"{label} must be a SHA256 digest")
    return value


def _metadata(value):
    value = {} if value is None else value
    if not isinstance(value, dict) or len(_json(value).encode()) > MAX_METADATA_BYTES:
        raise LedgerError("Evidence must be a metadata object of at most 8192 bytes")
    return json.loads(_json(value))


def _references(value):
    value = [] if value is None else value
    if not isinstance(value, list) or len(value) > MAX_REFERENCES:
        raise LedgerError("At most eight artifact references may accompany an event")
    checked = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "size_bytes"}:
            raise LedgerError("Artifacts require path, sha256 and size_bytes; never inline trace data")
        path = _text(item["path"], "artifact path", 1024)
        if "\x00" in path:
            raise LedgerError("Invalid artifact path")
        checked.append({"path": path, "sha256": _hash(item["sha256"], "artifact digest"),
                        "size_bytes": _integer(item["size_bytes"], "artifact size", 0, 2**63 - 1)})
    return checked


def _token(value):
    if not isinstance(value, dict) or set(value) != {"stream_id", "candidate_seed", "attempt", "slot_index", "run_id"}:
        raise LedgerError("Invalid candidate token")
    _text(value["stream_id"], "stream_id")
    _text(value["run_id"], "run_id")
    _integer(value["candidate_seed"], "candidate_seed", 0, SEED_MAX)
    _integer(value["attempt"], "attempt", 1, 1_000_000)
    _integer(value["slot_index"], "slot_index", 0, SLOTS_PER_CONFIGURATION - 1)
    return dict(value)


class RoboTwinAdmissionLedger:
    """Append evidence and allocate one serial candidate per configuration stream.

    ``bind`` returns a stream_id. ``begin_candidate`` returns a worker token.
    Record completed stages in STAGES order, then finish with a native outcome.
    Caught rollout errors after one returned action are final counted failures.
    An administrative interrupt never claims whether an unacknowledged action
    happened: resume preserves its seed and creates a new attempt on next begin.
    """

    def __init__(self, database_path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS robotwin_admission_streams (
                    id TEXT PRIMARY KEY, binding TEXT NOT NULL, binding_sha256 TEXT NOT NULL,
                    next_seed INTEGER NOT NULL, next_slot INTEGER NOT NULL DEFAULT 0,
                    zero_action_streak INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'ready',
                    halt_reason TEXT, active_seed INTEGER, active_attempt INTEGER,
                    sequence INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS robotwin_admission_attempts (
                    stream_id TEXT NOT NULL REFERENCES robotwin_admission_streams(id),
                    candidate_seed INTEGER NOT NULL, attempt INTEGER NOT NULL, slot_index INTEGER NOT NULL,
                    run_id TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,
                    outcome TEXT, returned_actions INTEGER, success INTEGER, final_sequence INTEGER,
                    PRIMARY KEY(stream_id,candidate_seed,attempt));
                CREATE UNIQUE INDEX IF NOT EXISTS robotwin_admission_active
                    ON robotwin_admission_attempts(stream_id) WHERE status='running';
                CREATE TABLE IF NOT EXISTS robotwin_admission_slots (
                    stream_id TEXT NOT NULL REFERENCES robotwin_admission_streams(id),
                    slot_index INTEGER NOT NULL, candidate_seed INTEGER NOT NULL, attempt INTEGER NOT NULL,
                    success INTEGER NOT NULL, returned_actions INTEGER NOT NULL, outcome TEXT NOT NULL,
                    final_sequence INTEGER NOT NULL, PRIMARY KEY(stream_id,slot_index),
                    UNIQUE(stream_id,candidate_seed));
                CREATE TABLE IF NOT EXISTS robotwin_admission_events (
                    stream_id TEXT NOT NULL REFERENCES robotwin_admission_streams(id),
                    sequence INTEGER NOT NULL, created_at TEXT NOT NULL, kind TEXT NOT NULL,
                    document TEXT NOT NULL, sha256 TEXT NOT NULL, PRIMARY KEY(stream_id,sequence));
                CREATE INDEX IF NOT EXISTS robotwin_admission_begin_tokens
                    ON robotwin_admission_events(stream_id,
                        json_extract(document,'$.token.candidate_seed'),
                        json_extract(document,'$.token.attempt')) WHERE kind='candidate_started';
                CREATE TABLE IF NOT EXISTS robotwin_admission_keys (
                    stream_id TEXT NOT NULL REFERENCES robotwin_admission_streams(id),
                    key TEXT NOT NULL, request_sha256 TEXT NOT NULL, response TEXT NOT NULL,
                    PRIMARY KEY(stream_id,key));
            """)

    @contextmanager
    def _connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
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

    @staticmethod
    def _row(db, stream_id):
        row = db.execute("SELECT * FROM robotwin_admission_streams WHERE id=?", (stream_id,)).fetchone()
        if row is None:
            raise LedgerError("Unknown RoboTwin admission stream")
        if _sha(json.loads(row["binding"])) != row["binding_sha256"]:
            raise LedgerError("Persisted admission binding digest changed")
        return row

    @classmethod
    def _state(cls, db, stream_id):
        row = cls._row(db, stream_id)
        result = {key: row[key] for key in ("next_seed", "next_slot", "zero_action_streak", "status",
                  "halt_reason", "active_seed", "active_attempt", "sequence", "binding_sha256")}
        result.update(stream_id=stream_id, binding=json.loads(row["binding"]),
                      completed_slots=row["next_slot"], missing_slots=SLOTS_PER_CONFIGURATION - row["next_slot"])
        return result

    def bind(self, *, execution_id, configuration_id, eval_seed, protocol_sha256,
             configuration_sha256, model_sha256, runtime_sha256, max_steps,
             max_events=100_000):
        """Freeze one 100-slot stream; re-binding different identities is rejected."""
        eval_seed = _integer(eval_seed, "eval_seed", 0, 2**31 - 1)
        seed = _integer(100000 * (1 + eval_seed), "candidate start", 0, SEED_MAX)
        binding = {"schema": "robotwin-admission-binding.v1",
                   "execution_id": _text(execution_id, "execution_id"),
                   "configuration_id": _text(configuration_id, "configuration_id"), "eval_seed": eval_seed,
                   "slots": SLOTS_PER_CONFIGURATION, "candidate_seed_start": seed,
                   "candidate_seed_max": SEED_MAX, "max_steps": _integer(max_steps, "max_steps", 1, 100000),
                   "max_events": _integer(max_events, "max_events", 1, 1_000_000)}
        values = (protocol_sha256, configuration_sha256, model_sha256, runtime_sha256)
        binding.update({key: _hash(value, key) for key, value in zip(IDENTITIES, values)})
        stream_id = "rwa-" + _sha([execution_id, configuration_id, eval_seed])
        raw = _json(binding)
        with self._connection(write=True) as db:
            old = db.execute("SELECT binding FROM robotwin_admission_streams WHERE id=?", (stream_id,)).fetchone()
            if old and old["binding"] != raw:
                raise LedgerError("Configuration/protocol/model/runtime binding is immutable")
            if not old:
                db.execute("INSERT INTO robotwin_admission_streams(id,binding,binding_sha256,next_seed) VALUES(?,?,?,?)",
                           (stream_id, raw, _sha(binding), seed))
                self._event(db, stream_id, "bound", {"binding_sha256": _sha(binding)})
            return self._state(db, stream_id)

    def state(self, stream_id):
        with self._connection() as db:
            return self._state(db, stream_id)

    @staticmethod
    def _event_document(row):
        if row is None:
            raise LedgerError("Candidate evidence event is missing")
        document = json.loads(row["document"])
        if _sha(document) != row["sha256"]:
            raise LedgerError("Persisted admission event digest changed")
        return document

    def cursor_context(self, stream_id):
        """Read a consistent bounded recovery context, without scanning history.

        current_attempt is the cursor seed's latest attempt and carries its
        original begin_document (including start-RNG references). previous_finish
        is the most recent *advanced* candidate's finish document, with end-RNG
        references. An interrupted cursor never substitutes a later RNG snapshot
        for its own start state. Historical events without RNG evidence stay
        readable; the caller must reject recovery if required references are absent.
        """
        with self._connection() as db:
            db.execute("BEGIN")
            state = self._state(db, stream_id)

            def with_begin(row):
                if row is None:
                    return None
                result = dict(row)
                event = db.execute("""SELECT document,sha256 FROM robotwin_admission_events
                    WHERE stream_id=? AND kind='candidate_started'
                      AND json_extract(document,'$.token.candidate_seed')=?
                      AND json_extract(document,'$.token.attempt')=?""",
                    (stream_id, row["candidate_seed"], row["attempt"])).fetchone()
                result["begin_document"] = self._event_document(event)
                return result

            latest = db.execute("""SELECT * FROM robotwin_admission_attempts WHERE stream_id=?
                ORDER BY candidate_seed DESC,attempt DESC LIMIT 1""", (stream_id,)).fetchone()
            current = latest if latest is not None and latest["candidate_seed"] == state["next_seed"] else None
            previous = db.execute("""SELECT final_sequence FROM robotwin_admission_attempts
                WHERE stream_id=? AND candidate_seed<? AND status IN ('counted','rejected')
                ORDER BY candidate_seed DESC,attempt DESC LIMIT 1""", (stream_id, state["next_seed"])).fetchone()
            event = None if previous is None else db.execute(
                "SELECT document,sha256 FROM robotwin_admission_events WHERE stream_id=? AND sequence=?",
                (stream_id, previous["final_sequence"])).fetchone()
            return {"state": state, "latest_attempt": with_begin(latest),
                    "current_attempt": with_begin(current),
                    "previous_finish": None if previous is None else self._event_document(event)}

    @classmethod
    def _event(cls, db, stream_id, kind, document):
        row = cls._row(db, stream_id)
        if row["sequence"] >= json.loads(row["binding"])["max_events"]:
            raise LedgerLimitError("Admission event budget exhausted; candidate and slots are unchanged")
        sequence = row["sequence"] + 1
        body = {"kind": kind, **document}
        db.execute("INSERT INTO robotwin_admission_events VALUES(?,?,?,?,?,?)", (stream_id, sequence,
                   datetime.now(timezone.utc).isoformat(), kind, _json(body), _sha(body)))
        db.execute("UPDATE robotwin_admission_streams SET sequence=? WHERE id=?", (sequence, stream_id))
        return sequence

    def _mutate(self, stream_id, key, request, operation):
        _text(key, "idempotency key")
        request_sha = _sha(request)
        with self._connection(write=True) as db:
            self._row(db, stream_id)
            old = db.execute("SELECT * FROM robotwin_admission_keys WHERE stream_id=? AND key=?", (stream_id, key)).fetchone()
            if old:
                if old["request_sha256"] != request_sha:
                    raise LedgerError("Idempotency key was already used for a different request")
                return json.loads(old["response"])
            result = operation(db)
            db.execute("INSERT INTO robotwin_admission_keys VALUES(?,?,?,?)", (stream_id, key, request_sha, _json(result)))
            return result

    def begin_candidate(self, stream_id, *, run_id, key, slot_index=None, metadata=None, references=None,
                        expected_sequence=None):
        """Begin the cursor seed only; a later slot requires its completed prefix."""
        _text(run_id, "run_id")
        if slot_index is not None:
            _integer(slot_index, "slot_index", 0, SLOTS_PER_CONFIGURATION - 1)
        if expected_sequence is not None:
            _integer(expected_sequence, "expected_sequence", 0, 2**63 - 1)
        metadata, references = _metadata(metadata), _references(references)
        request = {"operation": "begin", "run_id": run_id, "slot_index": slot_index}
        # Keep old empty/default requests replayable under their original key.
        if metadata:
            request["metadata"] = metadata
        if references:
            request["references"] = references
        if expected_sequence is not None:
            request["expected_sequence"] = expected_sequence

        def operation(db):
            row = self._row(db, stream_id)
            if expected_sequence is not None and row["sequence"] != expected_sequence:
                raise LedgerError("Admission cursor sequence changed; reload the RNG recovery context before beginning")
            if row["status"] != "ready":
                raise LedgerError("Candidate cannot begin until the stream is ready (explicit resume may be required)")
            if slot_index is not None and slot_index != row["next_slot"]:
                raise LedgerError("Requested slot requires the preceding serial admission chain")
            if not 0 <= row["next_seed"] <= SEED_MAX:
                raise LedgerError("Candidate seed space is exhausted")
            attempt = db.execute("SELECT COALESCE(MAX(attempt),0)+1 FROM robotwin_admission_attempts WHERE stream_id=? AND candidate_seed=?",
                                 (stream_id, row["next_seed"])).fetchone()[0]
            token = {"stream_id": stream_id, "candidate_seed": row["next_seed"], "attempt": attempt,
                     "slot_index": row["next_slot"], "run_id": run_id}
            db.execute("INSERT INTO robotwin_admission_attempts(stream_id,candidate_seed,attempt,slot_index,run_id,stage,status) VALUES(?,?,?,?,?,?,'running')",
                       (stream_id, token["candidate_seed"], attempt, token["slot_index"], run_id, STAGES[0]))
            db.execute("UPDATE robotwin_admission_streams SET status='running',active_seed=?,active_attempt=? WHERE id=?",
                       (token["candidate_seed"], attempt, stream_id))
            self._event(db, stream_id, "candidate_started", {"token": token, "metadata": metadata, "references": references})
            return token

        return self._mutate(stream_id, key, request, operation)

    @classmethod
    def _active(cls, db, token):
        token = _token(token)
        row = cls._row(db, token["stream_id"])
        attempt = db.execute("SELECT * FROM robotwin_admission_attempts WHERE stream_id=? AND candidate_seed=? AND attempt=?",
                             (token["stream_id"], token["candidate_seed"], token["attempt"])).fetchone()
        if (row["status"] != "running" or row["active_seed"] != token["candidate_seed"]
                or row["active_attempt"] != token["attempt"] or attempt is None or attempt["status"] != "running"
                or attempt["run_id"] != token["run_id"] or attempt["slot_index"] != token["slot_index"]):
            raise LedgerError("Stale or already terminal candidate token")
        return row, attempt

    def record_stage(self, token, stage, *, key, metadata=None, references=None):
        """Record a completed stage, including immutable expert/instruction refs.

        Optional prepare_case errors swallowed by the official helper belong in
        policy_prepared metadata. Only errors escaping its boundary halt a run.
        """
        token = _token(token)
        if stage not in STAGES[1:]:
            raise LedgerError("Unknown completed admission stage")
        metadata, references = _metadata(metadata), _references(references)
        request = {"operation": "stage", "token": token, "stage": stage, "metadata": metadata, "references": references}

        def operation(db):
            _, attempt = self._active(db, token)
            if STAGES.index(stage) != STAGES.index(attempt["stage"]) + 1:
                raise LedgerError("Native admission stages must complete in their frozen order")
            if stage == "expert_validated" and (metadata.get("plan_success") is not True or metadata.get("check_success") is not True):
                raise LedgerError("Expert admission requires plan_success and check_success")
            db.execute("UPDATE robotwin_admission_attempts SET stage=? WHERE stream_id=? AND candidate_seed=? AND attempt=?",
                       (stage, token["stream_id"], token["candidate_seed"], token["attempt"]))
            self._event(db, token["stream_id"], "stage_completed", {"token": token, "stage": stage,
                         "metadata": metadata, "references": references})
            return self._state(db, token["stream_id"])

        return self._mutate(token["stream_id"], key, request, operation)

    def finish_candidate(self, token, outcome, *, key, returned_actions=0, success=False,
                         metadata=None, references=None, post_candidate_halt=None):
        """Finalize once, preserving counted failures as immutable slot results.

        returned_actions counts completed returns of take_action, even if the
        first raising call already moved physics. It is not take_action_cnt.
        """
        token = _token(token)
        if outcome not in REJECTIONS | HALTS | {"task_result", "rollout_error"}:
            raise LedgerError("Unknown native candidate outcome")
        _integer(returned_actions, "returned_actions", 0, 100000)
        if type(success) is not bool:
            raise LedgerError("success must be a boolean")
        if post_candidate_halt not in {None, "cleanup_error"}:
            raise LedgerError("Only cleanup_error may halt after a finalized candidate")
        metadata, references = _metadata(metadata), _references(references)
        request = {"operation": "finish", "token": token, "outcome": outcome, "returned_actions": returned_actions,
                   "success": success, "metadata": metadata, "references": references}
        if post_candidate_halt is not None:
            request["post_candidate_halt"] = post_candidate_halt

        def operation(db):
            row, attempt = self._active(db, token)
            binding = json.loads(row["binding"])
            if returned_actions > binding["max_steps"]:
                raise LedgerError("Returned actions exceed the frozen native horizon")
            if success and (outcome != "task_result" or returned_actions == 0):
                raise LedgerError("Native success requires a completed scored action")
            required = ("candidate_started" if outcome.startswith("expert_") else
                        "expert_validated" if outcome.startswith("setup_") else
                        "evaluation_ready" if outcome in {"prepare_error", "instruction_error"} else
                        "policy_prepared" if outcome == "reset_error" else
                        "rollout_started" if outcome in {"zero_action_error", "task_result", "rollout_error"} else None)
            if required is not None and attempt["stage"] != required:
                raise LedgerError("Outcome does not match the recorded native stage")
            if outcome in REJECTIONS and (returned_actions != 0 or success):
                raise LedgerError("Only uncounted zero-return candidates may be rejected")
            if outcome == "rollout_error" and (returned_actions == 0 or success):
                raise LedgerError("A caught rollout error consumes a failed slot only after a returned action")
            if outcome in HALTS and success:
                raise LedgerError("Interrupted/uncertain execution cannot claim success")
            if outcome in {"prepare_error", "reset_error", "instruction_error"} and returned_actions:
                raise LedgerError("An error before the rollout cannot claim returned actions")
            counted = outcome in {"task_result", "rollout_error"}
            streak = row["zero_action_streak"] + 1 if outcome == "zero_action_error" else (0 if counted else row["zero_action_streak"])
            next_slot = row["next_slot"] + int(counted)
            halted = outcome in HALTS or streak >= 5
            reason = "zero_action_limit" if streak >= 5 else outcome if outcome in HALTS else None
            # On the fifth zero-return exception upstream raises before seed++.
            next_seed = row["next_seed"] if halted else row["next_seed"] + 1
            status = "cancelled" if outcome == "cancelled" else "halted" if halted else "ready"
            if counted and next_slot == SLOTS_PER_CONFIGURATION:
                status = "complete"
            elif not halted and next_seed > SEED_MAX:
                status, reason = "halted", "seed_exhausted"
            if post_candidate_halt and reason is None:
                status, reason = "halted", post_candidate_halt
            sequence = self._event(db, token["stream_id"], "candidate_finished", {"token": token, "outcome": outcome,
                "returned_actions": returned_actions, "success": success, "counted": counted,
                "metadata": metadata, "references": references, "halt_reason": reason,
                "post_candidate_halt": post_candidate_halt})
            attempt_status = "counted" if counted else "rejected" if outcome in REJECTIONS else "interrupted"
            db.execute("UPDATE robotwin_admission_attempts SET status=?,outcome=?,returned_actions=?,success=?,final_sequence=? WHERE stream_id=? AND candidate_seed=? AND attempt=?",
                       (attempt_status, outcome, returned_actions, int(success), sequence,
                        token["stream_id"], token["candidate_seed"], token["attempt"]))
            if counted:
                db.execute("INSERT INTO robotwin_admission_slots VALUES(?,?,?,?,?,?,?,?)", (token["stream_id"], token["slot_index"],
                           token["candidate_seed"], token["attempt"], int(success), returned_actions, outcome, sequence))
            db.execute("UPDATE robotwin_admission_streams SET next_seed=?,next_slot=?,zero_action_streak=?,status=?,halt_reason=?,active_seed=NULL,active_attempt=NULL WHERE id=?",
                       (next_seed, next_slot, streak, status, reason, token["stream_id"]))
            return {"counted": counted, "candidate_status": attempt_status, "state": self._state(db, token["stream_id"])}

        return self._mutate(token["stream_id"], key, request, operation)

    def interrupt(self, stream_id, *, key, reason="interrupted", metadata=None):
        """Fence a stopped worker, after the owner proves its processes exited.

        A running candidate keeps the exact cursor seed. No missing result is
        interpreted as zero-action rejection. Call resume explicitly afterward.
        """
        if reason not in {"interrupted", "cancelled"}:
            raise LedgerError("Administrative stop must be interrupted or cancelled")
        metadata = _metadata(metadata)
        request = {"operation": "interrupt", "reason": reason, "metadata": metadata}

        def operation(db):
            row = self._row(db, stream_id)
            if row["status"] == "complete":
                raise LedgerError("A complete configuration cannot be interrupted")
            if row["status"] in {"halted", "cancelled"}:
                raise LedgerError("Stream is already stopped; preserve its original halt reason")
            sequence = self._event(db, stream_id, "administrative_stop", {"reason": reason, "metadata": metadata,
                                   "candidate_seed": row["active_seed"], "attempt": row["active_attempt"]})
            if row["active_seed"] is not None:
                db.execute("UPDATE robotwin_admission_attempts SET status='interrupted',outcome=?,final_sequence=? WHERE stream_id=? AND candidate_seed=? AND attempt=?",
                           (reason, sequence, stream_id, row["active_seed"], row["active_attempt"]))
            db.execute("UPDATE robotwin_admission_streams SET status=?,halt_reason=?,active_seed=NULL,active_attempt=NULL WHERE id=?",
                       ("cancelled" if reason == "cancelled" else "halted", reason, stream_id))
            return self._state(db, stream_id)

        return self._mutate(stream_id, key, request, operation)

    def resume(self, stream_id, *, key, metadata=None):
        """Explicitly retry an unfinished seed; never clear the zero-error streak."""
        metadata = _metadata(metadata)
        request = {"operation": "resume", "metadata": metadata}

        def operation(db):
            row = self._row(db, stream_id)
            if row["status"] not in {"halted", "cancelled"}:
                raise LedgerError("Only stopped, incomplete configurations may resume")
            if row["halt_reason"] in {"zero_action_limit", "seed_exhausted"}:
                raise LedgerError("The frozen protocol aborted this configuration; resume cannot bypass its limit")
            self._event(db, stream_id, "resumed", {"same_candidate_seed": row["next_seed"], "metadata": metadata})
            status = "complete" if row["next_slot"] == SLOTS_PER_CONFIGURATION else "ready"
            db.execute("UPDATE robotwin_admission_streams SET status=?,halt_reason=NULL WHERE id=?", (status, stream_id))
            return self._state(db, stream_id)

        return self._mutate(stream_id, key, request, operation)

    def events(self, stream_id, *, after=0, limit=100):
        _integer(after, "after", 0, 2**63 - 1)
        _integer(limit, "limit", 1, 200)
        with self._connection() as db:
            self._row(db, stream_id)
            rows = db.execute("SELECT * FROM robotwin_admission_events WHERE stream_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                              (stream_id, after, limit)).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["document"] = json.loads(item["document"])
                if _sha(item["document"]) != item["sha256"]:
                    raise LedgerError("Persisted admission event digest changed")
                result.append(item)
            return result

    def slots(self, stream_id, *, offset=0, limit=100):
        return self._page("robotwin_admission_slots", stream_id, "slot_index", offset, limit)

    def attempts(self, stream_id, *, offset=0, limit=100):
        return self._page("robotwin_admission_attempts", stream_id, "candidate_seed,attempt", offset, limit)

    def _page(self, table, stream_id, ordering, offset, limit):
        _integer(offset, "offset", 0, 2**63 - 1)
        _integer(limit, "limit", 1, 200)
        with self._connection() as db:
            self._row(db, stream_id)
            return [dict(row) for row in db.execute(f"SELECT * FROM {table} WHERE stream_id=? ORDER BY {ordering} LIMIT ? OFFSET ?",
                                                  (stream_id, limit, offset))]
