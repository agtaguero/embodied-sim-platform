"""Read local Docker layer metadata for a retention simulation. Never predict physical disk credit."""

from itertools import accumulate
import json

if __package__:
    from . import local_build_inventory as inventory
else:
    import local_build_inventory as inventory


def _check(state):
    current = inventory.snapshot()
    # Free space fluctuates and is never credited by this diagnostic.
    for key in ("docker_device", "objects", "engine_ids"):
        if current[key] != state[key]:
            raise ValueError("Docker inventory changed before or during layer review")


def _chains(state):
    chains, totals = {}, {(): 0}
    ids = set(state["engine_ids"])
    fmt = "{{.Id}} {{.Size}} {{.RootFS.Type}} {{json .RootFS.Layers}}"
    for group in inventory._chunks(ids):
        for line in inventory.docker("image", "inspect", "--format", fmt, "--", *group):
            ident, size, kind, raw = line.split(" ", 3)
            layers = json.loads(raw) if raw != "null" else []
            if (ident not in ids or ident in chains or kind != "layers" or not size.isdecimal()
                    or not isinstance(layers, list) or not all(inventory.ID.fullmatch(x) for x in layers)):
                raise ValueError("Invalid Docker layer metadata")
            chain = chains[ident] = tuple(layers)
            if (totals.setdefault(chain, int(size)) != int(size)
                    or ident in state["objects"] and int(size) != state["objects"][ident]["size"]):
                raise ValueError("Conflicting logical sizes for a Docker layer chain")
    if chains.keys() != ids:
        raise ValueError("Incomplete Docker layer observation")
    return chains, totals


def _history(ident, chain, total, possibilities):
    # Docker history runs newest first. A zero is either metadata or a genuine
    # empty layer. Never zip nonzero rows to the filesystem layer positions.
    raw = inventory.docker("image", "history", "--no-trunc", "--human=false", "--format", "{{.Size}}", "--", ident)
    if not all(x.isdecimal() for x in raw):
        raise ValueError("Invalid Docker layer history")
    sizes = [int(x) for x in reversed(raw)]
    sums = list(accumulate(sizes, initial=0))
    positive = list(accumulate(map(bool, sizes), initial=0))
    count = len(chain)
    if sums[-1] != total or not positive[-1] <= count <= len(sizes):
        raise ValueError("Docker history cannot account for this layer chain")
    for prefix in range(1, count):
        key = chain[:prefix]
        if key not in possibilities:
            continue
        # Each side of the split needs at least as many layers as positive
        # rows and at most as many as all its rows. Intersect observations
        # from all images with this same ordered ancestry.
        feasible = {sums[k] for k in range(prefix, len(sizes) - count + prefix + 1)
                    if positive[k] <= prefix and positive[-1] - positive[k] <= count - prefix}
        if possibilities[key] is not None:
            feasible.intersection_update(possibilities[key])
        if not feasible:
            raise ValueError("Conflicting Docker histories for a shared prefix")
        possibilities[key] = feasible


def _prefixes(chain):
    return [chain[:n] for n in range(1, len(chain) + 1)]


def inspect_simulation(state, omit):
    """Count a layer only once per parent chain, including non-project and untagged images."""
    _check(state)
    chains, totals = _chains(state)
    removed = {key for key, row in state["objects"].items() if omit.issuperset(row["tags"])}
    retained = {p for key in chains.keys() - removed for p in _prefixes(chains[key])}
    seen, shared = set(retained), []
    for key in sorted(removed):
        paths = _prefixes(chains[key])
        common = next((p for p in reversed(paths) if p in seen), ())
        shared.append(common)
        seen.update(paths)

    possibilities = {p: {totals[p]} if p in totals else None for p in shared}
    for key in sorted(removed):
        _history(key, chains[key], totals[chains[key]], possibilities)
    _check(state)
    amount = sum(totals[chains[key]] for key in removed)
    return dict(engine_ids=len(chains), simulated_ids=len(removed),
                fully_shared_ids=sum(chains[key] in retained for key in removed),
                unique_chain_prefixes=len(seen - retained),
                unique_diff_ids=len({p[-1] for p in seen} - {p[-1] for p in retained}),
                logical_bytes_lower=amount - sum(max(possibilities[p]) for p in shared),
                logical_bytes_upper=amount - sum(min(possibilities[p]) for p in shared))
