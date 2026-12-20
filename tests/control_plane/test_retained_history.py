"""Read real restored JSONL bytes and exercise the importer SQL with a disposable local database."""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

import pytest

from local_platform.migration import __main__ as cli, importer
from local_platform.migration.snapshot import capture, encoded, read_manifest, verify_snapshot
from local_platform.persistence.freeze import MARKER
from scripts.dev.compare_migration_snapshots import compare
from tests.cluster_execution import test_executor as cluster


base_rig = cluster.rig


def source(root, value):
    root.mkdir(exist_ok=True)
    with closing(sqlite3.connect(root / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    with closing(sqlite3.connect(root / "execution-capacity.sqlite3")) as db, db:
        db.execute("CREATE TABLE capacity_config(singleton INTEGER PRIMARY KEY, payload TEXT)")
        db.execute("INSERT INTO capacity_config VALUES(1, ?)", (value,))


@pytest.fixture
def recovered(tmp_path):
    before, restored, vault = [tmp_path / p for p in ("before", "restored", "old-vault")]
    source(before, "prior")
    previous = capture(before, vault)
    source(restored, "later")
    # Older restore-legacy roots only have the JSONL file. Require an independently pinned inventory.
    archive = restored / "migration-history"
    archive.mkdir()
    name = previous["history"]["capacity"]["snapshot"]
    (archive / name).write_bytes((vault / name).read_bytes())
    return restored, vault, previous, tmp_path / "new-vault"


class Target(sqlite3.Connection):
    def execute(self, statement, parameters=()):
        statement = statement.replace("document::jsonb->>'attempt_id'", "json_extract(document, '$.attempt_id')")
        return super().execute(statement.replace("%s", "?").replace("sim_platform.", ""), parameters)


def test_real_retired_attempt_survives_two_hops_with_no_new_local_history(tmp_path, base_rig):
    from local_platform.cluster_execution.ledger.history import retired_attempt
    from local_platform.cluster_execution.store import AttemptStore
    from local_platform.migration.history import preserve

    prior, vault = tmp_path / "first", tmp_path / "first-vault"
    source(prior, "prior")
    request = base_rig.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=base_rig.profile.id)
    with closing(AttemptStore(prior)) as store:
        item = store.create(scope="migration", run_id="previous", namespace="tests", request=request)
        credential = store.worker_token(item["attempt_id"])
        initial = store.cancel(item["attempt_id"])
    original = record = capture(prior, vault)
    for generation in ("second", "third"):
        restored = tmp_path / generation
        restored.mkdir()
        with closing(sqlite3.connect(restored / "platform.sqlite3")) as db:
            db.execute("PRAGMA user_version=1")
        assert preserve(vault, restored, record)
        destination = tmp_path / (generation + "-vault")
        record = capture(restored, destination, history_from=(vault, record["sha256"]))
        assert not record["history"] and list(record["retained_history"]) == [original["source_id"]]
        assert not (restored / "cluster-attempts.sqlite3").exists()
        vault = destination
        verify_snapshot(vault, record)
    # Execute both the write and public detail queries. Only the PG view/placeholder syntax is adapted.
    with closing(sqlite3.connect(":memory:", factory=Target)) as db:
        db.executescript("""
            CREATE TABLE historical_records(source_id,domain,collection,key,document,digest,
                PRIMARY KEY(source_id,domain,collection,key));
            CREATE VIEW historical_attempts AS
                SELECT source_id,document,digest,json_extract(document, '$.attempt_id') AS attempt_id,
                       json_extract(document, '$.fencing_token') AS fencing_token
                FROM historical_records WHERE domain='cluster' AND collection='remote_attempts';
        """)
        importer.copy_history(db, vault, record)
        saved = retired_attempt(db, attempt_id=item["attempt_id"])
        assert saved == dict(initial, historical_source_id=original["source_id"], historical_qualifications=[])
        assert not any(credential in text for text, in db.execute("SELECT document FROM historical_records"))


def check_import(vault, manifest, expected):
    with closing(sqlite3.connect(":memory:", factory=Target)) as db:
        db.execute("""CREATE TABLE historical_records(source_id,domain,collection,key,document,digest,
                      PRIMARY KEY(source_id,domain,collection,key))""")
        for _ in range(2):
            with db:
                importer.copy_history(db, vault, manifest)
            rows = db.execute("SELECT source_id, document, digest FROM historical_records").fetchall()
            assert all(sha256(doc.encode()).hexdigest() == ident for _, doc, ident in rows)
            assert len(rows) == len(expected)
            assert {k: json.loads(v)["payload"] for k, v, _ in rows} == expected


def test_snapshot_never_silently_discards_a_retired_archive(recovered):
    root, prior, previous, dest = recovered
    with pytest.raises(ValueError, match="history-from"):
        capture(root, dest)
    assert not (root / MARKER).exists() and not (dest / "snapshot.json").exists()
    assert (root / "migration-history/capacity-history.jsonl").read_bytes() == (prior / "capacity-history.jsonl").read_bytes()


def test_same_collection_and_primary_key_keep_each_generation_separate(recovered, tmp_path, capsys):
    from local_platform.migration.history import preserve

    root, prior, previous, dest = recovered
    cli.main(["snapshot", "--source", str(root), "--vault", str(dest),
              "--history-from", str(prior), previous["sha256"]])
    report = json.loads(capsys.readouterr().out)
    current = read_manifest(dest)
    assert report["retained_history_rows"] == 1 and report["snapshot_sha256"] == current["sha256"]
    assert current["schema"] == "sim-platform-domain-snapshot.v2"
    assert current == capture(root, dest, history_from=(prior, previous["sha256"]))
    verify_snapshot(dest, current)
    old_id, new_id = previous["source_id"], current["source_id"]
    item = current["retained_history"][old_id]
    assert item["snapshot_sha256"] == previous["sha256"]
    assert (dest / item["history"]["capacity"]["snapshot"]).read_bytes() == (prior / "capacity-history.jsonl").read_bytes()
    check_import(dest, current, {old_id: "prior", new_id: "later"})
    diff = compare(prior, previous["sha256"], dest, current["sha256"])
    assert diff["after"]["history_rows"] == 2 and diff["after"]["retained_history_rows"] == 1
    assert diff["history"]["changed"] == ["capacity"]
    assert old_id not in json.dumps(diff) and new_id not in json.dumps(diff)
    final, last = tmp_path / "again", tmp_path / "last"
    source(final, "final")
    assert preserve(dest, final, current)
    archived = capture(final, last, history_from=(dest, current["sha256"]))
    assert set(archived["retained_history"]) == {old_id, new_id}
    verify_snapshot(last, archived)
    assert not any(name.startswith(old_id + "-" + old_id) for name in (x.name for x in last.iterdir()))
    check_import(last, archived, {old_id: "prior", new_id: "later", archived["source_id"]: "final"})


@pytest.mark.parametrize("damage", [
    "bad-digest", "missing", "extra", "same-size", "source", "symlink", "archive-link", "lost-archive",
    "corrupt-vault", "receipt-link", "wrong-directory", "source-vault-link",
])
def test_missing_or_changed_history_never_publishes_or_freezes(recovered, damage):
    root, prior, previous, dest = recovered
    pin = previous["sha256"]
    archive = root / "migration-history"
    path = archive / "capacity-history.jsonl"
    receipt = root / "migration-history-source.json"
    parent = {"source_id": previous["source_id"], "snapshot_sha256": pin}
    receipt.write_text(json.dumps(parent))
    if damage == "bad-digest":
        pin = "a" * 64
    elif damage == "missing":
        path.unlink()
    elif damage == "extra":
        (archive / "leftover").write_bytes(b"old")
    elif damage == "same-size":
        path.write_bytes(path.read_bytes().replace(b"prior", b"other"))
    elif damage == "source":
        receipt.write_text(json.dumps(dict(parent, source_id=str(uuid4()))))
    elif damage in {"symlink", "archive-link", "receipt-link"}:
        item = {"symlink": path, "archive-link": archive, "receipt-link": receipt}[damage]
        item.symlink_to(item.rename(root / "redirect"), target_is_directory=item == archive)
    elif damage == "lost-archive":
        archive.rename(root / "old")
    elif damage == "wrong-directory":
        prior = root
    elif damage == "source-vault-link":
        link = root.parent / "link"
        link.symlink_to(prior, target_is_directory=True)
        prior = link
    else:
        (prior / "snapshot.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        capture(root, dest, history_from=(prior, pin))
    assert not (root / MARKER).exists()
    assert not (dest / "snapshot.json").exists()
    assert not dest.exists() or not list(dest.iterdir())


@pytest.mark.parametrize("damage", ["outside", "overlap", "unknown", "downgrade", "digest", "size", "rows", "parent", "missing", "malformed"])
def test_retained_streams_must_keep_a_closed_source_qualified_inventory(recovered, damage):
    root, prior, previous, dest = recovered
    current = capture(root, dest, history_from=(prior, previous["sha256"]))
    parent = current["retained_history"][previous["source_id"]]
    entry = parent["history"]["capacity"]
    if damage == "outside":
        entry["snapshot"] = "../capacity-history.jsonl"
    elif damage == "overlap":
        current["retained_history"][current["source_id"]] = parent
    elif damage == "unknown":
        parent["history"]["unregistered"] = entry
    elif damage == "downgrade":
        current["schema"] = previous["schema"]
    elif damage == "digest":
        parent["snapshot_sha256"] = "bad"
    elif damage == "size":
        entry["bytes"] = True
    elif damage == "parent":
        current["history_parent"]["snapshot_sha256"] = "0" * 64
    elif damage == "missing":
        del entry["count"]
    elif damage == "malformed":
        parent["history"] = True
    else:
        entry["count"] = -1
    current.pop("sha256")
    current["sha256"] = sha256(encoded(current)).hexdigest()
    (dest / "snapshot.json").write_bytes(encoded(current))
    with pytest.raises(ValueError):
        verify_snapshot(dest, read_manifest(dest))


def test_historical_bytes_checked_on_replay_and_import(recovered):
    root, prior, previous, dest = recovered
    current = capture(root, dest, history_from=(prior, previous["sha256"]))
    old = current["retained_history"][previous["source_id"]]["history"]["capacity"]
    member = dest / old["snapshot"]
    member.write_bytes(member.read_bytes().replace(b"prior", b"other"))
    with pytest.raises(ValueError, match="bytes changed"):
        capture(root, dest, history_from=(prior, previous["sha256"]))
    with pytest.raises(ValueError, match="bytes changed"):
        check_import(dest, current, {})
