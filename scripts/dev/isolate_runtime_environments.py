#!/usr/bin/env python3
"""Plan or materialize independent runtime environments without installing packages.

Default is read-only. Execution requires a reviewed plan digest and a new journal.
Original environments are moved to .local-data/runtime-isolation-backups, never
removed. Stop workers/installers first. Shared project Python/source/asset trees
are allowed; sibling venv imports, interpreter links and shared file inodes are not.
"""
from __future__ import annotations

import argparse
import csv
import email.parser
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys

if str(Path(__file__).resolve().parents[2]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.dev.compact_uv_cache import load_exemptions, process_identity, process_references

SCHEMA = "runtime-environment-isolation.v1"
FIELDS = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def plan_sha256(plan):
    return hashlib.sha256(_json(plan).encode()).hexdigest()


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(path):
    before = path.lstat()
    result = {key: getattr(before, key) for key in FIELDS}
    if stat.S_ISREG(before.st_mode):
        result["sha256"] = _sha(path)
    elif stat.S_ISLNK(before.st_mode):
        result["link"] = os.readlink(path)
    elif not stat.S_ISDIR(before.st_mode):
        raise ValueError(f"Unsupported file type: {path}")
    if any(getattr(path.lstat(), key) != result[key] for key in FIELDS):
        raise ValueError(f"File changed during inventory: {path}")
    return result


def _safe_parents(path, root, *, leaf_symlink=False):
    if path != root and root not in path.parents:
        raise ValueError(f"Path outside project: {path}")
    for parent in (path, *path.parents):
        if parent == root:
            break
        if parent.is_symlink() and not (leaf_symlink and parent == path):
            raise ValueError(f"Path traverses symbolic link: {parent}")


def environment_paths(root):
    root = Path(root).resolve()
    result = []
    if (root / ".venv/pyvenv.cfg").is_file():
        result.append(root / ".venv")
    for folder in (root / ".runtimes", root / ".runtimes/envs"):
        if folder.is_dir():
            result.extend(p for p in sorted(folder.iterdir())
                          if not p.name.startswith(".") and (p / "pyvenv.cfg").is_file())
    return result


def _config(path):
    return dict(tuple(item.strip() for item in line.split("=", 1))
                for line in (path / "pyvenv.cfg").read_text().splitlines() if "=" in line)


def _sites(path):
    sites = list(path.glob("lib/python*/site-packages"))
    if len(sites) != 1:
        raise ValueError(f"Exactly one site-packages directory required: {path}")
    _safe_parents(sites[0], path)
    return sites[0]


def _base_python(root, path, seen=None):
    seen = set() if seen is None else seen
    path = path.resolve()
    if path in seen:
        raise ValueError("Cyclic interpreter bases")
    seen.add(path)
    cfg = _config(path)
    if cfg.get("include-system-site-packages", "false").lower() != "false":
        raise ValueError("System site-packages inheritance is unsupported; freeze it explicitly first")
    home = Path(cfg.get("home", ""))
    if not home.is_absolute():
        raise ValueError(f"Absolute Python home required: {path}")
    if (home.parent / "pyvenv.cfg").is_file():
        return _base_python(root, home.parent, seen)
    managed = (root / ".runtimes/python").resolve()
    home = home.resolve()
    if managed not in home.parents or not home.is_dir():
        raise ValueError(f"Python base is not project-owned: {home}")
    version = cfg.get("version_info", cfg.get("version", ""))
    suffix = ".".join(version.split(".")[:2])
    for name in ("python" + suffix, "python3", "python"):
        executable = home / name
        if executable.is_file() and os.access(executable, os.X_OK):
            if managed not in executable.resolve().parents:
                raise ValueError("Managed Python escapes its tree")
            return executable, home
    raise ValueError(f"Python executable missing under {home}")


def _entries(root):
    result = {}
    for parent, directories, files in os.walk(root, followlinks=False):
        for name in sorted(directories + files):
            path = Path(parent) / name
            result[path.relative_to(root).as_posix()] = _fingerprint(path)
    return result


def _distribution_owners(env, site):
    """Return exact RECORD owners plus unique top-level package ownership."""
    names, owners, roots = {}, {}, {}
    for info in sorted(site.glob("*.dist-info")):
        metadata, record = info / "METADATA", info / "RECORD"
        if not metadata.is_file() or not record.is_file():
            raise ValueError(f"Complete distribution metadata required: {info}")
        message = email.parser.Parser().parsestr(metadata.read_text(errors="replace"), headersonly=True)
        name = re.sub(r"[-_.]+", "-", message.get("Name", "").lower())
        if not name or name in names:
            raise ValueError(f"Ambiguous distribution metadata: {info}")
        names[name] = message.get("Version", "")
        for row in csv.reader(record.open(newline="")):
            if not row:
                continue
            location = Path(os.path.abspath(site / row[0]))
            if env not in location.parents:
                raise ValueError(f"Distribution RECORD escapes environment: {info}: {row[0]}")
            relative = location.relative_to(env).as_posix()
            owners.setdefault(relative, set()).add(name)
            if site in location.parents:
                top = location.relative_to(site).parts[0]
                roots.setdefault((site / top).relative_to(env).as_posix(), set()).add(name)
        for p in info.iterdir():
            owners.setdefault(p.relative_to(env).as_posix(), set()).add(name)
    return names, owners, roots


def _ownership(relative, owners, roots):
    exact = owners.get(relative)
    if exact:
        return exact
    choices = [value for path, value in roots.items() if relative == path or relative.startswith(path + "/")]
    return choices[0] if choices else set()


def _allowed_reference(root, path, target):
    absolute = Path(os.path.abspath(path))
    if absolute == target or target in absolute.parents:
        return True
    runtimes = root / ".runtimes"
    for name in ("python", "sources", "assets", "tools"):
        allowed = runtimes / name
        if absolute == allowed or allowed in absolute.parents:
            return True
    # Before physical layout migration fixed source checkouts still live here.
    if runtimes in absolute.parents:
        return absolute.relative_to(runtimes).parts[0].endswith("-source")
    return False


def _rewrite_text(content, source_env, target, *, bin_file=False):
    if bin_file:
        return re.sub(re.escape(str(source_env)) + r"(?=/|[\s'\"]|$)", lambda _: str(target), content)
    return content


def _check_python_hook(root, content, target, envs, *, site=None):
    for env in envs:
        if env == target:
            continue
        if re.search(re.escape(str(env)) + r"(?:/|[\s'\"]|$)", content):
            raise ValueError(f"Python import hook refers to sibling environment: {env}")
    # Python resolves data-only .pth entries relative to their site directory.
    # Resolve symlink ancestors too: lexical project membership is insufficient.
    if site is None:
        return
    for line in content.splitlines():
        value = line.strip()
        if not value or value.startswith(("#", "import ", "import\t")):
            continue
        location = (site / value).resolve()
        if not _allowed_reference(root, location, target):
            raise ValueError(f"Unapproved import path: {value} -> {location}")


def _check_existing_hooks(root, target, envs):
    site = _sites(target)
    for hook in sorted(site.iterdir()):
        if not hook.is_file():
            continue
        data_only = hook.suffix in {".pth", ".egg-link"}
        if data_only or hook.name.startswith("__editable__") and hook.suffix == ".py":
            _check_python_hook(root, hook.read_text(), target, envs,
                               site=site if data_only else None)


def _donor_from_pth(root, target, site, envs):
    found = []
    drop = []
    for hook in sorted(site.glob("*.pth")):
        lines = [line.strip() for line in hook.read_text().splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
        matching = [(env, str(_sites(env.resolve()))) for env in envs if env != target and not env.is_symlink()]
        parents = {env for env, value in matching if value in lines}
        if parents:
            if len(lines) != 1 or len(parents) != 1:
                raise ValueError(f"Mixed or multiple parent import paths are unsupported: {hook}")
            found.extend(parents)
            drop.append(hook.relative_to(target).as_posix())
    if len(set(found)) > 1:
        raise ValueError(f"Multiple overlay parents unsupported: {target}")
    return next(iter(found), None), drop


def _shared_with_sibling(target, envs):
    target_inodes = set()
    for parent, _, files in os.walk(target, followlinks=False):
        for name in files:
            info = (Path(parent) / name).lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                target_inodes.add((info.st_dev, info.st_ino))
    if not target_inodes:
        return False
    for env in envs:
        if env == target or env.is_symlink():
            continue
        for parent, _, files in os.walk(env, followlinks=False):
            for name in files:
                info = (Path(parent) / name).lstat()
                if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) in target_inodes:
                    return True
    return False


def build_environment_plan(root, target, donor=None):
    """Create a deterministic per-file plan; never mutate source or target.

    An absent target may be cloned from an explicit donor. Existing overlays are
    discovered from data-only parent .pth files. A symlink target is materialized.
    For ordinary envs, shared sibling inodes trigger an independent full copy.
    """
    root = Path(root).resolve()
    if not (root / ".sim-platform-root").is_file():
        raise ValueError("Project root marker missing")
    target = Path(os.path.abspath(target))
    valid = target == root / ".venv" or target.parent in (root / ".runtimes", root / ".runtimes/envs")
    if not valid or target.name.startswith(".") and target.name != ".venv":
        raise ValueError("Target must be a top-level registered runtime environment")
    _safe_parents(target, root, leaf_symlink=True)
    envs = environment_paths(root)
    alias = target.is_symlink()
    existed = os.path.lexists(target)
    if alias:
        donor = target.resolve(strict=True)
        if donor not in envs or donor.is_symlink():
            raise ValueError("Alias target must be a known concrete environment")
    overlay = target if existed and not alias else None
    if overlay and not (overlay / "pyvenv.cfg").is_file():
        raise ValueError("Refusing an unrecognized target directory")
    dropped = []
    if overlay:
        detected, dropped = _donor_from_pth(root, target, _sites(target), envs)
        if donor is not None and detected not in (None, Path(donor).resolve()):
            raise ValueError("Explicit donor conflicts with overlay parent")
        donor = detected or donor
    donor = Path(donor).resolve() if donor is not None else None
    if donor is not None:
        _safe_parents(donor, root)
        if donor == target or not (donor / "pyvenv.cfg").is_file():
            raise ValueError("Donor must be a distinct complete environment")
        # Nested overlays require their own completed isolation first.
        parent, _ = _donor_from_pth(root, donor, _sites(donor), envs)
        if parent:
            raise ValueError(f"Isolate donor first: {donor} depends on {parent}")
    if not existed and donor is None:
        raise ValueError("An absent target requires an explicit donor")
    basis = overlay or donor
    python, home = _base_python(root, basis)
    cfg = _config(basis)
    original = _fingerprint(target) if existed else None
    sibling_links = []
    if overlay:
        for path in (overlay / "bin").glob("python*"):
            if path.is_symlink() and not _allowed_reference(root, path.resolve(), target):
                sibling_links.append(str(path))
    # uv can link installed packages to its download cache even when no sibling
    # environment shares them. A runtime must own independently writable inodes.
    shared = any(p.is_file() and not p.is_symlink() and p.stat().st_nlink > 1
                 for p in overlay.rglob("*")) if overlay else False
    home_uses_sibling = any(Path(cfg.get("home", "")) == env / "bin" for env in envs if env != target)
    changed = bool(donor or alias or dropped or sibling_links or shared or home_uses_sibling)
    plan = {"schema_version": SCHEMA, "root": str(root), "target": str(target),
            "donor": str(donor) if donor else None, "original": original,
            "base_python": str(python), "base_home": str(home), "alias": alias,
            "dropped_parent_hooks": dropped, "detach_shared_inodes": shared,
            "changed": changed, "files": [], "inventories": {}}
    if not changed:
        _check_existing_hooks(root, target, envs)
        return plan
    selected = {}
    own_names = {}; owners = {}; roots = {}
    if overlay:
        own_names, _, _ = _distribution_owners(overlay, _sites(overlay))
    if donor:
        donor_site = _sites(donor)
        if donor_site.relative_to(donor) != _sites(basis).relative_to(basis):
            raise ValueError("Donor and target Python ABI paths differ")
        _, owners, roots = _distribution_owners(donor, donor_site)
    for env, is_own in ((donor, False), (overlay, True)):
        if env is None:
            continue
        entries = _entries(env)
        plan["inventories"][str(env)] = entries
        for relative, info in entries.items():
            path = env / relative
            # Cache headers embed source paths/timestamps and can differ harmlessly.
            # Keep sourceless bytecode; omit only regenerable caches with source.
            if "__pycache__" in path.parts and path.suffix == ".pyc":
                try:
                    if Path(importlib.util.source_from_cache(str(path))).is_file():
                        continue
                except ValueError:
                    pass
            if relative in dropped or relative == "pyvenv.cfg":
                continue
            if not is_own and overlay:
                owned = _ownership(relative, owners, roots)
                if owned & own_names.keys():
                    if owned - own_names.keys():
                        raise ValueError(f"Ambiguous shared package ownership: {relative}")
                    continue
                # Parent hooks were not executed by the old plain .pth overlay.
                if path.parent == donor_site and path.suffix == ".pth":
                    continue
            item = {"path": relative, "source": str(path), "fingerprint": info,
                    "kind": "directory" if stat.S_ISDIR(info["st_mode"]) else "symlink" if stat.S_ISLNK(info["st_mode"]) else "file"}
            if relative in selected and is_own:
                previous = selected[relative]
                launcher = relative.startswith("bin/") and re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", path.name)
                if previous["kind"] != item["kind"] and not launcher:
                    raise ValueError(f"Overlay file type collision: {relative}")
                # Existing overlay packages and runtime control files win.
                if item["kind"] == "file" and not _ownership(relative, owners, roots) and not relative.startswith("bin/") and relative not in {"generation-runtime.json"}:
                    if previous["fingerprint"]["sha256"] != info["sha256"]:
                        raise ValueError(f"Unowned overlay file collision: {relative}")
            if item["kind"] == "symlink":
                if relative.startswith("bin/") and re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", path.name):
                    item["link"] = str(python)
                else:
                    raw = Path(info["link"])
                    absolute = Path(os.path.abspath(path.parent / raw))
                    if absolute == env or env in absolute.parents:
                        absolute = target / absolute.relative_to(env)
                    if not _allowed_reference(root, absolute, target):
                        raise ValueError(f"Symlink escapes independent environment: {path} -> {absolute}")
                    item["link"] = os.path.relpath(absolute, (target / relative).parent) if not raw.is_absolute() else str(absolute)
            elif item["kind"] == "file":
                if relative.startswith("bin/") and re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", path.name):
                    item.update(kind="symlink", link=str(python))
                elif relative.startswith("bin/") or path.suffix in {".pth", ".egg-link"} or path.name.startswith("__editable__") and path.suffix == ".py" or relative == "generation-runtime.json":
                    raw = path.read_bytes()
                    try:
                        content = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        if relative.startswith("bin/"):
                            selected[relative] = item
                            continue
                        raise ValueError(f"Non-text import hook: {path}")
                    content = _rewrite_text(content, env, target, bin_file=relative.startswith("bin/"))
                    if relative == "generation-runtime.json":
                        marker = json.loads(content)
                        marker.pop("base_site", None)
                        marker["base_python"] = str(python)
                        marker["independent_runtime"] = True
                        content = json.dumps(marker, indent=2) + "\n"
                    if path.suffix in {".pth", ".egg-link"} or path.name.startswith("__editable__"):
                        _check_python_hook(root, content, target, envs,
                                           site=(target / relative).parent
                                           if path.suffix in {".pth", ".egg-link"} else None)
                    # Console launchers may refer only to the new target or base.
                    if relative.startswith("bin/"):
                        for other in envs:
                            if other != target and re.search(re.escape(str(other)) + r"(?:/|[\s'\"]|$)", content):
                                raise ValueError(f"Console script retains sibling path: {path}")
                    if content.encode() != raw:
                        item["content"] = content
                        item["result_sha256"] = hashlib.sha256(content.encode()).hexdigest()
            selected[relative] = item
    cfg["home"] = str(home)
    cfg["include-system-site-packages"] = "false"
    cfg["executable"] = str(python)
    cfg.pop("command", None)
    content = "".join(f"{key} = {value}\n" for key, value in cfg.items())
    selected["pyvenv.cfg"] = {"path": "pyvenv.cfg", "kind": "generated", "content": content,
                              "result_sha256": hashlib.sha256(content.encode()).hexdigest()}
    # Always retain a usable canonical Python launcher.
    selected["bin/python"] = {"path": "bin/python", "kind": "generated_symlink", "link": str(python)}
    plan["files"] = [selected[key] for key in sorted(selected)]
    return plan


def _verify_inventory(plan):
    target = Path(plan["target"])
    if plan["original"] is None:
        if os.path.lexists(target):
            raise ValueError("Target appeared after planning")
    elif _fingerprint(target) != plan["original"]:
        raise ValueError("Target changed after planning")
    for name, expected in plan["inventories"].items():
        if _entries(Path(name)) != expected:
            raise ValueError(f"Environment changed after planning: {name}")


def _active_references(paths):
    return process_references(paths)


def _require_idle(paths, exemptions=None):
    report = _active_references(paths)
    if not report.get("host_init_visible"):
        raise ValueError("Host process inventory unavailable; run outside the PID-isolated sandbox")
    exempt = {entry["identity"]["pid"]: entry for entry in (exemptions or {}).get("entries", [])}
    unknown, applied = [], []
    for pid in report["inaccessible_same_user_pids"]:
        entry = exempt.get(pid)
        if entry is None:
            unknown.append(pid)
            continue
        try:
            identity = process_identity(pid)
        except (OSError, ValueError, IndexError) as exc:
            raise ValueError(f"Cannot recheck audited process identity: {pid}") from exc
        if identity != entry["identity"]:
            raise ValueError(f"Audited process identity changed: {pid}")
        applied.append(entry)
    report = {**report, "inaccessible_same_user_pids": unknown,
              "applied_process_exemptions": applied,
              "process_exemptions_sha256": (exemptions or {}).get("sha256")}
    if report["referencing_pids"] or unknown:
        raise ValueError("Stop referencing or unaudited processes before isolation: " + _json(report))
    return report


def execute_environment_plan(plan, expected_sha256, journal, *, exemptions=None):
    """Execute a freshly verified plan; keep original environment for rollback."""
    digest = plan_sha256(plan)
    if plan.get("schema_version") != SCHEMA or digest != expected_sha256:
        raise ValueError("Reviewed plan digest mismatch")
    # Rebuild trusted operations instead of accepting arbitrary paths/content.
    fresh = build_environment_plan(Path(plan["root"]), Path(plan["target"]),
                                   Path(plan["donor"]) if plan.get("donor") and plan["original"] is None else None)
    if plan_sha256(fresh) != digest:
        raise ValueError("Plan differs from current safe inventory")
    if not plan["changed"]:
        return {"changed": False, "plan_sha256": digest}
    root, target = Path(plan["root"]), Path(plan["target"])
    process_check = _require_idle([target, *[Path(p) for p in plan["inventories"]]], exemptions)
    stage = target.parent / ("." + target.name + ".isolate-" + digest[:12])
    backup = root / ".local-data/runtime-isolation-backups" / (target.name + "-" + digest[:12])
    journal = Path(journal).absolute()
    if target == journal or target in journal.parents or stage in journal.parents or backup in journal.parents:
        raise ValueError("Journal must be outside affected environments")
    _safe_parents(stage, root)
    _safe_parents(backup, root)
    if os.path.lexists(stage) or os.path.lexists(backup) or os.path.lexists(journal):
        raise ValueError("Stage, backup and journal must be new paths")
    _verify_inventory(plan)
    moved = False
    with journal.open("x", encoding="utf-8") as stream:
        def record(value):
            stream.write(_json(value) + "\n"); stream.flush()
        record({"event": "start", "plan_sha256": digest, "target": str(target), "stage": str(stage), "backup": str(backup),
                "process_check": process_check})
        stage.mkdir()
        try:
            for item in plan["files"]:
                destination = stage / item["path"]
                destination.parent.mkdir(parents=True, exist_ok=True)
                if item["kind"] == "directory":
                    destination.mkdir(exist_ok=True)
                    os.chmod(destination, stat.S_IMODE(item["fingerprint"]["st_mode"]))
                elif item["kind"] in {"symlink", "generated_symlink"}:
                    destination.symlink_to(item["link"])
                elif item["kind"] == "generated" or "content" in item:
                    destination.write_text(item["content"])
                    os.chmod(destination, stat.S_IMODE(item.get("fingerprint", {}).get("st_mode", 0o644)))
                else:
                    source = Path(item["source"])
                    if _fingerprint(source) != item["fingerprint"]:
                        raise ValueError(f"Source changed before copy: {source}")
                    shutil.copy2(source, destination, follow_symlinks=False)
                if item["kind"] not in {"directory", "symlink", "generated_symlink"}:
                    expected = item.get("result_sha256", item.get("fingerprint", {}).get("sha256"))
                    if _sha(destination) != expected:
                        raise ValueError(f"Copied bytes differ: {destination}")
                    if item.get("source") and destination.stat().st_ino == Path(item["source"]).stat().st_ino and destination.stat().st_dev == Path(item["source"]).stat().st_dev:
                        raise ValueError("Copy unexpectedly shares source inode")
                record({"event": "staged", "path": item["path"], "source": item.get("source"), "kind": item["kind"]})
            _verify_inventory(plan)
            process_check = _require_idle([target, *[Path(p) for p in plan["inventories"]]], exemptions)
            backup.parent.mkdir(parents=True, exist_ok=True)
            record({"event": "replace_intent", "process_check": process_check}); os.fsync(stream.fileno())
            if plan["original"] is not None:
                target.rename(backup); moved = True
            stage.rename(target)
            record({"event": "complete", "backup": str(backup) if moved else None}); os.fsync(stream.fileno())
        except BaseException:
            if moved and not os.path.lexists(target):
                backup.rename(target)
                record({"event": "original_restored"})
            # A partial stage is retained for inspection, never mistaken for success.
            record({"event": "failed", "retained_stage": str(stage) if stage.exists() else None})
            raise
    return {"changed": True, "plan_sha256": digest, "target": str(target),
            "backup": str(backup) if moved else None, "files": len(plan["files"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--env-name", required=True, help="One environment name, or .venv")
    parser.add_argument("--donor", type=Path, help="Existing donor for an absent target")
    parser.add_argument("--plan", type=Path, help="Write full reviewed plan to a new file")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--expect-plan-sha256")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--process-exemptions", type=Path,
                        help="Explicitly reviewed same-user process identities, using the cache guard schema")
    parser.add_argument("--expect-process-exemptions-sha256")
    args = parser.parse_args()
    if not re.fullmatch(r"(?:[a-zA-Z0-9][a-zA-Z0-9_-]*|\.venv)", args.env_name):
        parser.error("Invalid environment name")
    root = args.root.resolve()
    target = root / ".venv" if args.env_name == ".venv" else root / ".runtimes/envs" / args.env_name
    old = root / ".runtimes" / args.env_name
    if not os.path.lexists(target) and os.path.lexists(old):
        target = old
    plan = build_environment_plan(root, target, args.donor)
    digest = plan_sha256(plan)
    if args.plan:
        with args.plan.open("x") as stream:
            json.dump(plan, stream, indent=2, ensure_ascii=False); stream.write("\n")
    if args.execute:
        if not args.expect_plan_sha256 or not args.journal:
            parser.error("Execution requires --expect-plan-sha256 and a new --journal")
        exemptions = load_exemptions(args.process_exemptions, args.expect_process_exemptions_sha256)
        result = execute_environment_plan(plan, args.expect_plan_sha256, args.journal, exemptions=exemptions)
    else:
        result = {"preview_only": True, "plan_sha256": digest, "changed": plan["changed"],
                  "target": str(target), "donor": plan["donor"], "files": len(plan["files"]),
                  "detach_shared_inodes": plan["detach_shared_inodes"]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
