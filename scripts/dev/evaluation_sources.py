"""Verify only the Git source inputs consumed by each held evaluation image."""

from hashlib import sha256
import json

if __package__:
    from . import build_capability_image as build, openpi_sources, plan_image_updates as updates
else:
    import build_capability_image as build
    import openpi_sources
    import plan_image_updates as updates


# A role cannot redirect its source family or silently use another image's sparse pack.
CHECKOUTS = {
    "bench-libero": [("libero-source", "libero", None)],
    "bench-robocasa": [
        ("robocasa-source", "robocasa", None),
        ("robocasa-robosuite-source", "robocasa/image-inputs", None),
    ],
    "bench-robotwin": [
        ("robotwin-source", "robotwin", None),
        ("robotwin-source/XPolicyLab", "robotwin/image-inputs", "XPolicyLab"),
        ("robotwin-curobo-source", "robotwin", "curobo"),
    ],
    "policy-octo": [("policy-octo-source", "policy-octo", None), ("simpler-source", "simpler", None)],
}
ALIASES = {"robocasa-source": "robocasa-evaluation-source", "robotwin-curobo-source": "robotwin-curobo-build-source"}
PROTOCOLS = {
    "bench-libero": "libero-vla-default.v1",
    "bench-robocasa": "robocasa-pretrain-default.v4",
    "bench-robotwin": "robotwin-serial-native.v4",
    "policy-octo": "simpler-octo-bridge.v1",
}
ACTION = "simpler_env/utils/action/action_ensemble.py"
EXTERNAL = {
    "libero-source": ("libero/libero/assets", "libero/libero/bddl_files", "libero/libero/init_files"),
    "robotwin-source": ("assets", "data", "XPolicyLab"),
    "robotwin-source/XPolicyLab": ("policy",),
    "robotwin-curobo-source": ("src/curobo/content/assets",),
    "robocasa-source": ("robocasa/models/assets",),
    "robocasa-robosuite-source": ("robosuite/models/assets",),
    "simpler-source": ("ManiSkill2_real2sim",),
}


def selection(read, role):
    doc = json.loads(read(updates.EVALUATION_SOURCES[role]))
    sources = doc["sources"]
    if (doc["schema"] != "sim-platform-evaluation-git.v1" or doc["role"] != role
            or [(s["destination"], s["family"], s.get("component")) for s in sources] != CHECKOUTS[role]):
        raise ValueError("Unexpected evaluation checkout or role")
    for source in sources:
        destination = source["destination"]
        if ("protocol" in source or source["checkout"] != ALIASES.get(destination, destination)
                or source["paths"] != sorted(set(source["paths"]))):
            raise ValueError("Invalid evaluation source selection")
        build.native_source_record(source, read)
        for tree in EXTERNAL.get(destination, ()):
            if any((p + "/").startswith(tree + "/") or (tree + "/").startswith(p + "/") for p in source["paths"]):
                raise ValueError("Source selection intersects a separately managed tree")
    return sources


def _verify_files(directory, expected):
    for name, digest in expected.items():
        path = directory / build.source_path(name)
        if not path.is_file() or path != path.resolve() or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Evaluation file differs from its registered source: " + name)


def _protocol(read, role, sources):
    from local_platform.evaluation_protocols import catalog

    protocol = PROTOCOLS[role]
    read("config/evaluation-protocols/index.json")
    raw = read("config/evaluation-protocols/" + protocol + ".json")
    if catalog.protocol_retired(protocol):
        raise ValueError("Expected an active evaluation protocol")
    current = catalog.get_protocol(protocol, expected_sha256=catalog.digest(json.loads(raw)))
    pinned = {s["id"]: s for s in current["sources"]}
    roots = {}
    for source_id, (record, path) in sources.items():
        spec = pinned[source_id]
        if (record["commit"] != spec["revision"]
                or record["repository"].removesuffix(".git") != spec["repository"].removesuffix(".git")):
            raise ValueError("Protocol Git source differs from runtime registration")
        roots[source_id] = path
    proof = catalog.inspect_sources(protocol, roots, expected_sha256=current["sha256"])
    # Simpler's simulator files belong to the peer image.
    selected = [r for r in proof["files"] if r["source_id"] in roots]
    if role == "policy-octo":
        policy = json.loads(read(updates.SPECS + "policy-octo/source.json"))["native_policy"]
        wanted = {ACTION, policy["path"]}
        selected = [r for r in selected if r["source_id"] == "octo" or r["path"] in wanted]
        if {r["path"] for r in selected if r["source_id"] == "simpler"} != wanted:
            raise ValueError("Missing native Octo policy or action ensemble in protocol")
    if {r["source_id"] for r in selected} != roots.keys() or any(r["status"] != "matched" for r in selected):
        raise ValueError("Missing or changed evaluation protocol input")
    return {"id": protocol, "sha256": current["sha256"], "matched": len(selected),
            "other_role_files": len(proof["files"]) - len(selected)}


