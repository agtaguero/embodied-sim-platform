"""Inventory local interpreter consumers before cutover, without importing installed runtimes."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import stat

if __package__:
    from . import release_inventory as inventory
else:
    import release_inventory as inventory


# These are destinations to verify, not a claim of compatible packages or of
# an active release. Keep tools outside of runtime images visible as well.
ENVIRONMENTS = {
    "capture-mujoco": ("worker-mujoco",),
    "generation-libero": ("replay-libero-cpu",),
    "generation-maniskill": ("gen-maniskill",),
    "generation-robocasa": ("replay-robocasa",),
    "generation-robocasa-mimicgen": ("gen-robocasa-mimicgen",),
    "lerobot-export": ("worker-lerobot-export",),
    "libero": ("bench-libero",),
    "maniskill": ("bench-maniskill", "policy-maniskill-torch"),
    "policy-groot17": ("policy-groot",),
    "policy-octo": ("policy-octo",),
    "policy-oft": ("policy-openvla-oft",),
    "policy-pi05": ("policy-openpi",),
    "policy-pi05-robocasa": ("policy-openpi-robocasa",),
    "policy-robodojo-pi05": ("policy-pi05-robodojo",),
    "robocasa": ("bench-robocasa",),
    "robodojo": ("bench-robodojo",),
    "robotwin": ("bench-robotwin",),
    "simpler": ("bench-simpler",),
}
ROLES = {
    ".venv": ("control", "worker-data", "worker-mujoco", "worker-resource"),
    "tools/node": ("web",),
    "overlays/benchmark-rpc": ("bench-robocasa",),
    **{"envs/" + key: value for key, value in ENVIRONMENTS.items()},
}
# A working service does not replace these independent local operations.
OTHER_USES = {
    ".venv": "local API, build tools, software regression and validation",
    "envs/isaaclab": "retired standalone benchmark, check historical recovery separately",
    "envs/libero-pi05-official": "official LIBERO reference validation",
    "envs/oft-converter": "OFT weight conversion",
    "envs/protobuf-build": "RPC stub generation",
    "overlays/oft-converter-extra": "historical installation material, check recovery references",
    "tools/aria2": "download tooling",
    "tools/bin": "shared setup, download and video commands",
    "tools/cmake-4.0.2": "source builds",
    "tools/cuda-12.8.1": "CUDA compilation",
    "tools/node": "frontend development and tests",
    "tools/ov-hub": "Omniverse runtime support",
}


METADATA = {
    "python/.gitignore": "file", "python/.lock": "file", "python/.temp": "directory",
    "tools/.bootstrap.lock": "file", "tools/.cuda-build.lock": "file",
}


def _kind(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return "absent"
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISREG(mode):
        return "file"
    return "link" if stat.S_ISLNK(mode) else "other"


def _units(project):
    base = project / ".runtimes"
    yield ".venv", project / ".venv"
    for parent in (base, *(base / group for group in ("envs", "python", "tools", "overlays"))):
        kind = _kind(parent)
        if kind == "absent":
            continue
        if kind != "directory":
            raise ValueError(f"Cannot enumerate {parent.name} through a link or non-directory")
        if parent != base:
            for child in sorted(parent.iterdir()):
                yield f"{parent.name}/{child.name}", child


def _interpreter(project, unit, directories):
    try:
        python = (unit / "bin/python").resolve(strict=True)
        target = python.relative_to(project / ".runtimes/python")
        key = "python/" + target.parts[0]
        if key in directories and python.is_file():
            return key
    except (OSError, RuntimeError, ValueError, IndexError):
        pass
    return None


def review(project, catalog, state):
    """Return possible consumers in both release slots, including unclassified installations."""
    project = project.resolve(strict=True)
    if not (project / ".sim-platform-root").is_file():
        raise ValueError("Expected an installation root")
    inventory.validate(state, catalog)
    roles = {k for k, row in catalog.items() if "dockerfile" in row and "archive" not in row}
    slots = {slot: sorted({inventory.image_key(key, catalog)[0] for key in (release or {}).get("images", {})}
                           & roles) for slot, release in state.items()}
    destinations = {role for targets in ROLES.values() for role in targets}
    if destinations - roles:
        raise ValueError("Runtime consumer mapping refers to unregistered image roles")
    paths = dict(_units(project))
    entries = {name: dict(kind=_kind(path)) for name, path in paths.items()}
    metadata = sorted(k for k, row in entries.items() if METADATA.get(k) == row["kind"])
    for key in metadata:
        entries.pop(key)
    directories = {name for name, row in entries.items() if row["kind"] == "directory"}
    references = defaultdict(list)
    unclassified = []
    for name, row in entries.items():
        if name.startswith("python/"):
            continue
        targets = ROLES.get(name, ())
        row.update(targets=list(targets), outside_current=sorted(set(targets) - set(slots["current"])),
                   other_uses=OTHER_USES.get(name))
        if not targets and not row["other_uses"]:
            unclassified.append(name)
        if name in directories and (name == ".venv" or name.startswith("envs/")):
            key = _interpreter(project, paths[name], directories)
            row["interpreter"] = key
            if key:
                references[key].append(name)
    for name, row in entries.items():
        if not name.startswith("python/"):
            continue
        if name in directories:
            row["linked_environments"] = sorted(references[name])
        elif row["kind"] == "link":
            try:
                target = paths[name].resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            base = "python/" + target.name
            if base in directories and paths[base] == target:
                row["alias_for"] = base
    return dict(schema="sim-platform-runtime-consumers.v1", slots=slots, units=entries,
                unclassified=sorted(unclassified), metadata=metadata,
                unresolved=sorted(name for name, row in entries.items()
                                  if (row["kind"] in ("file", "other", "link") and "alias_for" not in row)
                                  or ("interpreter" in row and not row["interpreter"])),
                unmapped_roles={slot: sorted(set(selected) - destinations) for slot, selected in slots.items()},
                not_checked=["runtime overrides", "running processes", "backups", "offline rebuild",
                             "native acceptance", "cutover", "rollback"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", type=Path, default=inventory.ROOT)
    parser.add_argument("--inventory", type=Path, default=inventory.CATALOG.with_name("workstation-release.json"),
                        help="Release inventory to compare, defaults to the repository example")
    args = parser.parse_args(argv)
    try:
        result = review(args.installation, inventory.read(inventory.CATALOG), inventory.read(args.inventory))
    except (KeyError, AttributeError, TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
