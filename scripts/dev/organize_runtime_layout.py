#!/usr/bin/env python3
"""Journaled, offline relocation of installed runtimes; preview by default.

This changes installation paths, never model manifests, frozen plans or evidence.
Stop platform/worker/install processes before apply. Retain the journal until
native validation and new execution qualifications have completed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

ENVIRONMENTS = (
    "libero", "libero-pi05-official", "maniskill", "robocasa", "robotwin",
    "simpler", "isaaclab", "robodojo", "policy-pi05", "policy-groot17",
    "policy-oft", "policy-pi05-robocasa", "policy-robodojo-pi05",
    "generation-libero", "generation-maniskill", "generation-robocasa",
    "generation-robocasa-mimicgen", "protobuf-build", "oft-converter",
)
SOURCES = (
    "libero-source", "libero-pi05-official-source", "robocasa-source",
    "robocasa-robosuite-source", "robocasa-robomimic-source",
    "robocasa-mimicgen-source", "robotwin-source", "robotwin-curobo-source",
    "simpler-source", "isaaclab-source", "robodojo-source", "openpi-source",
    "openpi-robocasa-source", "groot17-source", "oft-source",
    "oft-transformers-source", "maniskill-ppo-source",
)
OVERLAYS = ("benchmark-rpc", "oft-converter-extra")


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def identity(path):
    s = path.lstat()
    return {"device": s.st_dev, "inode": s.st_ino, "mode": s.st_mode,
            "size": s.st_size, "mtime_ns": s.st_mtime_ns}


def atomic(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def mapping(root):
    return {str(root / ".runtimes" / name): str(root / ".runtimes" / group / name)
            for group, names in (("envs", ENVIRONMENTS), ("sources", SOURCES),
                                 ("overlays", OVERLAYS)) for name in names}


def mapped(path, replacements):
    value = str(path)
    for old, new in sorted(replacements.items(), key=lambda item: -len(item[0])):
        if value == old or value.startswith(old + "/"):
            return Path(new + value[len(old):])
    return Path(value)


def replace_text(data, replacements):
    if b"\0" in data:
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    # Every old name is replaced once. Longest first prevents prefix collisions.
    for old, new in sorted(replacements.items(), key=lambda item: -len(item[0])):
        import re
        text = re.sub(re.escape(old) + r"(?=$|[/\s\"'\\:;,)}\]])", lambda _: new, text)
    return text.encode()


def safe_parents(path, root):
    path.relative_to(root)
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError(f"Linked destination parent: {parent}")


def installation_text(path, environment):
    relative = path.relative_to(environment)
    return (path.name == "pyvenv.cfg" or relative.parts[0] == "bin"
            or path.suffix in (".pth", ".egg-link", ".pc", ".la")
            or path.name.startswith("__editable__") and path.suffix == ".py"
            or path.name in ("sitecustomize.py", "direct_url.json")
            or relative == Path("generation-runtime.json"))


def build_plan(root):
    root = root.resolve(strict=True)
    if not (root / ".sim-platform-root").is_file():
        raise ValueError("Missing project root marker")
    replacements = mapping(root)
    moves, edits, links = [], [], []
    runtime_root = root / ".runtimes"
    recognized = set(ENVIRONMENTS + SOURCES + OVERLAYS) | {"envs", "sources", "overlays", "python", "assets", "tools"}
    unknown = sorted(p.name for p in runtime_root.iterdir() if p.name not in recognized and not p.name.startswith("."))
    if unknown:
        raise ValueError(f"Unclassified runtime entries: {unknown}")
    for old, new in replacements.items():
        source, destination = Path(old), Path(new)
        if not source.exists() and not source.is_symlink():
            continue
        safe_parents(destination, root)
        if destination.exists() or destination.is_symlink():
            raise ValueError(f"Destination already exists: {destination}")
        if source.is_symlink():
            # Virtual-environment aliases are isolated by the companion tool first.
            raise ValueError(f"Materialize or explicitly retire environment alias before relocation: {source}")
        moves.append({"source": old, "destination": new, "identity": identity(source)})
    environments = [root / ".venv"] + [root / ".runtimes" / name for name in ENVIRONMENTS]
    # Sources are immutable. Only installation metadata and environment links
    # are rewritten. Native import probes detect any unsupported embedded path.
    for environment in environments:
        if not environment.is_dir() or environment.is_symlink():
            continue
        for parent, directories, files in os.walk(environment, followlinks=False):
            directories[:] = [name for name in directories if name != "__pycache__"]
            for name in directories + files:
                path = Path(parent) / name
                target_path = mapped(path, replacements)
                if path.is_symlink():
                    before = os.readlink(path)
                    old_target = Path(os.path.abspath(path.parent / before))
                    new_target = mapped(old_target, replacements)
                    after = str(new_target) if os.path.isabs(before) else os.path.relpath(new_target, target_path.parent)
                    if before != after:
                        links.append({"source": str(path), "destination": str(target_path),
                                      "before": before, "after": after, "identity": identity(path)})
                elif path.is_file() and installation_text(path, environment):
                    if path.stat().st_size > 16 * 1024 * 1024:
                        continue
                    before = path.read_bytes()
                    after = replace_text(before, replacements)
                    if before != after:
                        edits.append({"source": str(path), "destination": str(target_path),
                                      "before_sha256": sha(before), "after_sha256": sha(after),
                                      "mode": stat.S_IMODE(path.stat().st_mode)})
    settings = root / ".local-data/settings.json"
    if settings.is_file():
        before = settings.read_bytes()
        after = replace_text(before, replacements)
        if before != after:
            edits.append({"source": str(settings), "destination": str(settings),
                          "before_sha256": sha(before), "after_sha256": sha(after),
                          "mode": stat.S_IMODE(settings.stat().st_mode)})
    return {"schema": "runtime-layout-migration.v1", "root": str(root),
            "mapping": replacements, "moves": moves, "edits": edits, "links": links,
            "identity_boundary": "Historical plans, model records and manifests are never rewritten. New qualifications are required."}


def apply(plan, journal, expected):
    if sha(json_bytes(plan)) != expected:
        raise ValueError("Plan digest mismatch")
    root = Path(plan["root"])
    journal = Path(journal).absolute()
    # A journal must survive every move, including paths reached through links.
    # Creating it under a moved tree would also change the reviewed installation.
    for move in plan["moves"]:
        for name in ("source", "destination"):
            tree = Path(move[name])
            for candidate in (journal, journal.resolve()):
                if candidate == tree or tree in candidate.parents:
                    raise ValueError("Journal must be outside every moving runtime tree")
    if journal.exists() or journal.is_symlink():
        raise ValueError("Journal already exists; inspect or roll back the interrupted migration")
    # Rebuild before any write so stale inode/content/targets cannot be applied.
    if build_plan(root) != plan:
        raise ValueError("Installation changed since preview")
    journal.mkdir(parents=True)
    atomic(journal / "plan.json", json_bytes(plan))
    state = {"schema": "runtime-layout-journal.v1", "plan_sha256": expected,
             "moves": [], "edits": [], "links": [], "status": "applying"}
    def save():
        atomic(journal / "state.json", json_bytes(state))
    save()
    for index, edit in enumerate(plan["edits"]):
        raw = Path(edit["source"]).read_bytes()
        if sha(raw) != edit["before_sha256"]:
            raise ValueError(f"Changed installation file: {edit['source']}")
        atomic(journal / "originals" / str(index), raw)
    for move in plan["moves"]:
        source, destination = Path(move["source"]), Path(move["destination"])
        if identity(source) != move["identity"]:
            raise ValueError(f"Changed runtime directory: {source}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        state["moves"].append({**move, "done": False}); save()
        source.rename(destination)
        state["moves"][-1]["done"] = True; save()
    for index, edit in enumerate(plan["edits"]):
        path = Path(edit["destination"])
        if sha(path.read_bytes()) != edit["before_sha256"]:
            raise ValueError(f"Changed relocated file: {path}")
        raw = (journal / "originals" / str(index)).read_bytes()
        new = replace_text(raw, plan["mapping"])
        if sha(new) != edit["after_sha256"]:
            raise ValueError("Unexpected replacement digest")
        state["edits"].append(index); save()
        atomic(path, new, edit["mode"])
    for index, link in enumerate(plan["links"]):
        path = Path(link["destination"])
        if not path.is_symlink() or os.readlink(path) != link["before"]:
            raise ValueError(f"Changed installation link: {path}")
        temporary = path.with_name(path.name + ".runtime-layout-new")
        if temporary.exists() or temporary.is_symlink():
            raise ValueError(f"Link staging collision: {temporary}")
        state["links"].append(index)
        state.setdefault("link_staging", []).append(index)
        save()
        temporary.symlink_to(link["after"])
        temporary.replace(path)
        state["link_staging"].remove(index); save()
    state["status"] = "relocated_requires_validation"; save()
    return state


def rollback(journal):
    journal = Path(journal).absolute()
    plan = json.loads((journal / "plan.json").read_text())
    state = json.loads((journal / "state.json").read_text())
    if state.get("plan_sha256") != sha(json_bytes(plan)):
        raise ValueError("Journal plan digest mismatch")
    if state["status"] == "rolled_back":
        return state
    root = Path(plan["root"])

    def save():
        atomic(journal / "state.json", json_bytes(state))

    def move_location(move):
        source, destination = Path(move["source"]), Path(move["destination"])
        source_present = source.exists() or source.is_symlink()
        destination_present = destination.exists() or destination.is_symlink()
        if source_present == destination_present:
            raise ValueError(f"Rollback path collision or missing directory: {source}")
        present = source if source_present else destination
        safe_parents(present, root)
        if not present.is_dir() or present.is_symlink():
            raise ValueError(f"Changed rollback directory: {present}")
        current = identity(present)
        if any(current[field] != move["identity"][field] for field in ("device", "inode")):
            raise ValueError(f"Changed rollback directory: {present}")
        return present

    def current_path(item):
        original = Path(item["source"])
        for move in sorted(state["moves"], key=lambda value: -len(value["source"])):
            source = Path(move["source"])
            if original == source or source in original.parents:
                return move_location(move) / original.relative_to(source)
        return original

    def verify_link(index):
        link = plan["links"][index]
        path = current_path(link)
        safe_parents(path, root)
        if not path.is_symlink() or os.readlink(path) not in (link["before"], link["after"]):
            raise ValueError(f"Refusing to overwrite changed link: {path}")
        for suffix, expected, owners in (
            (".runtime-layout-new", link["after"], state.get("link_staging", [])),
            (".runtime-layout-rollback", link["before"], state.get("rollback_link_staging", [])),
        ):
            temporary = path.with_name(path.name + suffix)
            if temporary.exists() or temporary.is_symlink():
                if index not in owners or not temporary.is_symlink() or os.readlink(temporary) != expected:
                    raise ValueError(f"Unowned or changed link staging file: {temporary}")
        return path

    def verify_edit(index):
        edit = plan["edits"][index]
        path = current_path(edit)
        safe_parents(path, root)
        if (path.is_symlink() or not path.is_file()
                or stat.S_IMODE(path.stat().st_mode) != edit["mode"]
                or sha(path.read_bytes()) not in (edit["before_sha256"], edit["after_sha256"])):
            raise ValueError(f"Refusing to overwrite changed installation file: {path}")
        original = journal / "originals" / str(index)
        if original.is_symlink() or sha(original.read_bytes()) != edit["before_sha256"]:
            raise ValueError("Rollback backup digest mismatch")
        return path

    # Validate the entire current state before any reversal. Locations are inferred
    # from directory identities, so a crash after rename but before save is safe.
    for move in state["moves"]:
        move_location(move)
    for index in state["links"]:
        verify_link(index)
    for index in state["edits"]:
        verify_edit(index)
    state["status"] = "rolling_back"; save()
    for index in reversed(state["links"]):
        link = plan["links"][index]; path = verify_link(index)
        pending_apply = path.with_name(path.name + ".runtime-layout-new")
        if pending_apply.is_symlink():
            pending_apply.unlink()  # Its journal ownership and exact target were verified.
        if index in state.get("link_staging", []):
            state["link_staging"].remove(index); save()
        temporary = path.with_name(path.name + ".runtime-layout-rollback")
        if not temporary.is_symlink() and os.readlink(path) == link["before"]:
            if index in state.get("rollback_link_staging", []):
                state["rollback_link_staging"].remove(index); save()
            continue
        if not temporary.is_symlink():
            if index not in state.setdefault("rollback_link_staging", []):
                state["rollback_link_staging"].append(index)
            save()
            temporary.symlink_to(link["before"])
        temporary.replace(path)
        state["rollback_link_staging"].remove(index); save()
    for index in reversed(state["edits"]):
        edit = plan["edits"][index]; path = verify_edit(index)
        if sha(path.read_bytes()) != edit["before_sha256"]:
            atomic(path, (journal / "originals" / str(index)).read_bytes(), edit["mode"])
    for move in reversed(state["moves"]):
        source, destination = Path(move["source"]), Path(move["destination"])
        if move_location(move) == source:
            continue
        state["rollback_move_intent"] = move["source"]; save()
        destination.rename(source)
        state.setdefault("rollback_moves", []).append(move["source"])
        state.pop("rollback_move_intent", None); save()
    state["status"] = "rolled_back"
    save()
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expect-plan-sha256")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--rollback", type=Path)
    args = parser.parse_args()
    if args.rollback:
        result = rollback(args.rollback)
    elif args.apply:
        if not all((args.plan, args.journal, args.expect_plan_sha256)):
            parser.error("apply requires --plan, --journal and --expect-plan-sha256")
        result = apply(json.loads(args.plan.read_text()), args.journal, args.expect_plan_sha256)
    else:
        if not args.root:
            parser.error("preview requires --root")
        plan = build_plan(args.root)
        if args.plan:
            if args.plan.exists():
                raise ValueError("Plan path already exists")
            atomic(args.plan, json_bytes(plan))
        result = {"plan_sha256": sha(json_bytes(plan)), "moves": len(plan["moves"]),
                  "edits": len(plan["edits"]), "links": len(plan["links"]),
                  "plan": str(args.plan) if args.plan else plan}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
