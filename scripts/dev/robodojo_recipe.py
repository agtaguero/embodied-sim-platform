"""Bind ordinary staging and publication to the reviewed RoboDojo software, using only stdlib."""

from hashlib import sha256
import json

if __package__:
    from .wheel_inputs import locked_wheel_requirements
else:
    from wheel_inputs import locked_wheel_requirements


BENCH = "bench-robodojo"
POLICY = "policy-pi05-robodojo"
PROFILES = {BENCH: "robodojo", POLICY: "policy-robodojo-pi05"}
SPECS = "config/runtime-specs/"
INPUTS = SPECS + "robodojo/image-inputs/"
EXCEPTIONS = {
    BENCH: ["isaacsim-kernel", "fastapi", "==0.115.7", "0.121.3"],
    POLICY: ["lerobot", "rerun-sdk", "<0.27.0,>=0.24.0", "0.22.1"],
}


def projection(role, sources):
    # Evaluation checks the policy even with a remote peer. The peer needs no simulator checkout.
    if role == POLICY:
        return [{**sources[0], "paths": [".gitignore", ".gitmodules", "LICENSE", "env_cfg"]}, sources[1]]
    if role == BENCH:
        return sources
    raise ValueError("Unrecognized RoboDojo source selection")


def selection(worker, backend, sources, editables):
    """Pin filenames as well as bytes, gitlinks, path selections and editable installation order."""
    fields = dict(worker=worker, backend=backend, sources=sources, editable_sources=editables)
    return {key: sha256(json.dumps(value, sort_keys=True).encode()).hexdigest() for key, value in fields.items()}


def review_lock(review):
    """Retain the portable part of a completed robodojo_candidate dependency and source review."""
    role = review["role"]
    workspace = review["checkout"]["workspace"]
    if (review["schema"] != "sim-platform-robodojo-context.v1" or review["checkout"]["role"] != role
            or review["source_checkouts_checked"] is not True or review["upstream_dependencies_satisfied"] is not False
            or review["release_eligible"] is not False or review["base_dependency_conflicts"] != [EXCEPTIONS[role]]
            or any(p["declaration_conflicts"] or p.get("build_conflicts") for p in workspace["projects"].values())):
        raise ValueError("Expected a completed RoboDojo software review with its original compatibility exception")
    return {
        "schema": "sim-platform-robodojo-software.v1", "role": role,
        "selection_sha256": selection(review["worker"], review["backend"], review["sources"],
                                      workspace["editable_sources"]),
        "package_lock_sha256": workspace["package_lock_sha256"],
        "policy_files": review["checkout"]["policy_files"],
        **{key: review[key] for key in ("proposal_sha256", "products_lock_sha256", "wheel_lock_sha256",
                                        "profile_review", "selected_extras")},
    }


def proof(role, spec, native, read):
    """Replay the pinned review. The image independently checks pip, imports, sources and installed versions."""
    name = PROFILES[role]
    prefix = SPECS + name + "/"
    stem = prefix + "image-inputs/" + ("evaluation" if role == BENCH else "policy")
    review = json.loads(read(stem + "-review.lock.json"))
    proposal = read(INPUTS + "candidate.json")
    candidate = json.loads(proposal)
    products = read(stem + "-products.lock.json")
    runtime, = spec["runtimes"]
    worker, = native["runtimes"]
    declared = read(INPUTS + "sources.lock.json")
    revisions = {r["component"] or ".": r["commit"] for r in native["sources"]}
    backend = native.get("backend_wheels", {}).get("wheels", {})
    policy = json.loads(read(SPECS + "policy-robodojo-pi05/source.json"))
    profile = review["profile_review"]
    if (review["schema"] != "sim-platform-robodojo-software.v1" or review["role"] != role
            or sha256(proposal).hexdigest() != review["proposal_sha256"]
            or any(spec[k] != candidate[k] for k in ("base_image", "runtime_python_image", "system_packages"))
            or sha256(declared).hexdigest() != candidate["sources_sha256"]
            or spec["sources"] != projection(role, json.loads(declared)["sources"])
            or set(policy["source_revisions"]) != {".", "XPolicyLab"}
            or not policy["source_revisions"].items() <= revisions.items()
            or sha256(read(prefix + "packages.lock")).hexdigest() != review["package_lock_sha256"]
            or sha256(products).hexdigest() != review["products_lock_sha256"]
            or json.loads(products)["wheel_lock_sha256"] != review["wheel_lock_sha256"]
            or candidate["dependency_profile_sha256"] != profile["sha256"] or profile["profile"] != name
            or sha256(read(SPECS + "dependency-profiles.json")).hexdigest() != profile["sha256"]
            or len(policy["files_sha256"]) != review["policy_files"]):
        raise ValueError("RoboDojo recipe differs from the candidate or its original inputs")
    if (runtime["name"] != name or runtime["version"] != "3.11"
            or runtime["python"] != "/app/.runtimes/python/worker/bin/python3.11"
            or runtime["lock_sha256"] != review["wheel_lock_sha256"]
            or ("backend_wheels" in spec) != (role == POLICY) or ("backend_wheels" in native) != (role == POLICY)
            or worker.get("editable_sources") != runtime["editable_sources"]
            or selection(worker["staged_wheels"], backend, native["sources"], runtime["editable_sources"])
            != review["selection_sha256"]):
        raise ValueError("RoboDojo inputs differ from the reviewed software selection")
    raw = read(prefix + runtime["lock"])
    lines = locked_wheel_requirements(raw)
    versions = dict(line.split()[0].split("==") for line in lines)
    owner, dependency, specifier, selected = EXCEPTIONS[role]
    exception = dict(package=owner, version=versions[owner], requirement=dependency + specifier,
                     selected=selected, status="recorded-conflict")
    if (sha256(raw).hexdigest() != runtime["lock_sha256"] or len(versions) != len(lines)
            or len(versions) != len(worker["staged_wheels"]) or versions[dependency] != selected
            or profile["exceptions"] != [exception]):
        raise ValueError("Wrong RoboDojo wheel closure or compatibility exception")
    return dict(role=role, packages=versions, backend=backend, policy_files=review["policy_files"], profile=profile)
