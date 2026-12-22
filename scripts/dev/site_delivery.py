"""One local release writer per site, including across different XDG_RUNTIME_DIRs."""

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

if __package__:
    from . import plan_image_updates as updates, release_inventory as inventory
else:
    import plan_image_updates as updates
    import release_inventory as inventory


MARKER = "delivery.json"
PREPARED = "prepared-site-journal.json"
MAIN = "refs/heads/main"
INITIAL = "0" * 64
SCHEMA = "sim-platform-local-delivery.v1"


def site_key(directory):
    return sha256(os.fsencode(directory)).hexdigest()


@contextmanager
def writer(directory):
    """Serialize cooperating local commands on this directory's inode, through promotion and cleanup."""
    directory = Path(directory)
    if directory != directory.resolve():
        raise ValueError("Use an ordinary absolute site state directory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(descriptor), directory.stat(follow_symlinks=False)):
            raise ValueError("Site directory changed while acquiring the publication lock")
        yield
    finally:
        os.close(descriptor)


def unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous duplicate JSON key in site ledger or handoff")
    return fields


def current_main(root, expected):
    try:
        actual = updates.git(root, "show-ref", "--verify", "--hash", MAIN).decode().strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError("No local refs/heads/main to review") from exc
    if not re.fullmatch(r"[0-9a-f]{40}", expected) or actual != expected:
        raise ValueError("Expected the current full local main commit")
    return actual


def accepted_ledger(path, *, pending_plan=None):
    if (path.name != "releases.json" or path != path.resolve() or not path.is_file()):
        raise ValueError("Use the absolute ordinary accepted releases.json at the site")
    pending = path.with_name("pending.json")
    try:
        pending.lstat()
    except FileNotFoundError:
        if pending_plan is not None:
            raise ValueError("Expected the same pending site delivery")
        # Confirmation removes pending before the overlay and its cleanup receipt.
        if os.path.lexists(path.with_name(PREPARED)):
            raise ValueError("Reconcile the previous site journal receipt before planning another update")
    else:
        if pending_plan is None:
            raise ValueError("Site has a pending release. Reconcile it before planning another update")
        if (pending != pending.resolve() or not pending.is_file() or not re.fullmatch(r"[0-9a-f]{64}", pending_plan)):
            raise ValueError("Expected a pinned local site journal")
        journal = json.loads(pending.read_bytes(), object_pairs_hook=unique)
        if not isinstance(journal, dict) or journal.get("deliveryPlanSha256") != pending_plan:
            raise ValueError("Another site delivery is pending")
    raw = path.read_bytes()
    state = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(state, dict):
        raise ValueError("Expected a site release ledger")
    return state, sha256(raw).hexdigest()


def _read(directory):
    path = directory / MARKER
    if not os.path.lexists(path):
        return None, INITIAL
    if path != path.resolve() or not path.is_file() or path.stat().st_size > 4096:
        raise ValueError("Expected an ordinary site delivery marker")
    raw = path.read_bytes()
    record = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(record, dict)
            or set(record) != {"schema", "site_sha256", "action", "revision", "state_sha256",
                               "source_commit", "previous_sha256"}
            or record["schema"] != SCHEMA or record["site_sha256"] != site_key(directory)
            or record["action"] not in ("rollback", "withdraw", "resume")
            or not isinstance(record["revision"], str) or not inventory.REVISION.fullmatch(record["revision"])
            or any(not isinstance(record[k], str) or not re.fullmatch(r"[a-f0-9]{64}", record[k])
                   for k in ("state_sha256", "previous_sha256"))
            or (record["action"] == "resume" and
                (not isinstance(record["source_commit"], str) or not re.fullmatch("[0-9a-f]{40}", record["source_commit"])))
            or (record["action"] != "resume" and record["source_commit"] is not None)):
        raise ValueError("Invalid site delivery marker")
    return record, sha256(raw).hexdigest()


def epoch(directory):
    record, digest = _read(directory)
    if record and record["action"] != "resume":
        raise ValueError("Local updates paused after " + record["action"] + ". Review the site before resume-updates")
    return digest


def _record(directory, action, revision, previous, state_hash, source=None):
    path = directory / MARKER
    if _read(directory)[1] != previous:
        raise ValueError("The delivery marker changed during the operation")
    inventory.write(path, dict(schema=SCHEMA, site_sha256=site_key(directory), action=action, revision=revision,
                               source_commit=source, state_sha256=state_hash, previous_sha256=previous))
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def pause(directory, action, revision):
    """Leave the new delivery epoch blocked until an explicit, pinned resume."""
    if action not in ("rollback", "withdraw") or not inventory.REVISION.fullmatch(revision):
        raise ValueError("Invalid delivery pause")
    record, previous = _read(directory)
    if record and record["action"] == action and record["revision"] == revision:
        return
    state_hash = sha256((directory / "releases.json").read_bytes()).hexdigest()
    _record(directory, action, revision, previous, state_hash)


def resume(root, directory, catalog, *, commit, revision, state_hash, paused_hash):
    # The caller holds writer(). This does not build, promote or cancel any release.
    record, previous = _read(directory)
    if not record or record["action"] == "resume" or previous != paused_hash:
        raise ValueError("Supply the exact current paused delivery marker")
    state, checksum = accepted_ledger(directory / "releases.json")
    inventory.validate(state, catalog)
    if checksum != state_hash or state["current"]["revision"] != revision:
        raise ValueError("Review the current accepted revision and site ledger before resuming")
    current_main(root, commit)
    _record(directory, "resume", revision, previous, checksum, commit)
    return epoch(directory)
