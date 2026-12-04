"""Record and roll named auxiliary containers with the same two releases as Helm."""

from functools import partial
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import release_compose
    from . import release_inventory as inventory
else:
    import release_compose
    import release_inventory as inventory


_NAME = re.compile(r"[a-z0-9](?:[-.a-z0-9]*[a-z0-9])?\Z")


def targets(site):
    """Keys are stable across container reordering and unique across registered clusters."""
    result = {}
    for target in site.get("releaseWorkloads", []):
        kind = target["kind"]
        if kind == "ComposeService":
            if any(not _NAME.fullmatch(target[name]) for name in ("role", "name")):
                raise ValueError("Invalid Compose release role or container")
            key = release_compose.validate(target)
        else:
            index, group = target["cluster"], target["group"]
            names = (target["namespace"], target["name"], target["container"], target["role"])
            if (type(index) is not int or not 0 <= index < len(site["consumers"])
                    or kind not in {"Deployment", "StatefulSet"} or group not in {"containers", "initContainers"}
                    or type(target.get("suspended", False)) is not bool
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
        identity = (("docker", key) if target["kind"] == "ComposeService" else
                    (target["cluster"], target["namespace"], target["kind"], target["name"]))
        groups.setdefault(identity, {})[key] = target
    return groups


def _read(site, identity, group):
    index, namespace, kind, name = identity
    kubectl = [*site["consumers"][index], "-n", namespace]
    document = json.loads(subprocess.check_output([*kubectl, "get", kind, name, "-o", "json"]))
    enrolled = {target.get("suspended", False) for target in group.values()}
    if enrolled != {document["spec"].get("replicas", 1) == 0}:
        raise ValueError(f"Auxiliary workload active state differs from its enrollment: {name}")
    spec = document["spec"]["template"]["spec"]
    positions = {}
    for key, target in group.items():
        field = target["group"]
        matches = [(i, row) for i, row in enumerate(spec.get(field, []))
                   if row["name"] == target["container"]]
        if len(matches) != 1:
            raise ValueError(f"Auxiliary workload no longer contains its registered container: {key}")
        i, row = matches[0]
        policy = row["imagePullPolicy"]
        if policy not in {"Always", "IfNotPresent", "Never"}:
            raise ValueError(f"Unknown image pull policy for release container: {key}")
        positions[key] = (f"/spec/template/spec/{field}/{i}", row["image"], policy)
    return kubectl, document["metadata"], positions


def _observed(site, identity, group):
    if identity[0] == "docker":
        key, target = next(iter(group.items()))
        return {key: {"image": release_compose.current(site, target)[0]}}
    _, _, positions = _read(site, identity, group)
    return {key: {"image": image, "pullPolicy": policy} for key, (_, image, policy) in positions.items()}


def snapshot(site, directory, revision, expected, new):
    """Capture immutable images and their pull policies before changing either system."""
    if not new:
        return {}
    if not inventory.REVISION.fullmatch(revision):
        raise ValueError("Auxiliary workloads require an enrolled Helm revision")
    path = Path(directory) / ("workloads-" + revision + ".json")
    before = inventory.read(path) if path.exists() else {}
    def image_of(row):
        return row if isinstance(row, str) else row["image"]
    if any(key in before and image_of(before[key]) != value for key, value in expected.items()):
        raise ValueError("Previous release workload snapshot differs from its Helm values")
    missing = {key for key in new if key not in before or isinstance(before[key], str)}
    changed = False
    for identity, group in _groups(site, dict.fromkeys(missing)).items():
        for key, row in _observed(site, identity, group).items():
            image = row["image"]
            if key in before and image != before[key]:
                # Older releases stored just the image. During an interrupted roll the old
                # template may already be gone, so its pull policy cannot be reconstructed.
                if image == new[key]:
                    continue
                raise ValueError(f"Auxiliary workload differs from the accepted release: {key}")
            if not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image):
                raise ValueError(f"Auxiliary rollback requires the actual previous immutable image: {key}")
            if key in expected and image != expected[key]:
                raise ValueError(f"Auxiliary workload differs from the accepted release: {key}")
            before[key] = row
            changed = True
    if changed:
        inventory.write(path, before)
    return {key: image_of(before[key]) for key in new}


