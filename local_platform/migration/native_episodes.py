"""Preserve interrupted native attempts as display evidence, never as process state."""

import json
from pathlib import Path
import re

from local_platform.native.serde import canonical, digest
from local_platform.persistence.domain import has_table
from .files import file_stamp, walk_sources


_PROCESS_FILE = re.compile(
    r"runs/[0-9a-f]{16}/native/(?:policy-ready\.(?:json|tmp)|policy-processes\.json|"
    r"(?:policy-)?processes\.json\.(?:[0-9]+\.tmp|[0-9a-f]{32}\.cleanup\.json(?:\.worker\.json)?))"
)


def sources(root):
    # Filter new SQLite captures only. Existing vaults must still verify and restore verbatim.
    for path, kind in walk_sources(root):
        if path.parent.name != "native" or not _PROCESS_FILE.fullmatch(path.relative_to(root).as_posix()):
            yield path, kind


def _attempts(db):
    for namespace in ("libero", "robotwin_serial", "simpler", "maniskill", "robodojo"):
        if not has_table(db, namespace + "_stream_runs"):
            continue
        rows = db.execute(f"""SELECT r.id,r.status,r.payload,s.execution_id,s.stream_id FROM runs r
            JOIN {namespace}_stream_runs s ON s.run_id=r.id AND s.status=r.status AND s.run_deleted=0
            WHERE r.status IN ('failed','cancelled')""")
        for identifier, status, payload, execution, stream in rows:
            run = json.loads(payload)
            if (re.fullmatch("[a-f0-9]{16}", identifier) and run.get("id") == identifier
                    and run.get("status") == status and run.get("source_kind") == namespace + "_native"
                    and run.get(namespace + "_execution_id") == execution
                    and run.get(namespace + "_stream_id") == stream and not (run.get("result") or {}).get("cases")):
                yield run


def _videos(root, row, prefix, clips):
    for camera, video in row["videos"].items():
        path = video.get("path")
        if (not isinstance(camera, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", camera)
                or not isinstance(path, str) or "\\" in path or Path(path).is_absolute()
                or ".." in Path(path).parts or Path(path).as_posix() != path):
            continue
        item = clips.get(prefix + path)
        if not item:
            continue
        # Journal checksums are authoritative. Other evaluators expose only finalized
        # clips, whose exact identity is already measured by the snapshot transfer.
        identity = {"sha256": item["sha256"], "size_bytes": item["bytes"]}
        if "video" in row and (any(video.get(k) != v for k, v in identity.items())
                               or (root / item["path"]).lstat().st_nlink != 1):
            continue
        yield camera, {"path": path, **identity}


def archives(root, db, records, owners):
    """Use the frozen stream ledger and live reader together. The registry stays local."""
    clips = None
    for run in _attempts(db):
        prefix = f"runs/{run['id']}/native/"
        registry = prefix + "processes.json"
        try:
            stamp = file_stamp((root / registry).lstat())
        except FileNotFoundError:
            continue
        from local_platform.runs.live_episodes import ARCHIVE, ARCHIVE_LIMIT, archive_binding, completed_rows
        if clips is None:
            clips = {r["path"]: r for r in records if r["path"].startswith("runs/") and r["path"].endswith(".mp4")}
            existing = {r["path"] for r in records if r["path"].endswith("/" + ARCHIVE)}
        if prefix + ARCHIVE in existing:
            raise ValueError("Conflicting live and archived episode evidence")
        episodes = []
        incomplete = False
        try:
            for row in completed_rows(root / "runs", run):
                episode = {key: row[key] for key in ("task_id", "episode_index", "success")}
                episodes.append({**episode, "videos": dict(_videos(root, row, prefix, clips))})
        except FileNotFoundError:
            continue
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            incomplete = True
        if not episodes:
            continue
        evidence = {"episodes": episodes, "incomplete": incomplete}
        document = {"binding": archive_binding(run, digest(evidence)), "evidence": evidence}
        if len(canonical(document)) > ARCHIVE_LIMIT:
            raise ValueError("Archived episode history exceeds the reader's size limit")
        owners[registry] = stamp
        yield prefix + ARCHIVE, document
