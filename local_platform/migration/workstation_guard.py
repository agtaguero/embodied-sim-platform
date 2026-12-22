"""Enroll, recover or verify single-volume workstation storage admission. No role changes."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from local_platform.cluster_execution.models import resource_quantity
from local_platform.persistence.freeze import ordinary_path
from local_platform.persistence.postgres import connect, require_schema

ACTIVE = ("node", "postgres", "objects", "controller")


def quantity(value):
    amount = resource_quantity(value)
    if amount < 1 or int(amount) != amount:
        raise ValueError("Expected a positive whole count or storage quantity")
    return int(amount)


def _layout(path, digest):
    def unique(entries):
        obj = dict(entries)
        if len(obj) != len(entries):
            raise ValueError("Duplicate storage layout key")
        return obj

    path = ordinary_path(path, strict=True)
    if not path.is_file() or path.stat().st_size > 1024**2:
        raise ValueError("Expected an ordinary storage layout of at most one MiB")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("Storage layout changed")
    return json.loads(raw, object_pairs_hook=unique)


@dataclass(frozen=True)
class Guard:
    volume: UUID
    stop: int
    warning: int
    heartbeat: int

    @classmethod
    def from_layout(cls, layout, heartbeat):
        if layout["schema"] != "sim-platform-workstation-storage.v1":
            raise ValueError("Expected a workstation layout")
        if type(heartbeat) is not int or not 1 <= heartbeat <= 3600:
            raise ValueError("Heartbeat must be 1 to 3600 seconds")
        name = layout["ephemeral"]
        zones = layout["growth"]
        if any(zones[key]["volume"] != name for key in ACTIVE):
            raise ValueError("The single guard requires one filesystem for all active pilot storage")
        volume = layout["volumes"][name]
        backup = layout["volumes"][zones["backup"]["volume"]]
        primary, secondary = (UUID(v["uuid"]) for v in (volume, backup))
        if primary == secondary or not primary.int or not secondary.int:
            raise ValueError("Use distinct primary and backup UUIDs")
        for spec in (volume, backup):
            if not quantity(spec["stop"]) <= quantity(spec["warning"]) < 2**63:
                raise ValueError("Expected ordered storage thresholds within PostgreSQL bigint")
        return cls(primary, quantity(volume["stop"]), quantity(volume["warning"]), heartbeat)


def replacement_for_restore(db, previous_uuid, layout, digest):
    """Check a pinned disk replacement inside the final, locked recovery transaction."""
    row = db.execute(
        """SELECT expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds
             FROM workstation_storage_guard WHERE singleton FOR UPDATE"""
    ).fetchone()
    if not row or row[0] != UUID(previous_uuid):
        raise ValueError("Expected the enrolled frozen volume before replacing storage")
    target = Guard.from_layout(_layout(layout, digest), row[3])
    if target.volume == row[0]:
        raise ValueError("Omit the replacement option when restoring to the same volume")
    if (target.stop, target.warning) != row[1:3]:
        raise ValueError("Volume replacement cannot change the frozen storage thresholds")
    return {"previous_uuid": str(row[0]), "expected_uuid": str(target.volume), "layout_sha256": digest}


def review(credential, instance, guard, *, enroll_empty=False):
    """Enrollment never writes a measurement. Only the monitor can supply a heartbeat."""
    from .importer import _require_unused_business_target

    expected = (guard.volume, guard.stop, guard.warning, guard.heartbeat)
    with connect(credential) as db, db.transaction():
        if not enroll_empty:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        require_schema(db)
        row = db.execute(
            "SELECT instance_id,state,source_id,snapshot_sha256 FROM domain_authority WHERE singleton"
            + (" FOR UPDATE" if enroll_empty else "")
        ).fetchone()
        if not row or row[0] != instance:
            raise ValueError("Pilot database instance differs")
        _, state, source, snapshot = row
        inserted = False
        if enroll_empty:
            if state != "EMPTY":
                raise ValueError("Only an empty pilot can enroll a volume")
            _require_unused_business_target(db, source, snapshot)
            inserted = bool(db.execute(
                """INSERT INTO workstation_storage_guard(expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds)
                   VALUES(%s,%s,%s,%s) ON CONFLICT(singleton) DO NOTHING RETURNING singleton""", expected
            ).fetchone())
        elif state != "ACTIVE":
            raise ValueError("An active pilot database is required")
        stored = db.execute(
            """SELECT expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds,
                      observed_uuid,available_bytes,observed_at,storage_admission_open()
                 FROM workstation_storage_guard WHERE singleton"""
        ).fetchone()
        if not stored or stored[:4] != expected:
            raise ValueError("Missing or different workstation storage guard")
        actual, available, observed, opened = stored[4:]
        if enroll_empty:
            if opened or any(v is not None for v in (actual, available, observed)):
                raise ValueError("An empty pilot guard must start closed and unobserved")
        elif not opened or actual != guard.volume or available is None or available < guard.stop:
            raise ValueError("Expected a fresh heartbeat on the enrolled volume at or above the stop threshold")
        return dict(state=state, inserted=inserted, storage_admission_open=opened,
                    available_bytes=available, below_warning=available < guard.warning if opened else None,
                    heartbeat_seconds=guard.heartbeat, deployed=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--layout", required=True, nargs=2, metavar=("ABSOLUTE_JSON", "SHA256"))
    parser.add_argument("--instance", type=UUID, required=True)
    parser.add_argument("--heartbeat-seconds", type=int, required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--enroll-empty", action="store_true", help="Insert only on the named unused EMPTY authority")
    args = parser.parse_args(argv)
    try:
        guard = Guard.from_layout(_layout(*args.layout), args.heartbeat_seconds)
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError, OSError):
        parser.error("Check the pinned two-volume layout, thresholds and heartbeat interval")
    import psycopg
    try:
        result = review(args.credential_file, args.instance, guard, enroll_empty=args.enroll_empty)
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    except (OSError, psycopg.Error) as exc:
        parser.error(f"Cannot verify the selected pilot database ({type(exc).__name__})")
    print(json.dumps(dict(result, layout_sha256=args.layout[1]), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
