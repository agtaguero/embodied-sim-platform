"""Maintain readable local tags for released images already available on a Docker host."""

import json
import subprocess


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True)


def sync_host(state, authority, completed, holds, apply, catalog, release_tag, registry, *, promoted=False, previous_authority=None):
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
        row = local.get(receipt["local_tag"])
        if row and row["ID"] == receipt.get("local_id"):
            by_digest[receipt["manifest_digest"]] = row["ID"]
    to_add = {}
    for tag, digest in current.items():
        if digest not in by_digest:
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
    container_ids = docker("ps", "-aq").split()
    used = set()
    if container_ids:
        used.update(docker("container", "inspect", "--format", "{{.Image}}", *container_ids).splitlines())
    managed = {prefix + role for role, recipe in catalog.items() if "dockerfile" in recipe}
    protected = used | holds
    retired = {tag for tag, row in local.items() if row["Repository"] in managed and release_tag.fullmatch(row["Tag"])
               and tag not in current}
    # A candidate for an accepted artifact is now available by its immutable release name.
    finished = set()
    if promoted:
        recorded = {row["source"].split("@")[1] for slot in state.values() if slot for row in slot["images"].values()}
        finished.update(tag for tag, row in local.items() if tag.removeprefix(authority + "/").startswith("sim-platform-build/")
                        and (row["Digest"] in recorded or row["ID"] in recorded))
    for receipt in completed:
        tag = receipt["local_tag"]
        if not tag.startswith("sim-platform-build/"):
            continue
        for name in (tag, authority + "/" + tag):
            if name in local:
                row, digest = local[name], receipt["manifest_digest"]
                if digest not in {row["ID"], row["Digest"]} and row["ID"] != receipt.get("local_id"):
                    raise ValueError(f"Completed build tag no longer matches its receipt: {name}")
                if digest not in holds:
                    finished.add(name)
    remove = {tag for tag in retired | finished if local[tag]["Digest"] not in holds and local[tag]["ID"] not in protected}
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

    if previous_authority and previous_authority != authority:
        selected = set()
        if container_ids:
            selected.update(docker("container", "inspect", "--format", "{{.Config.Image}}", *container_ids).splitlines())
        for new, digest in current.items():
            old = previous_authority + "/" + new.removeprefix(authority + "/")
            row = local.get(old)
            if not row or old in selected or row["ID"] in holds or digest in holds:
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