def evaluator(root, pin, materials, read):
    """The simulator imports the upstream evaluator and client, even with a separate inference process."""
    from local_platform.evaluation_protocols import catalog

    spec = json.loads(read(updates.SPECS + "policy-pi05-robocasa/source.json"))
    protocol = catalog.get_protocol(PROTOCOLS["bench-robocasa"])
    registered, = [s for s in protocol["sources"] if s["id"] == "robocasa-openpi"]
    names = {f["path"] for f in registered["files"]}
    client = {f["path"] for f in spec["files"] if f["path"].startswith("packages/openpi-client/src/")}
    if not client or "examples/robocasa/main.py" not in names:
        raise ValueError("Incomplete RoboCasa client or evaluator registration")
    selected = openpi_sources.fork_files(root, pin, spec, include=names | client)
    directory = materials / "sources/robocasa-openpi"
    directory.mkdir()
    for name in sorted(names | client):
        path = directory / build.source_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(selected[name])
    return {"commit": spec["revision"], "repository": spec["repo"], "repack_sha256": pin,
            "client_files": len(client), "verified_files": len(spec["files"]), "upstream_archive_verified": False}


def verify(materials, records, read, role, *, evaluator=None):
    root = materials / "sources"
    main = root / records[0]["destination"]
    sources = {role.removeprefix("bench-"): (records[0], main)}
    if role == "bench-libero":
        from local_platform.libero_execution.reference import REFERENCE_SOURCE_FILES

        _verify_files(main, REFERENCE_SOURCE_FILES)
        # source_identity reports the editable installation's registered origin.
        build.bind_editable(root, records, {"directory": "libero-source"})
    elif role == "bench-robotwin":
        directory = root / "robotwin-curobo-source"
        if not (directory / "src/curobo/content/configs/robot/ur10e.xrdf").is_file():
            raise ValueError("Missing cuRobo package configuration")
        if not (main / "XPolicyLab/client_server/ws/__init__.py").is_file():
            raise ValueError("Missing XPolicyLab evaluator client")
    elif role == "bench-robocasa":
        if evaluator is None:
            raise ValueError("Missing verified RoboCasa evaluator")
        sources["robocasa-openpi"] = (evaluator, root / "robocasa-openpi")
        for item in records:
            build.bind_editable(root, records, {"directory": item["destination"]})
    elif role == "policy-octo":
        spec = json.loads(read(updates.SPECS + "policy-octo/source.json"))
        policy = spec["native_policy"]
        bridge = root / records[1]["destination"]
        if (spec["source_directory"] != ".runtimes/sources/" + main.name
                or records[1]["commit"] != policy["revision"] or records[1]["repository"] != policy["repository"]):
            raise ValueError("Octo requires its pinned Simpler policy")
        _verify_files(main, spec["files"])
        _verify_files(bridge, {policy["path"]: policy["sha256"]})
        build.bind_editable(root, records, {"directory": "policy-octo-source"})
        sources = {"octo": (records[0], main), "simpler": (records[1], bridge)}
    proof = _protocol(read, role, sources)
    if evaluator is not None:
        proof["evaluator"] = evaluator
    return {"role": role, "protocol": proof, "revisions": {r["destination"]: r["commit"] for r in records}}
