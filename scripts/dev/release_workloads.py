"""Record and roll named auxiliary containers with the same two releases as Helm."""

import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import release_inventory as inventory
else:
    import release_inventory as inventory


_NAME = re.compile(r"[a-z0-9](?:[-.a-z0-9]*[a-z0-9])?\Z")


def targets(site):
    """Keys are stable across container reordering and unique across registered clusters."""
    result = {}
    for target in site.get("releaseWorkloads", []):
        index = target["cluster"]
        kind, group = target["kind"], target["group"]
        names = (target["namespace"], target["name"], target["container"], target["role"])
        if (type(index) is not int or not 0 <= index < len(site["consumers"])
                or kind not in {"Deployment", "StatefulSet"} or group not in {"containers", "initContainers"}
                or any(not isinstance(name, str) or not _NAME.fullmatch(name) for name in names)):
            raise ValueError("Invalid release workload target")
        key = "/".join((str(index), names[0], kind, names[1], group, names[2]))
        if key in result:
            raise ValueError(f"Duplicate release workload container: {key}")
        result[key] = target
    return result


def selected(site, state, values):
    pins = {}
    for key, target in targets(site).items():
        role = target["role"]
        row = state["current"]["images"].get(role)
        if row is not None:
            sha = row["source"].split("@")[1]
            pins[key] = site["formal"]["pull"] + "/sim-platform/" + role + "@" + sha
    actual = values.get("releaseWorkloadImages", {})
    if actual != pins:
        raise ValueError("Auxiliary container bindings differ from the release roles and registered targets")
    return pins


def _groups(site, images):
    registered = targets(site)
    if images.keys() - registered.keys():
        raise ValueError("Unregistered auxiliary workload binding")
    groups = {}
    for key in sorted(images):
        target = registered[key]
        identity = (target["cluster"], target["namespace"], target["kind"], target["name"])
        groups.setdefault(identity, {})[key] = target
    return groups


def _read(site, identity, group):
    index, namespace, kind, name = identity
    kubectl = [*site["consumers"][index], "-n", namespace]
    document = json.loads(subprocess.check_output([*kubectl, "get", kind, name, "-o", "json"]))
    spec = document["spec"]["template"]["spec"]
    positions = {}
    for key, target in group.items():
        field = target["group"]
        matches = [(i, row["image"]) for i, row in enumerate(spec.get(field, []))
                   if row["name"] == target["container"]]
        if len(matches) != 1:
            raise ValueError(f"Auxiliary workload no longer contains its registered container: {key}")
        i, image = matches[0]
        positions[key] = (f"/spec/template/spec/{field}/{i}/image", image)
    return kubectl, document["metadata"], positions


def snapshot(site, directory, revision, expected, new):
    """Capture only previously unmanaged containers, before making a change to either system."""
    if not new:
        return {}
    if not inventory.REVISION.fullmatch(revision):
        raise ValueError("Auxiliary workloads require an enrolled Helm revision")
    path = Path(directory) / ("workloads-" + revision + ".json")
    before = inventory.read(path) if path.exists() else {}
    if any(key in before and before[key] != value for key, value in expected.items()):
        raise ValueError("Previous release workload snapshot differs from its Helm values")
    missing = new.keys() - before.keys()
    for identity, group in _groups(site, dict.fromkeys(missing)).items():
        _, _, positions = _read(site, identity, group)
        for key, (_, image) in positions.items():
            if not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image):
                raise ValueError(f"Auxiliary rollback requires the actual previous immutable image: {key}")
            if key in expected and image != expected[key]:
                raise ValueError(f"Auxiliary workload differs from the accepted release: {key}")
            before[key] = image
    if missing:
        inventory.write(path, before)
    return {key: before[key] for key in new}


def apply(site, before, after):
    """Change just the selected images, once per workload. Resume an interrupted roll in place."""
    if before.keys() != after.keys():
        raise ValueError("The transition must protect a prior image for every auxiliary container")
    for identity, group in _groups(site, after).items():
        kubectl, meta, positions = _read(site, identity, group)
        patch = [{"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
                 {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]}]
        replacements = []
        for key, (path, image) in positions.items():
            if image == after[key]:
                continue
            if image != before[key]:
                raise ValueError(f"Concurrent change to auxiliary workload image: {key}")
            patch.append({"op": "test", "path": path, "value": image})
            replacements.append({"op": "replace", "path": path, "value": after[key]})
        kind, name = identity[2:]
        if replacements:
            subprocess.run([*kubectl, "patch", kind, name, "--type=json", "-p", json.dumps(patch + replacements)],
                           check=True, stdout=subprocess.DEVNULL)
        subprocess.run([*kubectl, "rollout", "status", kind + "/" + name, "--timeout", site["timeout"]], check=True)


def previous(directory, revision, required):
    if not required:
        return {}
    record = inventory.read(Path(directory) / ("workloads-" + revision + ".json"))
    return {key: record[key] for key in required}
