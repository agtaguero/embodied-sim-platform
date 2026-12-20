"""Maintain readable local tags for released images already available on a Docker host."""

import json
import subprocess

if __package__:
    from .release_inventory import require_manifest
else:
    from release_inventory import require_manifest


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True)


def selected_host_images():
    containers = docker("ps", "-aq").split()
    selected = {}
    if containers:
        rows = docker("container", "inspect", "--format", "{{.Image}}\t{{.Config.Image}}", *containers)
        for row in rows.splitlines():
            ident, ref = row.split("\t", 1)
            selected.setdefault(ident, set()).add(ref)
    return selected


def released_host_alias(receipt, ident, selected, current, local_ids, authority, registry):
    if not registry or not receipt.get("role"):
        return False
    repo = "sim-platform/" + receipt["role"]
    name = authority + "/" + repo
    digest = receipt["manifest_digest"]
    for canonical, expected in current.items():
        repository, tag = canonical.rsplit(":", 1)
        if (repository, expected, local_ids.get(canonical)) != (name, digest, ident):
            continue
        if selected <= {canonical, name + "@" + digest, canonical + "@" + digest}:
            stored = registry.manifest(repo, tag, missing=True)
            return bool(stored and stored[0] == digest and
                        docker("image", "inspect", "--format", "{{.Id}}", canonical).strip() == ident)
    return False


def sync_host(state, authority, completed, holds, apply, catalog, release_tag, registry, *,
              candidate_holds=None, candidate_authorities=(), previous_authority=None, candidate_only=False):
    """A scoped discard may inspect active aliases, but never reconciles formal tags."""
    completed = tuple(completed)
    for receipt in completed:
        require_manifest(receipt)
    images = [json.loads(line) for line in docker("image", "ls", "-a", "--digests", "--no-trunc",
                                                  "--format", "{{json .}}").splitlines()]
    prefix = authority + "/sim-platform/"
    current = {}
    for key, row in state["current"]["images"].items():
        role = key.split("/")[0]
        current[prefix + role + ":" + row["tag"]] = row["source"].split("@")[1]
    # The Docker ID can be the config ID. Match repository manifest digests for release identity.
    local = {r["Repository"] + ":" + r["Tag"]: r for r in images if r["Tag"] != "<none>"}
    by_digest = {r["Digest"]: r["ID"] for r in images if r["Digest"] != "<none>"}
    by_digest.update({r["ID"]: r["ID"] for r in images})
    for receipt in completed:
        row = local.get(receipt.get("local_tag"))
        if row and row["ID"] == receipt.get("local_id"):
            by_digest[receipt["manifest_digest"]] = row["ID"]
    to_add = {}
    for tag, digest in current.items():
        if candidate_only or digest not in by_digest:
            continue
        ident = by_digest[digest]
        if tag in local and local[tag]["ID"] != ident:
            raise ValueError(f"Local release tag changed: {tag}")
        if tag not in local:
            to_add[tag] = ident
    for tag, ident in to_add.items():
        print("tag", tag, ident)
        if apply:
            docker("image", "tag", ident, tag)
            if docker("image", "inspect", "--format", "{{.Id}}", tag).strip() != ident:
                raise ValueError(f"Local tag verification failed: {tag}")
    selected = selected_host_images()
    managed = set() if candidate_only else {prefix + role for role in catalog}
    protected = selected.keys() | holds
    retired = {tag for tag, row in local.items() if row["Repository"] in managed and release_tag.fullmatch(row["Tag"])
               and tag not in current}
    # A formal Pod and a candidate Pod may use the same content through different repositories.
    candidate_protection = holds if candidate_holds is None else candidate_holds
    local_ids = {tag: row["ID"] for tag, row in local.items()}
    if apply:
        local_ids.update(to_add)
    finished = set()
    deferred = set()
    for receipt in completed:
        tag = receipt.get("local_tag", "")
        if not tag.startswith("sim-platform-build/"):
            continue
        names = [tag, *(host + "/" + tag for host in candidate_authorities or (authority,))]
        for name in names:
            if name in local:
                row, digest = local[name], receipt["manifest_digest"]
                if row["ID"] != receipt.get("local_id") and (candidate_only or digest not in {row["ID"], row["Digest"]}):
                    raise ValueError(f"Completed build tag no longer matches its receipt: {name}")
                if not candidate_protection.isdisjoint({digest, row["ID"], row["Digest"]}):
                    deferred.add(tag)
                elif row["ID"] in selected and not released_host_alias(
                        receipt, row["ID"], selected[row["ID"]], current, local_ids, authority, registry):
                    deferred.add(tag)
                else:
                    finished.add(name)
    remove = finished | {tag for tag in retired if local[tag]["Digest"] not in holds and local[tag]["ID"] not in protected}
    for tag in sorted(remove):
        ident = local[tag]["ID"]
        print("untag", tag, ident)
        if apply:
            rollback = state.get("rollback")
            for key, row in (rollback["images"] if rollback else {}).items():
                repo = "sim-platform/" + key.split("/")[0]
                if tag == authority + "/" + repo + ":" + row["tag"]:
                    if not registry or registry.manifest(repo, row["tag"])[0] != row["source"].split("@")[1]:
                        raise ValueError(f"Verify the rollback on --registry before removing {tag}")
            if docker("image", "inspect", "--format", "{{.Id}}", tag).strip() != ident:
                raise ValueError(f"Image changed before removal: {tag}")
            docker("image", "rm", "--no-prune", tag)

    if not candidate_only and previous_authority and previous_authority != authority:
        selected_refs = {ref for refs in selected.values() for ref in refs}
        for new, digest in current.items():
            old = previous_authority + "/" + new.removeprefix(authority + "/")
            row = local.get(old)
            if not row or old in selected_refs or row["ID"] in holds or digest in holds:
                continue
            if to_add.get(new, local.get(new, {}).get("ID")) != row["ID"]:
                continue
            print("replace-local-alias", old, new)
            if apply:
                repo_tag = new.removeprefix(authority + "/")
                repo, tag = repo_tag.rsplit(":", 1)
                if not registry or registry.manifest(repo, tag)[0] != digest:
                    raise ValueError(f"Formal tag not readable: {new}")
                for name in (old, new):
                    if docker("image", "inspect", "--format", "{{.Id}}", name).strip() != row["ID"]:
                        raise ValueError(f"Local tag changed during migration: {name}")
                docker("image", "rm", "--no-prune", old)
    return deferred