def apply(site, before, after, *, policies=None):
    """Change just the selected images, once per workload. Resume an interrupted roll in place."""
    if before.keys() != after.keys():
        raise ValueError("The transition must protect a prior image for every auxiliary container")
    for identity, group in _groups(site, after).items():
        if identity[0] == "docker":
            key, target = next(iter(group.items()))
            release_compose.apply(site, target, before[key], after[key])
            continue
        kubectl, meta, positions = _read(site, identity, group)
        patch = [{"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
                 {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]}]
        replacements = []
        for key, (path, image, policy) in positions.items():
            if image not in (before[key], after[key]):
                raise ValueError(f"Concurrent change to auxiliary workload image: {key}")
            desired = (policies or {}).get(key, policy)
            if after[key].startswith(site["formal"]["pull"] + "/sim-platform/") and desired == "Never":
                desired = "IfNotPresent"
            for field, current, proposed in (("image", image, after[key]), ("imagePullPolicy", policy, desired)):
                if current != proposed:
                    patch.append({"op": "test", "path": path + "/" + field, "value": current})
                    replacements.append({"op": "replace", "path": path + "/" + field, "value": proposed})
        kind, name = identity[2:]
        if replacements:
            subprocess.run([*kubectl, "patch", kind, name, "--type=json", "-p", json.dumps(patch + replacements)],
                           check=True, stdout=subprocess.DEVNULL)
        subprocess.run([*kubectl, "rollout", "status", kind + "/" + name, "--timeout", site["timeout"]], check=True)


def previous(directory, revision, required):
    if not required:
        return {}
    record = inventory.read(Path(directory) / ("workloads-" + revision + ".json"))
    return {key: record[key] if isinstance(record[key], str) else record[key]["image"] for key in required}


def bootstrap(site, directory, release, workload):
    """Read the declared containers of one Kubernetes workload from an accepted slot."""
    revision = release["revision"]
    if not inventory.REVISION.fullmatch(revision):
        raise ValueError("Workload recovery requires an accepted release revision")
    observed = inventory.read(Path(directory) / ("observed-" + revision + ".json"))
    if observed["revision"] != revision:
        raise ValueError("Workload observation belongs to a different release")
    registered = {
        key: row for key, row in targets(site).items()
        if row["kind"] != "ComposeService" and key.rsplit("/", 2)[0] == workload and key in observed["readyPods"]
    }
    if not registered:
        raise ValueError(f"No accepted workload bindings for {workload} at {revision}")
    images = previous(directory, revision, registered)
    prefix = site["formal"]["pull"] + "/sim-platform/"
    for key, target in registered.items():
        role = target["role"]
        allowed = {
            prefix + role + "@" + inventory.split_ref(row["source"])[1]
            for name, row in release["images"].items() if name.partition("/")[0] == role
        }
        if images[key] not in allowed:
            raise ValueError(f"Workload recovery image differs from its accepted role at {key}")
    return images


def restore(site, directory, revision, before, after):
    if not after:
        return
    record = inventory.read(Path(directory) / ("workloads-" + revision + ".json"))
    def restore_group(group):
        policies = {key: record[key]["pullPolicy"] for key in group if isinstance(record[key], dict) and "pullPolicy" in record[key]}
        apply(site, {key: before[key] for key in group}, {key: after[key] for key in group}, policies=policies)

    inventory.recover_each((", ".join(group), partial(restore_group, group)) for group in _groups(site, after).values())


def confirmed(site, directory, revision, images):
    """Persist observed template fields alongside the accepted release, including after rollback."""
    rows = {}
    for identity, group in _groups(site, images).items():
        for key, row in _observed(site, identity, group).items():
            image = row["image"]
            if image != images[key] or (image.startswith(site["formal"]["pull"] + "/sim-platform/") and row.get("pullPolicy") == "Never"):
                raise ValueError(f"Auxiliary workload cannot pull its accepted image: {key}")
            rows[key] = row
    inventory.write(Path(directory) / ("workloads-" + revision + ".json"), rows)
