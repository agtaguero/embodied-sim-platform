"""Candidate intake and two-phase promotion for a single deployment site."""

import hashlib
from functools import partial
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

if __package__:
    from . import cpu_pilot_qualification as cpu
    from .build_capability_image import (
        editable_owner, editable_packages, editable_settings, mimicgen_inputs, runtime_environment, verify_mimicgen_sources,
        group_lock, local_git_env, locked_wheel_requirements, native_source_record, platform_groups, vendor_inventory,
    )
    from .build_capability_image import locked_build_inputs
    from .plan_image_updates import check_control_rollback, native_lock_path
    from . import local_image_store, plan_image_release, release_oci, release_inventory as inventory
    from . import release_chart, release_helm, release_workloads, site_chart, site_delivery, site_promotion, site_qualifications
    from .collect_image_references import collect
    from .release_gc import compact
    from .release_host import sync_host
    from .release_registry import DIGEST, Registry, split_ref
    from .release_site import bindings_digest, chart_reader, frozen_task_holds, image_overlay, observed_settings, settings_digest
    from .release_site import (check_auxiliary_models, check_values, command_json, image_bindings, live_readback, observed_digest,
                               model_baseline, pin, records, runtime_ids, site_for_revision, verify_models)
else:
    import cpu_pilot_qualification as cpu
    from build_capability_image import (
        editable_owner, editable_packages, editable_settings, mimicgen_inputs, runtime_environment, verify_mimicgen_sources,
        group_lock, local_git_env, locked_wheel_requirements, native_source_record, platform_groups, vendor_inventory,
    )
    from build_capability_image import locked_build_inputs
    from plan_image_updates import check_control_rollback, native_lock_path
    import local_image_store
    import plan_image_release
    import release_oci
    import release_inventory as inventory
    import release_workloads
    import release_helm
    import release_chart
    import site_chart
    import site_delivery
    import site_promotion
    import site_qualifications
    from collect_image_references import collect
    from release_gc import compact
    from release_host import sync_host
    from release_registry import DIGEST, Registry, split_ref
    from release_site import bindings_digest, chart_reader, frozen_task_holds, image_overlay, observed_settings, settings_digest
    from release_site import (check_auxiliary_models, check_values, command_json, image_bindings, live_readback, observed_digest,
                               model_baseline, pin, records, runtime_ids, site_for_revision, verify_models)


def client(settings):
    return Registry(settings["url"], settings.get("credentials"), settings.get("ca"), settings.get("uploadMiBps"))


def committed_file(commit, path):
    return subprocess.check_output(
        ["git", "-C", str(inventory.ROOT), "cat-file", "blob", commit + ":" + path], env=local_git_env()
    )


def check_native_inputs(receipt, recipe):
    commit, role = receipt["source_commit"], receipt["role"]
    read = partial(committed_file, commit)
    catalog = json.loads(read("config/kubernetes/images/catalog.json"))
    if catalog.get(role) != recipe:
        raise ValueError("Role registration differs from the build commit")
    path = recipe["materials"]
    raw = read(path)
    if receipt.get("native_recipe") != {"path": path, "sha256": hashlib.sha256(raw).hexdigest()}:
        raise ValueError("Native recipe differs from the build commit")

    def locked(entry):
        content = read(native_lock_path(path, entry))
        if hashlib.sha256(content).hexdigest() != entry["lock_sha256"]:
            raise ValueError("Native package locks differ from the build commit")
        return content

    spec = json.loads(raw)
    bases = {"PYTHON_IMAGE": spec["base_image"]}
    if "runtime_python_image" in spec:
        bases["NATIVE_PYTHON_IMAGE"] = spec["runtime_python_image"]
    platform = platform_groups(lambda name: read("config/requirements/" + name), "native")
    digests = {key: hashlib.sha256(group_lock(lines)).hexdigest() for key, lines in platform.items()}
    native = receipt.get("native", {})
    bindings = {r["catalog_id"]: r["name"] for r in spec["runtimes"] if "catalog_id" in r}
    if (not isinstance(native, dict) or receipt.get("base_images") != bases
            or receipt.get("platform_lock_sha256") != digests
            or native.get("runtime_python_image") != spec.get("runtime_python_image")
            or native.get("system_sha256") != spec.get("system_packages", {}).get("lock_sha256")
            or native.get("renderer_sha256") != spec.get("renderer_packages", {}).get("lock_sha256")
            or ("renderer_packages" in spec and role != "bench-robodojo")
            or native.get("catalog_bindings") != bindings or not isinstance(native.get("runtimes"), list)
            or len(native["runtimes"]) != len(spec["runtimes"])):
        raise ValueError("Native bases, runtime bindings or locks differ from the build commit")
    if "build_inputs" in spec or "build_inputs" in native:
        items = locked_build_inputs(spec)
        if (not items or locked_build_inputs(native) != items
                or not {row["sha256"] for row in items} <= set(receipt.get("material_catalog", {}).get("objects", []))):
            raise ValueError("Build input receipt differs from the build commit")
    for field in ("system_packages", "renderer_packages"):
        if field in spec:
            locked(spec[field])
    if (role in {"bench-robocasa", "policy-openpi-robocasa"}
            or {"openpi_fork", "robocasa_simulation"} & (spec.keys() | native.keys())):
        if __package__:
            from . import robocasa_image
        else:
            import robocasa_image
        robocasa_image.check_receipt(read, role, spec, native)
    plan_image_release.verify_backend(spec, native, role, path, read)
    if not any("compatibility" in runtime for runtime in spec["runtimes"]):
        sources = [native_source_record(source, read)[0] for source in spec["sources"]]
        if native.get("sources") != sources:
            raise ValueError("Native source receipts differ from the build commit")
    for runtime, row in zip(spec["runtimes"], native["runtimes"]):
        lines = locked_wheel_requirements(locked(runtime))
        expected = runtime_environment(runtime)
        expected.update(editable_settings(runtime))
        for package in editable_packages(runtime):
            if "checkout" in package:
                editable_owner(native["sources"], package)
        if "compatibility" in runtime:
            if len(spec["runtimes"]) != 1 or spec["sources"]:
                raise ValueError("MimicGen requires an isolated four-source image")
            expected["compatibility"] = mimicgen_inputs(read, runtime, lines)
            verify_mimicgen_sources(expected["compatibility"], native.get("sources"))
        if not isinstance(row, dict) or not isinstance(row.get("staged_wheels"), dict):
            raise ValueError("Native runtime requires its staged wheel inventory")
        if "vendor_wheels" in runtime:
            vendor = vendor_inventory(locked(runtime["vendor_wheels"]), lines, runtime["version"])
            if row.get("vendor_wheels") != vendor or any(
                row["staged_wheels"].get(pin["install_as"]) != pin["sha256"] for pin in vendor.values()
            ):
                raise ValueError("Vendor wheel receipts differ from the build commit")
            expected["vendor_wheels"] = vendor
        if {k: v for k, v in row.items() if k != "staged_wheels"} != expected:
            raise ValueError("Native runtime settings or locks differ from the build commit")


def check_receipt(receipt, catalog, *, retiring=False):
    role = receipt["role"]
    recipe = catalog[role]
    digest = inventory.require_manifest(receipt)
    # Keep the historical check-* grammar for retirement only, including pre cold/warm tags.
    if not retiring and ("build_check" in receipt or ":check-" in str(receipt.get("local_tag", ""))):
        raise ValueError("A cache check cannot enter a release")
    if "local_oci" in receipt and (
        receipt["local_oci"] != local_image_store.MARKER or "build_check" in receipt
        or "archive" in recipe or "upstream" in recipe or receipt.get("local_id") == receipt.get("manifest_digest")
    ):
        raise ValueError("Expected a sealed local OCI candidate for a project build")
    if "archive" in recipe:
        if (set(receipt) != {"role", "archive", "manifest_digest"} or digest != recipe["digest"]
                or receipt["archive"] != recipe["archive"] + "@" + digest):
            raise ValueError(f"Unregistered archived source for {role}")
        path, target = recipe["dockerfile"], recipe["target"]
        definition = committed_file(recipe["recipeRevision"], path)
        if (hashlib.sha256(definition).hexdigest() != recipe["dockerfileSha256"]
                or not re.search(rb"^FROM .+ AS " + re.escape(target.encode()) + rb"\s*$", definition, re.I | re.M)):
            raise ValueError("Archived source differs from its registered Dockerfile")
        return role, digest, path + "#" + target
    if "upstream" in recipe:
        if "upstream_index" in receipt or "platform" in receipt:
            release_oci.checked_receipt(receipt, recipe)
        elif digest != recipe.get("digest") or receipt.get("upstream") != recipe["upstream"] + "@" + digest:
            raise ValueError(f"Unregistered upstream source for {role}")
        return role, digest, None
    commit, path, target = receipt["source_commit"], receipt["dockerfile"], receipt.get("target")
    local_repo, sep, tag = receipt["local_tag"].partition(":")
    if (receipt.get("schema") != "sim-platform-image-receipt.v1" or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or not sep or local_repo != "sim-platform-build/" + role
            or not inventory.CANDIDATE_TAG.fullmatch(tag) or "-g" + commit[:12] + "-" not in tag
            or not DIGEST.fullmatch(receipt["local_id"])):
        raise ValueError("Invalid build receipt or local candidate identity")
    allowed = {(recipe["dockerfile"], recipe.get("target")),
               (inventory.LAYER, "web" if role == "web" else "application")}
    if role == "bench-robotwin":
        allowed.add((inventory.LAYER, "robotwin-installation"))
    if (path, target) not in allowed:
        raise ValueError(f"Unregistered Dockerfile or target for {role}")
    definition = committed_file(commit, path)
    if (receipt["dockerfile_sha256"] != hashlib.sha256(definition).hexdigest()
            or (target and not re.search(rb"^FROM .+ AS " + re.escape(target.encode()) + rb"\s*$", definition, re.I | re.M))):
        raise ValueError("Receipt does not match its committed Dockerfile")
    if "materials" in recipe and path == recipe["dockerfile"]:
        check_native_inputs(receipt, recipe)
    return role, digest, path + ("#" + target if target else "")


def candidate_tag(receipt):
    if "archive" in receipt:
        return "archive-" + receipt["manifest_digest"][7:19]
    if "upstream" in receipt:
        return "upstream-" + receipt["manifest_digest"][7:19]
    return receipt["local_tag"].partition(":")[2]


def revision_number(revision):
    if not isinstance(revision, str) or not inventory.REVISION.fullmatch(revision):
        raise ValueError("Expected a release revision such as r44")
    return int(revision[1:])


def _candidate_path(site, receipt):
    digest = inventory.require_manifest(receipt)
    role = receipt["role"]
    if not inventory.VARIANT.fullmatch(role):
        raise ValueError("Expected one candidate role")
    return Path(site["candidateDirectory"]) / role / (digest[7:] + ".json")


def _require_same_build(previous, receipt):
    if ("local_tag" in previous or "local_tag" in receipt) and (
        plan_image_release.fingerprint(previous) != plan_image_release.fingerprint(receipt)
    ):
        raise ValueError("A different project build receipt already owns this candidate digest")


def _completed_builds(site, paths, catalog):
    # Read once under the publisher lock, before deployment, rollback or retirement.
    selected = {}
    for supplied in paths:
        receipt = inventory.read(supplied)
        check_receipt(receipt, catalog, retiring=True)
        path = _candidate_path(site, receipt)
        if path.exists():
            _require_same_build(inventory.read(path)["receipt"], receipt)
        _require_same_build(selected.setdefault(path, receipt), receipt)
    return list(selected.values())


def manual_plan(path):
    plan = inventory.read(path)
    if "delivery" in plan.get("rebuild", {}):
        raise ValueError("A local main event requires an independently pinned site plan")
    return plan


def stage_record(site, args, catalog, *, request=None):
    qualification_inputs = getattr(args, "qualification_inputs", False)
    if qualification_inputs and request is None:
        raise ValueError("--qualification-inputs requires a pinned site plan")
    receipt = request.sealed(args.receipt) if request else inventory.read(args.receipt)
    inventory.require_manifest(receipt)
    planned = None
    plan_path = getattr(args, "for_plan", None)
    if plan_path:
        plan = request.plan if request else manual_plan(plan_path)
        planned = plan["revision"]
        state_file = Path(site["stateDirectory"]) / "releases.json"
        state = inventory.read(state_file) if state_file.exists() else None
        current = revision_number(state["current"]["revision"]) if state else 0
        if "rebuild" in plan and request is None:
            changes = plan_image_release.verify_plan(inventory.ROOT, state, plan)
            plan_image_release.verify_receipt(inventory.ROOT, plan, receipt, changes)
        if (revision_number(planned) <= current
                or plan["images"].get(receipt["role"]) != receipt["manifest_digest"]):
            raise ValueError("The future release plan must select this exact role and digest")
    path = _candidate_path(site, receipt)
    existing = inventory.read(path) if path.exists() else None
    if existing:
        _require_same_build(existing["receipt"], receipt)
    if existing and existing.get("retireLocal"):
        existing = None  # This verified stage begins a new retention period after discard.
    record = dict(existing) if existing else {"staged": time.time(), "receipt": receipt}
    prior = record["receipt"]
    if "upstream_index" in receipt and prior != receipt:
        if (any(prior.get(key) != receipt[key] for key in ("role", "platform", "manifest_digest"))
                or not release_oci.previous_index(prior, catalog[receipt["role"]])):
            raise ValueError("Candidate receipt conflicts with the staged upstream platform")
        record["receipt"] = receipt
    if planned is not None:
        record["plannedRevision"] = planned
        marker = cpu.stage_binding(site, plan_path, plan, args.receipt, receipt) if not request else None
        if marker:
            pending = state_file.with_name("pending.json")
            if state is not None or state_file.is_symlink() or pending.is_symlink() or pending.exists():
                raise ValueError("CPU pilot staging requires an empty site ledger")
            record[cpu.STAGE] = marker
        elif cpu.STAGE in record:
            if state is None:
                raise ValueError("The candidate is still staged for the initial CPU pilot")
            del record[cpu.STAGE]
        if not request:
            record.pop("deliveryPlanSha256", None)
    if request:
        record["deliveryPlanSha256"] = request.token
        request.guard()
    ref = stage(site, receipt, catalog, archive_registry=getattr(args, "archive_registry", None),
                oci_archive=getattr(args, "oci_archive", None), oci_store=getattr(args, "oci_store", None))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if record != existing:
        inventory.write(path, record)
    if qualification_inputs:
        request.guard()
        staged = _staging_digest(site, receipt, request)
        if staged != plan_image_release.fingerprint(record):
            raise ValueError("The staging record changed before returning the Job inputs")
        print(json.dumps(dict(role=receipt["role"], image=ref, annotations={
            QUALIFICATION_PLAN: request.token, QUALIFICATION_STAGE: staged,
        }), sort_keys=True))
    else:
        print(ref)


def verify_archive_revision(registry, repo, digest, recipe):
    manifest = json.loads(registry.manifest(repo, digest)[2])
    descriptor = manifest.get("config")
    if not descriptor or not DIGEST.fullmatch(descriptor["digest"]):
        raise ValueError("Archived receiver needs a platform-specific image configuration")
    _, _, raw = registry.request("GET", f"/v2/{repo}/blobs/{descriptor['digest']}")
    if (len(raw) != descriptor["size"] or "sha256:" + hashlib.sha256(raw).hexdigest() != descriptor["digest"]
            or (json.loads(raw).get("config", {}).get("Labels") or {}).get("org.opencontainers.image.revision") != recipe["sourceRevision"]):
        raise ValueError("Archived image differs from its recorded build revision")


def stage(site, receipt, catalog, *, archive_registry=None, oci_archive=None, oci_store=None):
    role, digest, recipe = check_receipt(receipt, catalog)
    if ("local_oci" in receipt) != (oci_store is not None) or (oci_store and (archive_registry or oci_archive)):
        raise ValueError("Use --oci-store only with its sealed local build receipt")
    local = local_image_store.StoredImage(oci_store, receipt) if oci_store is not None else None
    if "upstream" in catalog[role]:
        release_oci.check_site(site, receipt)
    if ("upstream_index" in receipt) != (oci_archive is not None) or (oci_archive and archive_registry):
        raise ValueError("Use --oci-archive only with the matching offline platform receipt")
    cfg = site["candidate"]
    dest = client(cfg)
    authority = urlsplit(dest.url).netloc
    tag = candidate_tag(receipt)
    repo = "sim-platform-build/" + role
    old = dest.manifest(repo, tag, missing=True)
    if old and old[0] != digest:
        raise ValueError("This candidate tag already identifies another build")
    if local is not None:
        dest.copy(local.source, digest, repo, tag, origin=local)
    elif oci_archive:
        with release_oci.open_archive(oci_archive, receipt, catalog[role]) as origin:
            dest.copy(origin.source, digest, repo, tag, origin=origin)
    elif "archive" in receipt:
        archived = catalog[role]
        if not old:
            if not archive_registry or urlsplit(archive_registry).hostname not in {"127.0.0.1", "::1"}:
                raise ValueError("Staging an archived role needs its restored loopback registry")
            source = Registry(archive_registry)
            verify_archive_revision(source, archived["archive"], digest, archived)
            dest.copy(archived["archive"], digest, repo, tag, origin=source)
        verify_archive_revision(dest, repo, digest, archived)
    elif archive_registry:
        raise ValueError("An archive registry is only applicable to a registered archived role")
    elif not old:
        with tempfile.TemporaryDirectory() as tmp:
            auth = dest.headers["Authorization"].removeprefix("Basic ")
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({"auths": {authority: {"auth": auth}}}))
            config.chmod(0o600)
            remote = f"{authority}/{repo}:{tag}"
            if recipe:
                local = receipt["local_tag"]
                inspected = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", local], text=True)
                if inspected.strip() != receipt["local_id"]:
                    raise ValueError("Local tag no longer points to the recorded build")
                resident = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", remote],
                                          capture_output=True, text=True)
                if resident.returncode == 0 and resident.stdout.strip() != receipt["local_id"]:
                    raise ValueError(f"Local staging tag in use by another build: {remote}")
                if resident.returncode:
                    subprocess.run(["docker", "tag", local, remote], check=True)
                try:
                    subprocess.run(["docker", "--config", tmp, "push", remote], check=True)
                finally:
                    if resident.returncode:
                        subprocess.run(["docker", "image", "rm", "--no-prune", remote], check=True)
            else:
                args = [site["skopeo"], "--policy", site["upstreamPolicy"], "copy", "--all", "--preserve-digests",
                        "--dest-authfile", str(config)]
                if urlsplit(dest.url).scheme == "http":
                    args.append("--dest-tls-verify=false")
                subprocess.run([*args, "docker://" + receipt["upstream"], "docker://" + remote], check=True)
    if dest.manifest(repo, tag)[0] != digest:
        raise ValueError("Staging changed the manifest digest")
    return cfg["pull"] + "/" + repo + "@" + digest


QUALIFICATION_PLAN = "sim-platform.io/qualification-plan-sha256"
QUALIFICATION_STAGE = "sim-platform.io/qualification-stage-sha256"


def acceptance_pods(actual, pods, namespace, name, role, ref, ids, *, plan_sha256=None, stage_sha256=None,
                    command_sha256=None):
    """Match the Job's intended test container against every successful completion."""
    meta = actual["metadata"]
    status = actual.get("status", {})
    conditions = {c["type"] for c in status.get("conditions", []) if c["status"] == "True"}
    count = status.get("succeeded")
    if (actual.get("kind") != "Job" or meta.get("name") != name or meta.get("namespace") != namespace
            or not meta.get("uid") or meta.get("deletionTimestamp")
            or meta.get("labels", {}).get("sim-platform.io/qualification-role") != role
            or "Complete" not in conditions or conditions & {"Failed", "FailureTarget"} or status.get("active")
            or type(count) is not int or count < 1):
        raise ValueError("Candidate qualification Job has not completed for this role")
    intended = meta.get("annotations", {}).get("sim-platform.io/qualification-container")
    definition = actual["spec"]["template"]
    binding = {}
    if plan_sha256 is not None:
        observed = definition.get("metadata", {}).get("annotations", {}).get(QUALIFICATION_PLAN)
        if not re.fullmatch("[0-9a-f]{64}", plan_sha256) or observed != plan_sha256:
            raise ValueError("Job template differs from the qualification plan")
        binding["qualificationPlanSha256"] = observed
    if stage_sha256 is not None:
        observed = definition.get("metadata", {}).get("annotations", {}).get(QUALIFICATION_STAGE)
        if not re.fullmatch("[0-9a-f]{64}", stage_sha256) or observed != stage_sha256:
            raise ValueError("Job template differs from the qualification staging record")
        binding["qualificationStageSha256"] = observed
    template = definition["spec"]["containers"]
    targets = [c for c in template if c["image"] == ref and (intended is None or c["name"] == intended)]
    if len(targets) != 1:
        raise ValueError("Identify a unique candidate container in the qualification Job template")
    target = targets[0]
    if command_sha256 is not None:
        observed = {"command": target.get("command"), "args": target.get("args", [])}
        if plan_image_release.fingerprint(observed) != command_sha256:
            raise ValueError("Job does not run the planned qualification command")
        binding["qualificationCommandSha256"] = command_sha256
    verified = {}
    for pod in pods:
        info = pod["metadata"]
        state = pod.get("status", {})
        if state.get("phase") != "Succeeded":
            continue
        owners = [o for o in info.get("ownerReferences", []) if o.get("controller") is True]
        uid = info.get("uid")
        if (len(owners) != 1 or owners[0].get("kind") != "Job" or owners[0].get("name") != name
                or owners[0].get("uid") != meta["uid"] or info.get("namespace") != namespace
                or not uid or uid in verified or info.get("deletionTimestamp")):
            raise ValueError("Qualification Pod identity differs from the completed Job")
        if plan_sha256 is not None and info.get("annotations", {}).get(QUALIFICATION_PLAN) != plan_sha256:
            raise ValueError("Successful Pod differs from the qualification plan")
        if stage_sha256 is not None and info.get("annotations", {}).get(QUALIFICATION_STAGE) != stage_sha256:
            raise ValueError("Successful Pod differs from the qualification staging record")
        matches = [c for c in pod["spec"]["containers"] if c["name"] == target["name"]]
        statuses = [c for c in state.get("containerStatuses", []) if c["name"] == target["name"]]
        if (len(matches) != 1 or len(statuses) != 1
                or any(matches[0].get(key) != target.get(key) for key in ("image", "command", "args"))):
            raise ValueError("Qualification Pod did not run the selected test container")
        result = statuses[0]
        exit_code = result.get("state", {}).get("terminated", {}).get("exitCode")
        if type(exit_code) is not int or exit_code != 0 or observed_digest(result) not in ids:
            raise ValueError("Qualification needs the supplied candidate digest and a successful exit")
        verified[uid] = result["imageID"]
    if len(verified) != count:
        raise ValueError("Missing successful acceptance Pods for the completed Job")
    first = min(verified)
    return {"job": name, "namespace": namespace, "jobUID": meta["uid"], "container": target["name"],
            "podUID": first, "imageID": verified[first], "podImages": verified, **binding}


def job_observations(site, job, submission=None):
    if submission is not None:
        if __package__:
            from . import site_check_jobs
        else:
            import site_check_jobs
        read = site_check_jobs.client(site)
    else:
        def read(*args):
            return command_json([*site["kubectl"], "-n", site["qualificationNamespace"], *args, "-o", "json"])

    actual = read("get", "job", job)
    meta = actual["metadata"]
    annotations = meta.get("annotations", {})
    if submission is not None:
        if (meta["uid"] != submission["jobUID"]
                or annotations.get(site_qualifications.MARKER) != submission["checks_sha256"]):
            raise ValueError("Qualification Job differs from its original submission")
    elif site_qualifications.MARKER in annotations:
        raise ValueError("Supply the original site submission receipt")
    selector = "batch.kubernetes.io/controller-uid=" + meta["uid"]
    return actual, read("get", "pods", "-l", selector)


def qualify(site, receipt, catalog, job, *, plan_sha256=None, stage_sha256=None, command_sha256=None, expected_job=None,
            submission=None):
    """Bind a completed Kubernetes acceptance Job to its actual candidate Pod images."""
    if (plan_sha256 is None) != (stage_sha256 is None):
        raise ValueError("Site qualification needs both the plan and staging record")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", job):
        raise ValueError("Expected a qualification Job name")
    role, digest, recipe = check_receipt(receipt, catalog)
    if "upstream" in catalog[role]:
        release_oci.check_site(site, receipt)
    cfg = site["candidate"]
    repo = "sim-platform-build/" + role
    ref = cfg["pull"] + "/" + repo + "@" + digest
    registry = client(cfg)
    ids = runtime_ids(registry, repo, registry.closure(repo, digest))
    namespace = site["qualificationNamespace"]
    actual, listing = job_observations(site, job, submission)
    verified = acceptance_pods(actual, listing["items"], namespace, job, role, ref, ids,
                               plan_sha256=plan_sha256, stage_sha256=stage_sha256, command_sha256=command_sha256)
    if expected_job is not None:
        if __package__:
            from . import site_check_jobs
        else:
            import site_check_jobs
        site_check_jobs.verify(expected_job, actual, listing, receipt["local_id"])
    return {"role": role, "digest": digest, "recipe": recipe, "receipt": receipt, **verified}


def _staging_digest(site, receipt, request):
    """Bind qualification to one staging period even if the same build is later staged again."""
    staged = inventory.read(_candidate_path(site, receipt))
    _require_same_build(staged["receipt"], receipt)
    if (staged.get("deliveryPlanSha256") != request.token or staged.get("retireLocal")
            or staged.get("plannedRevision") != request.plan["revision"]):
        raise ValueError("Stage the candidate for this site plan before qualification")
    return plan_image_release.fingerprint(staged)


def accepted_builds(state):
    builds = {}
    for slot in ("rollback", "current"):
        for key, row in ((state or {}).get(slot) or {}).get("images", {}).items():
            role = key.partition("/")[0]
            builds[role, split_ref(row["source"])[1]] = row
    return builds


def _existing_release_tags(formal, images):
    """A withdrawn rollout can leave its immutable tags without a pending journal."""
    present = set()
    for key, row in images.items():
        repo = "sim-platform/" + key.partition("/")[0]
        tag = row["tag"]
        found = formal.manifest(repo, tag, missing=True)
        if found is not None:
            if found[0] != split_ref(row["source"])[1]:
                raise ValueError(f"Immutable release tag conflict: {repo}:{tag}. "
                                 "Reconcile prior releases and retained references before retrying")
            present.add(key)
    return present


def proposed(state, plan, expected, catalog, evidence):
    changes = plan_image_release.verify_plan(inventory.ROOT, state, plan) if "rebuild" in plan else {}
    existing = records(state) if state else {}
    accepted = accepted_builds(state)
    images = plan["images"]
    if {k.split("/")[0] for k in existing} - {k.split("/")[0] for k in images}:
        raise ValueError("Release must cover every previously active role")
    for role in {key.split("/")[0] for key in images}:
        selected = {key: sha for key, sha in images.items() if key.split("/")[0] == role}
        if len(set(selected.values())) > 1 and any(existing.get(key) != sha for key, sha in selected.items()):
            raise ValueError(f"Consolidate the active variants before replacing the build for {role}")
    rows = {}
    for key, digest in images.items():
        role = key.partition("/")[0]
        if role not in catalog or not DIGEST.fullmatch(digest):
            raise ValueError(f"Unknown role or invalid digest for {key}")
        prior = (state or {}).get("current", {}).get("images", {}).get(key)
        if "/" in key and existing.get(key) != digest:
            raise ValueError(f"New and replaced builds need one qualified digest per role: {key}")
        if not prior or existing[key] != digest:
            prior = accepted.get((role, digest))
        if not prior or key in changes:
            proof = evidence(key, digest)
            if (proof["role"], proof["digest"]) != (key, digest) or not proof.get("podUID"):
                raise ValueError(f"Missing qualified candidate for {key}")
            if key in changes:
                if (not proof.get("jobUID") or not proof.get("container") or not proof.get("imageID")
                        or proof.get("podImages", {}).get(proof["podUID"]) != proof["imageID"]):
                    raise ValueError("Automatic release requires a verified Job and container for " + key)
                plan_image_release.verify_receipt(inventory.ROOT, plan, proof["receipt"], changes)
        if prior:
            rows[key] = {k: v for k, v in prior.items() if k != "tag"}
            continue
        rows[key] = {"source": "sim-platform-build/" + key + "@" + digest}
        if proof["recipe"]:
            rows[key]["recipe"] = proof["recipe"]
            # A release overlay only binds the Dockerfile, not the supplied layer's contents.
            receipt = proof["receipt"]
            if "source_commit" in receipt and receipt["dockerfile"] != inventory.LAYER:
                rows[key]["source_commit"] = receipt["source_commit"]
    return inventory.advance(state, {"revision": plan["revision"], "images": rows}, expected, catalog)


def proof_path(base, role, digest):
    return base / "qualified" / role / (digest[7:] + ".json")


def qualify_site_checks(args, request):
    """Use one live observation per role. A partially written group cannot qualify a release."""
    if __package__:
        from . import plan_site_checks
    else:
        import plan_site_checks
    expected, receipts, guard = plan_site_checks.assemble(request, args.role)
    plan_site_checks.evidence._same(request.checks, expected, "pinned qualification batch")
    submitted = site_qualifications.verified_submission(request, args.submission_sha256)
    proofs, paths = {}, {}
    for receipt in receipts:
        role = receipt["role"]
        row = expected["roles"][role]
        result = qualify(request.site, receipt, request.catalog, row["job"], plan_sha256=request.token,
                         stage_sha256=row["stage_sha256"], command_sha256=row["command_sha256"],
                         expected_job=expected["jobs"][role], submission=submitted.get(role))
        if submitted:
            result[site_qualifications.SUBMISSION] = args.submission_sha256
        result.update(deliveryPlanSha256=request.token, stagedRecordSha256=row["stage_sha256"])
        result[site_qualifications.JOB] = row["job_sha256"]
        result[site_qualifications.CHECKS] = request.checks_digest
        path = paths[role] = proof_path(request.ledger.parent, role, result["digest"])
        if path.exists():
            prior = inventory.read(path)
            if (site_qualifications.batched(prior) and prior["job"] == result["job"]
                    and (prior["jobUID"] != result["jobUID"] or prior["podImages"] != result["podImages"])):
                raise ValueError("A previously qualified Job or its successful Pods were replaced")
        proofs[role] = result
    token = site_qualifications.batch_id(request, proofs)
    guard()
    for role, proof in proofs.items():
        paths[role].parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        inventory.write(paths[role], {**proof, site_qualifications.GROUP: token})
    print(json.dumps(dict(qualified=True, deployed=False, plan_sha256=request.token,
                          checks_sha256=request.checks_digest, batch_sha256=token, roles=sorted(proofs))))


def _discard_evidence(site, receipt):
    """Check ownership of both records, including a restage of the same digest for a new plan."""
    path = _candidate_path(site, receipt)
    proof = proof_path(Path(site["stateDirectory"]), receipt["role"], receipt["manifest_digest"])
    staged = inventory.read(path) if path.exists() else None
    qualified = inventory.read(proof) if proof.exists() else None
    if staged is not None:
        _require_same_build(staged["receipt"], receipt)
    if qualified is not None and "receipt" in qualified:
        _require_same_build(qualified["receipt"], receipt)
    return plan_image_release.fingerprint([staged, qualified])


def legacy_bindings(site, state, values, legacy_pull):
    original = {legacy_pull + "/" + row["source"]: key for key, row in state["current"]["images"].items()}
    bindings = {}
    for k, ref in image_bindings(values).items():
        if ref in original:
            key = original[ref]
            digest = split_ref(ref.split("/", 1)[1])[1]
            bindings[k] = {"key": key, "legacy": ref, "canonical": pin(site["formal"]["pull"], key, digest)}
    check_values(site, state, values, bindings)
    return bindings


def enroll(site, directory, catalog, legacy_registry, legacy_pull):
    """Bootstrap only the release committed to main, with independent live and registry readback."""
    commit = subprocess.check_output(["git", "-C", str(inventory.ROOT), "rev-parse", "main"], text=True).strip()
    def committed(path):
        return subprocess.check_output(["git", "-C", str(inventory.ROOT), "show", commit + ":" + path])
    state = json.loads(committed("config/kubernetes/images/workstation-release.json"))
    inventory.validate(state, json.loads(committed("config/kubernetes/images/catalog.json")))
    for slot in state.values():
        for key, row in (slot or {}).get("images", {}).items():
            if "recipe" in row:
                path, _, target = row["recipe"].partition("#")
                if target and not re.search(rb"^FROM .+ AS " + re.escape(target.encode()) + rb"\s*$",
                                            committed(path), re.I | re.M):
                    raise ValueError(f"Release recipe absent from commit {commit}: {key}")
    inventory.validate(state, catalog)
    formal = client(site["formal"])
    old = Registry(legacy_registry)
    # Preflight the *whole* release, including provenance, before the first write.
    for repo, tags in inventory.desired(state).items():
        for tag, (origin, digest) in tags.items():
            if old.manifest(repo, tag)[0] != digest or old.manifest(origin, digest)[0] != digest:
                raise ValueError(f"Committed tag or source unavailable: {repo}:{tag}")
    helm = [*site["helm"], "-n", site["namespace"]]
    values = command_json([*helm, "get", "values", site["release"], "--all", "-o", "json"])
    bindings = legacy_bindings(site, state, values, legacy_pull)
    if rollback := state["rollback"]:
        saved = command_json([*helm, "get", "values", site["release"], "--revision", rollback["revision"][1:],
                              "--all", "-o", "json"])
        historical = legacy_bindings(site, {"current": rollback}, saved, legacy_pull)
        inventory.write(directory / ("bindings-" + rollback["revision"] + ".json"), historical)
    live_readback(site, state, old, bindings)
    for repo, tags in inventory.desired(state).items():
        for tag, (_, digest) in tags.items():
            formal.copy(repo, digest, repo, tag, origin=old)
    observed = live_readback(site, state, formal, bindings)
    inventory.write(directory / "legacy-bindings.json", bindings)
    inventory.write(directory / ("bindings-" + state["current"]["revision"] + ".json"), bindings)
    inventory.write(directory / ("observed-" + state["current"]["revision"] + ".json"), observed)
    inventory.write(directory / "releases.json", state)


def sweep_unregistered(registry, ledger, holds, cutoff, now):
    # An interrupted push or an out-of-band build has no receipt. Its grace period
    # starts at the first complete catalog observation, independently of tag dates.
    path = ledger / "unregistered.json"
    previous = inventory.read(path) if path.exists() else {}
    observed = {}
    for repo in sorted(registry.repositories()):
        role = repo.removeprefix("sim-platform-build/")
        expired = set()
        for tag in registry.tags(repo):
            sha = registry.manifest(repo, tag)[0]
            if repo.startswith("sim-platform-build/") and "/" not in role and (ledger / role / (sha[7:] + ".json")).exists():
                continue
            ref = repo + "@" + sha
            observed[ref] = previous.get(ref, now)
            if observed[ref] <= cutoff:
                expired.add(sha)
        if expired:
            for digest in inventory.expired(registry, repo, {}, holds, pattern=re.compile(r".+"), completed=expired):
                registry.retire(repo, digest)
                observed.pop(repo + "@" + digest, None)
    inventory.write(path, observed)


def transition(helm, release, previous, requested, deploy_auxiliaries, recover_auxiliaries, command):
    """Keep the pending journal until the primary and its consumers agree."""
    started = False
    try:
        deploy_auxiliaries()
        started = True
        subprocess.run(command, check=True)
    except BaseException:
        recover = not started
        if started:
            status = command_json([*helm, "status", release, "-o", "json"])
            revision, phase = status["version"], status["info"]["status"]
            recover = (revision == previous and phase == "deployed") or (
                "--atomic" in command and revision == requested and phase == "failed")
            if revision > requested and phase == "deployed":
                # Helm --atomic can restore the previous release under a new revision.
                values = [*helm, "get", "values", release, "--all", "-o", "json", "--revision"]
                recover = command_json([*values, str(revision)]) == command_json([*values, str(previous)])
        if recover:
            inventory.recover_each(recover_auxiliaries)
        raise


def _check_seed(site, revision, status):
    """Without an accepted slot the publisher can only upgrade an existing, deployed seed."""
    version = status.get("version") if isinstance(status, dict) else None
    if (type(version) is not int or version < 1 or not isinstance(status.get("info"), dict)
            or status["info"].get("status") != "deployed"
            or status.get("name") != site["release"] or status.get("namespace") != site["namespace"]):
        raise ValueError("Initial publication requires a deployed Helm seed at the selected site")
    target = revision_number(revision)
    if version == target:
        raise ValueError("Helm is already at the target. Review a pending deployment with confirm, "
                         "or plan the revision after the seed")
    if version + 1 != target:
        raise ValueError("Plan the next Helm revision after the deployed seed. Reconcile any pending recovery first")


class PostCommitCleanupError(RuntimeError):
    """The release is confirmed. Retrying the entire transition could switch it again."""

    def __init__(self, operation, revision):
        self.report = dict(operation=operation, revision=revision, confirmed=True,
                           cleanup="incomplete", retry="sweep")
        super().__init__(f"{operation} confirmed at {revision}. Retry only sweep.")


def _cleanup_after_commit(args, catalog, site, completed, operation, revision):
    args.command = "sweep"
    try:
        return operate(args, catalog, site, completed=completed)
    except Exception as exc:
        raise PostCommitCleanupError(operation, revision) from exc


def run(args, catalog):
    replan = getattr(args, "after_failed_cpu_pilot", None)
    if replan is not None and (
        args.command != "reserve" or args.expected != "none" or not args.cpu_review or not args.cpu_plan
        or not args.values or args.plan_sha256 is not None or len(replan) != 1
        or not all(re.fullmatch("[0-9a-f]{64}", pin) for pin in replan[0])
    ):
        raise ValueError("Replan once with the original CPU pins, --from none, --values and both reviewed SHA256s")
    if replan or args.command in {"enroll", "prepare", "promote", "confirm", "withdraw", "rollback", "sweep"}:
        chart_reader()
    reviewed = getattr(args, "reviewed_chart", None)
    if reviewed and (args.command != "promote" or getattr(args, "plan_sha256", None)
                     or getattr(args, "cpu_plan", None) or getattr(args, "accepted_values", None)):
        raise ValueError("Supply a reviewed chart only for a manual promotion")
    if getattr(args, "cpu_review", None) or getattr(args, "cpu_plan", None):
        if (not getattr(args, "cpu_review", None) or not getattr(args, "cpu_plan", None)
                or getattr(args, "plan_sha256", None) or getattr(args, "accepted_values", None)):
            raise ValueError("Supply both CPU pins, without an existing site update")
    request = site_promotion.select(args)
    if request:
        site, catalog = request.site, request.catalog
    else:
        site = inventory.read(args.site)
    directory = Path(site["stateDirectory"])
    if replan and not directory.is_dir():
        raise ValueError("Select the original CPU site journal")
    if args.command == "qualify-cpu-pilot" and args.print_jobs and not directory.is_dir():
        raise ValueError("Stage all CPU pilot receipts before printing the Jobs")
    if args.command == "resume-updates" and not directory.is_dir():
        raise ValueError("Select an existing site to resume local updates")
    with inventory.lock("publisher/" + site["formal"]["url"].rstrip("/")), site_delivery.writer(directory):
        if args.command == "resume-updates":
            epoch = site_delivery.resume(inventory.ROOT, directory, catalog, commit=args.expect_main,
                                         revision=args.expected, state_hash=args.state_sha256, paused_hash=args.paused_sha256)
            print(json.dumps({"delivery_epoch": epoch, "built": False, "deployed": False}))
            return
        completed = _completed_builds(site, getattr(args, "completed_build", ()), catalog)
        if args.command == "rollback":
            confirmed = operate(args, catalog, site)
            return _cleanup_after_commit(args, catalog, site, completed, "rollback", confirmed)
        if args.command != "promote":
            return operate(args, catalog, site, completed=completed, request=request)
        plan = request.plan if request else manual_plan(args.plan)
        rev = plan["revision"]
        selected = (request.commit, request.binding["chart_sha256"]) if request else reviewed
        if reviewed:
            if site.get("releaseHelm"):
                raise ValueError("A manual chart baseline requires a single Helm release")
            site_delivery.current_main(inventory.ROOT, reviewed[0])
            if release_chart.identity(inventory.ROOT, reviewed[0], site) != reviewed[1]:
                raise ValueError("The manual chart review does not match the committed tree")
        applied = None
        verified_seed = None
        helm = [*site["helm"], "-n", site["namespace"]]
        state_path = Path(site["stateDirectory"]) / "releases.json"
        recorded = inventory.read(state_path)["current"]["revision"] if state_path.exists() else None
        if reviewed and recorded == rev:
            accepted = site_chart.accepted(inventory.ROOT, directory, inventory.read(state_path)["current"])
            if not accepted or [accepted["source_commit"], accepted["chart_sha256"]] != list(reviewed):
                raise ValueError("Cannot assign a chart to an already accepted release")
        if request and recorded == rev:
            bindings = request.confirmed(inventory.read(state_path))
        else:
            values = request.derived() if request else inventory.read(args.values)
            bindings = bindings_digest(rev, image_overlay(values))
        if recorded != rev:
            # Prepare and deploy the same private snapshot even if the input files change.
            with tempfile.TemporaryDirectory() as tmp:
                chart = inventory.ROOT / release_chart.CHART
                application = site
                if selected:
                    chart = release_chart.snapshot(inventory.ROOT, *selected, Path(tmp).resolve() / "chart")
                    application = release_chart.consumer_site(site, chart)
                args.plan, args.values = Path(tmp) / "plan.json", Path(tmp) / "values.json"
                values["releaseImageBindings"] = image_bindings(values)
                inventory.write(args.plan, plan)
                inventory.write(args.values, values)
                args.command = "prepare"
                pilot = operate(args, catalog, site, request=request, promoting=True)
                current = command_json([*helm, "status", site["release"], "-o", "json"])
                if recorded is None:
                    # Preparation can take time. A concurrent transition is never evidence of our own upgrade.
                    _check_seed(site, rev, current)
                    if pilot:
                        verified_seed = cpu.checked_seed(site, plan, current, values)
                        if verified_seed[0] != pilot.fields[cpu.SEED]:
                            raise ValueError("The deployed CPU seed changed during preparation")
                elif current["info"]["status"] != "deployed":
                    raise ValueError("Another rollout or recovery is active")
                external = values.get("releaseWorkloadImages", {})
                before = release_workloads.previous(state_path.parent, args.expected, external)
                auxiliaries = values.get("releaseHelmValues", {})
                prior_helm = release_helm.enrolled(state_path.parent, args.expected, auxiliaries)
                if "r" + str(current["version"]) != rev:
                    if not inventory.REVISION.fullmatch(rev) or int(rev[1:]) != current["version"] + 1:
                        raise ValueError("Plan the next Helm revision from the actual deployment")
                    if request:
                        request.live(pending=True)
                    if pilot:
                        pilot.guard()
                    if reviewed:
                        site_delivery.current_main(inventory.ROOT, reviewed[0])
                    def deploy_auxiliaries():
                        release_workloads.apply(site, before, external)
                        release_helm.apply(application, prior_helm, auxiliaries, image_bindings)
                        if request:
                            request.live(pending=True)
                    recovery = [("Helm", partial(release_helm.restore, application, prior_helm, auxiliaries, image_bindings)),
                                ("workloads", partial(release_workloads.restore, site, state_path.parent, args.expected, external, before))]
                    transition(helm, site["release"], current["version"], int(rev[1:]), deploy_auxiliaries, recovery,
                               [*helm, "upgrade", site["release"], str(chart),
                                "--values", str(args.values), "--atomic", "--wait", "--timeout", site["timeout"]])
                    # An auxiliary with unchanged values may legitimately skip
                    # its upgrade. A primary transition cannot attest its chart.
                    if not site.get("releaseHelm"):
                        applied = selected
                else:
                    if selected:
                        raise ValueError("Reconcile the live revision with confirm before retrying a site update")
                    release_workloads.apply(site, before, external)
                    release_helm.apply(site, prior_helm, auxiliaries, image_bindings)
        elif records(inventory.read(state_path)) != plan["images"]:
            raise ValueError("Confirmed revision differs from the supplied plan")
        elif getattr(args, "cpu_plan", None):
            cpu.confirmed(site, args, plan, directory, values)
        args.command, args.revision = "confirm", rev
        operate(args, catalog, site, requested_bindings=bindings, request=request, applied_chart=applied,
                verified_seed=verified_seed)
        return _cleanup_after_commit(args, catalog, site, completed, "promote", rev)


def _observation(directory, revision):
    saved = directory / ("observed-" + revision + ".json")
    return inventory.read(saved) if saved.is_file() else {}


def _check_saved_confirmation(directory, current, live):
    """Preserve the observed release while rechecking stable facts after a lost response."""
    chart = site_chart.baseline(inventory.ROOT, directory, current)
    saved = _observation(directory, current["revision"])
    if not saved or (chart and "rollback_target" in chart):
        raise ValueError("Missing or conflicting saved release readback")

    def stable(row):
        # live_readback has already checked readiness and image identity. A
        # restarted Pod need not keep the old name, including in auxiliary Helm.
        result = {k: v for k, v in row.items() if k not in {"readyPods", "appliedChart"}}
        if "auxiliaryHelm" in result:
            result["auxiliaryHelm"] = {
                key: {k: v for k, v in entry.items() if k != "readyPods"}
                for key, entry in result["auxiliaryHelm"].items()
            }
        return plan_image_release.fingerprint(result)

    if stable(saved) != stable(live):
        raise ValueError("Live site differs from the saved release readback")


def _prepared_overlay(path, revision, expected):
    if not expected or not path.is_file():
        raise ValueError("Missing prepared image bindings. Repeat prepare with the same values before confirmation")
    overlay = inventory.read(path)
    if bindings_digest(revision, overlay) != expected:
        raise ValueError("The prepared image bindings have changed. Repeat prepare with the original values")
    return overlay


def _rollback_source(site, directory, revision):
    """Resolve --from even on retry, when the live release may already be the target."""
    accepted = _observation(directory, revision)
    values = command_json([*site["helm"], "-n", site["namespace"], "get", "values", site["release"],
                           "--revision", revision[1:], "--all", "-o", "json"])
    baseline = model_baseline(values, observed_settings(accepted))
    digest = accepted.get("imageBindingsDigest")
    if digest and bindings_digest(revision, image_overlay(values)) != digest:
        raise ValueError("Rollback source image bindings differ from the accepted release")
    return values, baseline


def _check_committed_rollback(site, directory, state, formal, legacy, target, target_digest, target_settings):
    """Check both revision-bound fingerprints before retiring an already committed journal."""
    revision = state["current"]["revision"]
    saved = inventory.read(directory / ("observed-" + revision + ".json"))
    bindings = inventory.read(directory / ("bindings-" + revision + ".json"))
    origin = _observation(directory, target)
    previous = origin.get("imageBindingsDigest")
    if (saved.get("revision") != revision or saved.get("legacyBindings") != legacy or bindings != legacy
            or (previous is not None and previous != target_digest)):
        raise ValueError("Rollback snapshots differ from the committed release")
    helm = [*site["helm"], "-n", site["namespace"]]
    values = command_json([*helm, "get", "values", site["release"], "--revision", revision[1:], "--all", "-o", "json"])
    overlay = image_overlay(values)
    digest = bindings_digest(revision, overlay)
    if target_digest != bindings_digest(target, overlay) or saved.get("imageBindingsDigest") != digest:
        raise ValueError("Recorded rollback bindings differ from the journal or verified observation")
    prior = observed_settings(origin)
    if prior is None and target_settings is None:
        # A pre-fingerprint journal still has a specific historical Helm target.
        old = command_json([*helm, "get", "values", site["release"], "--revision", target[1:], "--all", "-o", "json"])
        prior = settings_digest(old)
    expected = settings_digest(values, target_settings, prior, observed_settings(saved))
    _, baseline = _rollback_source(site, directory, state["rollback"]["revision"])
    observed = live_readback(site, state, formal, legacy, values_fingerprint=expected, rollback_baseline=baseline)
    if observed["imageBindingsDigest"] != digest or observed["legacyBindings"] != legacy:
        raise ValueError("The deployed rollback differs from its verified bindings")


def operate(args, catalog, site, *, requested_bindings=None, completed=None, request=None, applied_chart=None,
            promoting=False, verified_seed=None):
    if (site["formal"]["url"].rstrip("/") == site["candidate"]["url"].rstrip("/")
            or site["formal"]["pull"] == site["candidate"]["pull"]):
        raise ValueError("Candidates and formal releases require separate registries")
    if args.command == "stage":
        return stage_record(site, args, catalog, request=request)
    directory = Path(site["stateDirectory"])
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state_file, pending_file = directory / "releases.json", directory / "pending.json"
    with inventory.lock(str(directory.resolve())):
        state = inventory.read(state_file) if state_file.exists() else None
        if request:
            request.check_journal()
        pending = inventory.read(pending_file) if pending_file.exists() else None
        replan = getattr(args, "after_failed_cpu_pilot", None)
        archive = directory / cpu.ARCHIVE
        recovery = None
        recovery_files = {}
        if (replan or pending and cpu.RECOVERY in pending
                or state is None and args.command in {"reserve", "prepare", "confirm"}
                and (archive.exists() or archive.is_symlink())):
            if __package__:
                from . import seed_replan
            else:
                import seed_replan
            if not replan:
                recovery, recovery_files = seed_replan.resume(archive, pending, args.command, promoting)
        if args.command == "confirm":
            recheck = site_promotion.confirmation_guard(directory, pending, state)
        if args.command in {"enroll", "reserve", "prepare", "rollback"}:
            site_promotion.check_available(directory, pending, state)
        expected_delivery = request.expected_fields(state, pending) if request else {}
        qualifications = None
        if pending and site_qualifications.KEY in pending:
            qualifications = site_qualifications.check(pending, pending["current"])
            if qualifications["revision"] != pending["current"]["revision"]:
                raise ValueError("Prepared site qualification belongs to a different release")
            pending.pop(site_qualifications.KEY)
        pilot_fields = cpu.journal(site, pending)
        delivery_fields = site_promotion.journal(pending, getattr(args, "site", None))
        if pending and (args.command in {"reserve", "prepare"} or request) and (
                delivery_fields != expected_delivery):
            raise ValueError("Finish the original site plan before using a different plan")
        qualification_only = pending is not None and pending.pop("qualificationOnly", False)
        rollback_target = pending.pop("rollbackTarget", None) if pending else None
        prepared_digest = pending.pop("preparedBindingsDigest", None) if pending else None
        rollback_digest = pending.pop("rollbackBindingsDigest", None) if pending else None
        rollback_settings = None
        if pending and "rollbackValuesSha256" in pending:
            rollback_settings = pending.pop("rollbackValuesSha256")
            if (not rollback_target or not isinstance(rollback_settings, str)
                    or not re.fullmatch("[a-f0-9]{64}", rollback_settings)):
                raise ValueError("Invalid rollback settings fingerprint")
        prepared_path = directory / "prepared-image-values.json"
        if args.command == "enroll":
            if state or pending:
                raise ValueError("Enrollment requires a new release ledger")
            enroll(site, directory, catalog, args.legacy_registry, args.legacy_pull)
            return
        if args.command == "qualify-cpu-pilot":
            if state_file.exists() or state_file.is_symlink() or pending_file.exists() or pending_file.is_symlink():
                raise ValueError("CPU pilot qualification requires an empty site ledger")
            return cpu.qualify(site, args, catalog)
        if args.command == "qualify-site-checks":
            return qualify_site_checks(args, request)
        if args.command == "qualify":
            if site_qualifications.claimed(directory, args.job):
                raise ValueError("Recheck submitted Jobs with their original qualification batch")
            receipt = request.sealed(args.receipt) if request else inventory.read(args.receipt)
            if state is None and cpu.marked(site, receipt):
                raise ValueError("Use qualify-cpu-pilot for all three staged CPU candidates")
            staged = _staging_digest(site, receipt, request) if request else None
            result = qualify(site, receipt, catalog, args.job, plan_sha256=request.token if request else None,
                             stage_sha256=staged, command_sha256=request.commands[receipt["role"]] if request else None)
            dest = proof_path(directory, result["role"], result["digest"])
            if dest.exists():
                prior = inventory.read(dest)
                if site_qualifications.batched(prior):
                    selection = (request.token if request else
                                 inventory.read(_candidate_path(site, receipt)).get("deliveryPlanSha256"))
                    if selection == prior["deliveryPlanSha256"]:
                        raise ValueError("Use the complete qualification batch to recheck this site plan")
            if request:
                request.guard()
                if _staging_digest(site, receipt, request) != staged:
                    raise ValueError("The staging record changed during qualification")
                result.update(deliveryPlanSha256=request.token, stagedRecordSha256=staged)
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            inventory.write(dest, result)
            return
        formal = client(site["formal"])
        candidate = client(site["candidate"])
        if args.command == "compact":
            return compact(site, directory, {"candidate": candidate, "formal": formal})
        proofs = {}
        def proof(role, sha):
            result = inventory.read(proof_path(directory, role, sha))
            if site_qualifications.batched(result) and not (request and request.checks_pin):
                raise ValueError("Supply the pinned qualification batch for this site release")
            rec = result["receipt"]
            if check_receipt(rec, catalog) != (role, sha, result["recipe"]):
                raise ValueError(f"Qualified receipt does not match the planned image for {role}")
            if request and (result.get("deliveryPlanSha256") != request.token
                            or result.get("qualificationPlanSha256") != request.token
                            or result.get("qualificationCommandSha256") != request.commands[role]
                            or result.get("qualificationStageSha256") != result.get("stagedRecordSha256")
                            or result.get("stagedRecordSha256") != _staging_digest(site, rec, request)):
                raise ValueError("The qualification is not bound to this site plan and staging record")
            if "upstream" in catalog[role]:
                release_oci.check_site(site, rec)
            if "source_commit" in rec:
                subprocess.run(["git", "-C", str(inventory.ROOT), "merge-base", "--is-ancestor",
                                rec["source_commit"], "main"], check=True, env=local_git_env())
            proofs[role] = result
            return result
        legacy_path = directory / "legacy-bindings.json"
        legacy = inventory.read(legacy_path) if legacy_path.exists() else {}
        chart_pin = None
        if pending and "rollbackChartReadbackSha256" in pending:
            chart_pin = pending.pop("rollbackChartReadbackSha256")
            if (not rollback_target or not isinstance(chart_pin, str)
                    or not re.fullmatch("[a-f0-9]{64}", chart_pin)):
                raise ValueError("Invalid rollback chart readback fingerprint")
        if args.command == "rollback":
            retry_from = None
            if pending and "rollbackRetryFrom" in pending:
                retry_from = pending.pop("rollbackRetryFrom")
                if (not rollback_target or not rollback_digest or not pending.get("rollback")
                        or revision_number(retry_from) <= revision_number(pending["rollback"]["revision"])
                        or revision_number(pending["current"]["revision"]) != revision_number(retry_from) + 1):
                    raise ValueError("Invalid failed revision in the rollback journal")
            if rollback_target and pending == state:
                # The ledger was committed before the last journal unlink. Never roll back a second time.
                inventory.validate(state, catalog)
                if (qualification_only or prepared_digest or not rollback_digest or not legacy_path.is_file()
                        or not state["rollback"] or args.expected != state["rollback"]["revision"]
                        or revision_number(rollback_target) >= revision_number(args.expected)):
                    raise ValueError("The recorded rollback does not match this request")
                _check_committed_rollback(site, directory, state, formal, legacy, rollback_target, rollback_digest,
                                          rollback_settings)
                site_chart.verify_restored(inventory.ROOT, directory, state["current"], rollback_target, chart_pin)
                site_delivery.pause(directory, "rollback", args.expected)
                pending_file.unlink()
                return state["current"]["revision"]
            if not state or not state["rollback"] or state["current"]["revision"] != args.expected:
                raise ValueError("Rollback needs the current accepted revision and a complete previous release")
            inventory.validate(state, catalog)
            target = state["rollback"]
            check_control_rollback(inventory.ROOT, state["current"], target)
            helm = [*site["helm"], "-n", site["namespace"]]
            current = command_json([*helm, "status", site["release"], "-o", "json"])
            rev = (pending["current"]["revision"] if pending and rollback_target == target["revision"]
                   else "r" + str(int(args.expected[1:]) + 1))
            restored = {"current": {**target, "revision": rev}, "rollback": state["current"]}
            inventory.validate(restored, catalog)
            if pending and (qualification_only or prepared_digest or pending != restored
                            or rollback_target not in (None, target["revision"])):
                raise ValueError("Another release is pending")
            target_values = command_json([*helm, "get", "values", site["release"], "--revision", target["revision"][1:],
                                          "--all", "-o", "json"])
            allowed = inventory.read(directory / ("bindings-" + target["revision"] + ".json"))
            check_values(site_for_revision(site, target_values), restored, target_values, allowed)
            target_overlay = image_overlay(target_values)
            expected_digest = bindings_digest(target["revision"], target_overlay)
            target_chart = site_chart.rollback_target(inventory.ROOT, directory, target, chart_pin,
                                                      resuming=rollback_target is not None)
            origin = _observation(directory, target["revision"])
            previous_digest = origin.get("imageBindingsDigest")
            if any(d and d != expected_digest for d in (previous_digest, rollback_digest)):
                raise ValueError("Rollback image bindings differ from the verified target")
            target_settings = settings_digest(target_values, observed_settings(origin), rollback_settings)
            verify_models(site, target_values)
            for repo, tags in inventory.desired(restored).items():
                for tag, (_, digest) in tags.items():
                    if formal.manifest(repo, tag)[0] != digest:
                        raise ValueError("Rollback artifact differs from its verified digest")
            actual = "r" + str(current["version"])
            phase = current["info"]["status"]
            # A matching image set alone cannot distinguish a rollback from an unrelated Helm upgrade.
            if actual == rev and rollback_target != target["revision"]:
                raise ValueError("An existing Helm revision requires an explicit journaled rollback target")
            # A retry can stop after recording its next revision, before Helm creates it.
            predecessor = retry_from or args.expected
            if actual != rev and (actual != predecessor or revision_number(actual) + 1 != revision_number(rev)):
                raise ValueError("Live Helm release changed before rollback")
            if actual == retry_from and phase != "failed":
                raise ValueError("Journaled rollback predecessor is no longer failed")
            failed_retry = actual in {rev, retry_from} and phase == "failed"
            if failed_retry or (actual == rev and phase == "deployed"):
                applied = command_json([*helm, "get", "values", site["release"], "--revision", actual[1:], "--all", "-o", "json"])
                if plan_image_release.fingerprint(applied) != target_settings:
                    raise ValueError("Rollback values differ from the journaled target")
            if failed_retry:
                retry_from = actual
                rev = "r" + str(current["version"] + 1)
                restored = {"current": {**target, "revision": rev}, "rollback": state["current"]}
                inventory.validate(restored, catalog)
            elif phase != "deployed":
                raise ValueError("The primary Helm release must finish recovery before rollback can resume")
            current_values, baseline = _rollback_source(site, directory, args.expected)
            required = current_values.get("releaseWorkloadImages", {}) | target_values.get("releaseWorkloadImages", {})
            external = release_workloads.previous(directory, args.expected, required)
            desired_external = release_workloads.previous(directory, target["revision"], required)
            required_helm = current_values.get("releaseHelmValues", {}) | target_values.get("releaseHelmValues", {})
            current_helm = release_helm.enrolled(directory, args.expected, required_helm)
            previous_helm = release_helm.enrolled(directory, target["revision"], required_helm)
            desired_helm = {key: row["values"] for key, row in previous_helm.items()}
            if desired_helm:
                check_auxiliary_models(site, desired_helm)
            journal = dict(restored, rollbackTarget=target["revision"], rollbackBindingsDigest=expected_digest,
                           rollbackValuesSha256=target_settings)
            if target_chart:
                journal["rollbackChartReadbackSha256"] = target_chart["observed_sha256"]
            if retry_from or actual == rev:
                # Registry and model checks can outlast a Helm transition. Recheck before advancing the journal.
                latest = command_json([*helm, "status", site["release"], "-o", "json"])
                if latest["version"] != current["version"] or latest["info"]["status"] != phase:
                    raise ValueError("Live Helm release changed during rollback retry")
            if retry_from:
                journal["rollbackRetryFrom"] = retry_from
            site_delivery.pause(directory, "rollback", args.expected)
            inventory.write(pending_file, journal)
            if actual != rev:
                def deploy_auxiliaries():
                    release_workloads.restore(site, directory, target["revision"], external, desired_external)
                    release_helm.apply(site, current_helm, desired_helm, image_bindings, restore=previous_helm)
                recovery = [("Helm", partial(release_helm.restore, site, current_helm, desired_helm, image_bindings,
                                             attempted_records=previous_helm)),
                            ("workloads", partial(release_workloads.restore, site, directory, args.expected, desired_external, external))]
                transition(helm, site["release"], current["version"], int(rev[1:]), deploy_auxiliaries, recovery,
                           [*helm, "rollback", site["release"], target["revision"][1:], "--wait", "--timeout", site["timeout"]])
            else:
                release_workloads.restore(site, directory, target["revision"], external, desired_external)
                release_helm.apply(site, current_helm, desired_helm, image_bindings, restore=previous_helm)
            observed = live_readback(site, restored, formal, allowed, values_fingerprint=target_settings,
                                     rollback_baseline=baseline)
            if observed.get("imageBindingsDigest") != bindings_digest(rev, target_overlay):
                raise ValueError("Rollback did not restore the selected image bindings")
            site_chart.restored(inventory.ROOT, directory, restored["current"], observed, target, target_chart,
                                executed=actual != rev and not desired_helm and not site.get("releaseHelm"))
            inventory.write(directory / ("observed-" + rev + ".json"), observed)
            inventory.write(directory / ("bindings-" + rev + ".json"), observed["legacyBindings"])
            if desired_external:
                release_workloads.confirmed(site, directory, rev, desired_external)
            if desired_helm:
                release_helm.snapshot(site, directory, rev, desired_helm, desired_helm)
            inventory.write(legacy_path, observed["legacyBindings"])
            inventory.write(state_file, restored)
            pending_file.unlink()
            return restored["current"]["revision"]
        if args.command in {"reserve", "prepare"}:
            if rollback_target:
                raise ValueError("Finish or withdraw the pending rollback first")
            plan = request.plan if request else manual_plan(args.plan)
            proposed_state = proposed(state, plan, args.expected, catalog, proof)
            pilot = cpu.check_publication(site, args, catalog, state, plan, proofs)
            if not replan and pending and pending != proposed_state:
                raise ValueError("Finish or withdraw the pending release first")
            values = request.derived() if request else inventory.read(args.values)
            if replan:
                return seed_replan.reserve(pilot, plan, proposed_state, values, formal, candidate)
            if recovery:
                if not pilot:
                    raise ValueError("Supply the original CPU pilot review and plan for recovery")
                pilot.remember(args.values, values)
                pilot.remember(args.plan, plan)
            values["releaseImageBindings"] = image_bindings(values)
            check_values(site, proposed_state, values, legacy)
            if pilot:
                pilot.fields.update(cpu.settings(site, plan, values))
            external = release_workloads.selected(site, proposed_state, values)
            auxiliaries = release_helm.selected(site, values)
            overlay = image_overlay(values)
            revision = proposed_state["current"]["revision"]
            fingerprint = bindings_digest(revision, overlay)
            if state is None:
                # There is no prior enrollment to snapshot for auxiliary consumers or withdraw to on failure.
                if external or auxiliaries:
                    raise ValueError("Enroll the primary Helm release before adding auxiliary consumers")
                current = command_json([*site["helm"], "-n", site["namespace"], "status", site["release"], "-o", "json"])
                _check_seed(site, revision, current)
                if pilot:
                    pilot.fields[cpu.SEED], _ = cpu.checked_seed(site, plan, current, values)
                    if recovery:
                        pilot.fields[cpu.RECOVERY] = pilot_fields[cpu.RECOVERY]
                        pilot.files.update(recovery_files)
            if pending and (pilot.fields if pilot else {}) != pilot_fields:
                raise ValueError("The pending release belongs to another CPU qualification or settings")
            if pending and not qualification_only:
                if args.command == "reserve":
                    raise ValueError("The pending release is already prepared")
                # Older journals lack a digest. Only a matching saved overlay
                # can be sealed by a new prepare, never by confirm itself.
                if not prepared_digest:
                    if not prepared_path.is_file():
                        raise ValueError("Withdraw the pending release without a prepared overlay first")
                    prepared_digest = bindings_digest(revision, inventory.read(prepared_path))
                if fingerprint != prepared_digest:
                    raise ValueError("Different image bindings for the same pending release")
            fields = request.fields if request else {}
            journal = dict(proposed_state, **fields, **(pilot.fields if pilot else {}))
            if request:
                summary = site_qualifications.capture(request, proofs)
                if qualifications and summary != qualifications:
                    raise ValueError("Site qualification changed after reservation")
                journal[site_qualifications.KEY] = summary
                site_qualifications.check(journal, proposed_state["current"])
                if request.checks_pin:
                    for role, row in summary["roles"].items():
                        request.qualification_files[proof_path(directory, role, row["manifest"])] = row["proofSha256"]
                        request.qualification_files[_candidate_path(site, proofs[role]["receipt"])] = row["stageSha256"]
            # Check every destination before reserving a revision or changing prepared
            # bindings. Registry.copy still checks immutability at the time of writing.
            present = _existing_release_tags(formal, proposed_state["current"]["images"])
            if args.command == "prepare":
                if recovery:
                    # The prepared journal is saved before the first copy. Never finish an interrupted
                    # explicit prepare as a side effect of promoting a replanned pilot.
                    if promoting and present != plan["images"].keys():
                        raise ValueError("Finish the separate CPU prepare before promoting r4")
                    seed_replan.recheck(pilot, recovery, formal, candidate, vacant=qualification_only)
                verify_models(site, values)
                check_auxiliary_models(site, auxiliaries)
                if external or auxiliaries:
                    previous = command_json([*site["helm"], "-n", site["namespace"], "get", "values",
                                             site["release"], "--revision", args.expected[1:], "--all", "-o", "json"])
                    release_workloads.snapshot(site, directory, args.expected,
                                               previous.get("releaseWorkloadImages", {}), external)
                    release_helm.snapshot(site, directory, args.expected, previous.get("releaseHelmValues", {}), auxiliaries)
                # Freeze the same overlay before copying tags or updating any consumer.
                if request:
                    request.live(pending=pending is not None)
                if pilot:
                    pilot.guard()
                # Recovery pins the original overlay bytes. The new revision is bound only by the journal.
                if not recovery:
                    inventory.write(prepared_path, overlay)
                journal["preparedBindingsDigest"] = fingerprint
            else:
                if request:
                    request.live(pending=pending is not None)
                if pilot:
                    pilot.guard()
                journal["qualificationOnly"] = True
            if args.command == "prepare" or not pending:
                inventory.write(pending_file, journal)
            if request:
                request.remember(journal)
            if pilot:
                pilot.remember(pending_file, journal)
            accepted = accepted_builds(state)
            for key, row in proposed_state["current"]["images"].items():
                if request:
                    request.guard(pending=True)
                role = key.partition("/")[0]
                repo = "sim-platform/" + role
                source, digest = split_ref(row["source"])
                if (role, digest) in accepted or key in present:
                    formal.copy(repo, digest, repo, row["tag"])
                else:
                    if source != "sim-platform-build/" + key:
                        raise ValueError(f"Existing accepted image is missing from formal storage: {key}")
                    formal.copy(source, digest, repo, row["tag"], origin=candidate)
            if request:
                request.guard(pending=True)
            if pilot:
                pilot.guard()
            return pilot
        if args.command in {"confirm", "withdraw"}:
            if not pending or pending["current"]["revision"] != args.revision:
                if args.command == "confirm" and state and state["current"]["revision"] == args.revision:
                    accepted = _observation(directory, args.revision)
                    settings = observed_settings(accepted)
                    if request:
                        desired = request.fields["deliveryValuesSha256"]
                        if settings and settings != desired:
                            raise ValueError("Confirmed Helm settings differ from the requested site plan")
                        settings = desired
                    live = live_readback(site, state, formal, legacy, values_fingerprint=settings)
                    prior = accepted.get("imageBindingsDigest")
                    if any(d and d != live.get("imageBindingsDigest") for d in (requested_bindings, prior)):
                        raise ValueError("Confirmed release differs from the requested or previously observed bindings")
                    if not pending:
                        site_promotion.finish_journal(directory, state)
                    return
                raise ValueError("Pending release differs from the requested revision")
            if args.command == "confirm":
                if qualification_only:
                    raise ValueError("Prepare the qualified model bindings before confirming this release")
                if rollback_target:
                    raise ValueError("Resume the pending rollback to confirm its original enrollment")
                overlay = _prepared_overlay(prepared_path, args.revision, prepared_digest)
                match = {"values_fingerprint": delivery_fields["deliveryValuesSha256"]} if delivery_fields else {}
                if pilot_fields or verified_seed is not None:
                    match["cpu_settings"] = cpu.confirmation_settings(site, args.revision, pilot_fields, verified_seed)
                if pending["rollback"]:
                    revision = pending["rollback"]["revision"]
                    accepted = observed_settings(_observation(directory, revision))
                    baseline = delivery_fields.get(site_promotion.BASELINE)
                    if baseline and accepted and baseline != accepted:
                        raise ValueError("Prepared site baseline differs from the accepted release")
                    if baseline or accepted:
                        match["baseline_fingerprint"] = baseline or accepted
                observed = live_readback(site, pending, formal, legacy, require_bindings=True, **match)
                for path, checksum in recovery_files.items():
                    cpu.evidence._read(path, checksum)
                sealed = recheck is not None and recheck()
                observed.update(delivery_fields)
                if qualifications:
                    observed[site_qualifications.KEY] = qualifications
                observed.update(pilot_fields)
                if request:
                    request.check_journal()
                if (observed.get("imageBindingsDigest") != prepared_digest
                        or requested_bindings and requested_bindings != prepared_digest):
                    raise ValueError("Deployed image bindings differ from the prepared release")
                if state == pending or sealed:
                    # The readback is sealed before the ledger write. Preserve the
                    # original chart and snapshots across either interruption.
                    _check_saved_confirmation(directory, pending["current"], observed)
                    if recheck:
                        recheck()
                else:
                    external = overlay.get("releaseWorkloadImages", {})
                    if external:
                        release_workloads.confirmed(site, directory, args.revision, external)
                    auxiliaries = overlay.get("releaseHelmValues", {})
                    if auxiliaries:
                        facts = observed["auxiliaryHelm"]
                        if facts.keys() != auxiliaries.keys():
                            raise ValueError("The deployed auxiliary Helm set differs from the prepared release")
                        release_helm.snapshot(site, directory, args.revision, auxiliaries, auxiliaries)
                    if applied_chart:
                        # A standalone confirm can reconcile an interruption. Only
                        # this process's successful upgrade identifies its chart.
                        observed["appliedChart"] = site_chart.receipt(
                            inventory.ROOT, directory, pending["current"], observed, *applied_chart)
                    if recheck:
                        recheck()
                    inventory.write(directory / ("observed-" + args.revision + ".json"), observed)
                    if recheck:
                        recheck(record=observed)
                if state != pending:
                    # Only a confirmed release plan can supersede scheduled builds.
                    inventory.write(directory / "last-promoted.json", args.revision)
                    inventory.write(state_file, pending)
                inventory.write(legacy_path, observed["legacyBindings"])
                inventory.write(directory / ("bindings-" + args.revision + ".json"), observed["legacyBindings"])
            elif not state:
                raise ValueError("Cannot withdraw initial enrollment without an accepted deployment")
            else:
                # A failed Helm upgrade may have rolled back under a new revision.
                if delivery_fields and state == pending:
                    raise ValueError("Finish confirmation of the committed site plan before rollback")
                # Check actual values and Pods before unprotecting the prepared artifacts.
                previous = json.loads(json.dumps(state))
                helm = [*site["helm"], "-n", site["namespace"]]
                actual = command_json([*helm, "status", site["release"], "-o", "json"])
                if actual["info"]["status"] != "deployed":
                    raise ValueError("The primary Helm release must finish recovery before withdrawal")
                rev = "r" + str(actual["version"])
                accepted = state["current"]["revision"]
                # A withdrawal can advance the ledger before retiring the pending release.
                # Its rollback slot still names the original accepted revision.
                source = pending.get("rollback")
                committed = state != pending and (
                    revision_number(accepted) >= revision_number(args.revision)
                    or source is not None and source["revision"] != accepted)
                if committed:
                    if (not source or revision_number(source["revision"]) >= revision_number(accepted)
                            or dict(source, revision=accepted) != state["current"]):
                        raise ValueError("Withdrawal recovery differs from the original accepted images")
                    source_pin = site_chart.rollback_target(inventory.ROOT, directory, source, None)
                if rev != accepted:
                    accepted_chart = site_chart.rollback_target(inventory.ROOT, directory, state["current"], None)
                origin = _observation(directory, accepted)
                expected_settings = observed_settings(origin)
                values = [*helm, "get", "values", site["release"], "--all", "-o", "json", "--revision"]
                if rev != accepted or rollback_target or expected_settings:
                    accepted_values = command_json([*values, accepted[1:]])
                    expected_settings = settings_digest(accepted_values, expected_settings)
                    if rev != accepted and (actual["version"] <= int(accepted[1:]) or
                                            plan_image_release.fingerprint(command_json([*values, rev[1:]])) != expected_settings):
                        raise ValueError("The live release does not match the last accepted Helm values")
                if rollback_target or not qualification_only and (prepared_path.exists() or prepared_digest):
                    attempted_helm = None
                    if rollback_target:
                        if not state["rollback"] or rollback_target != state["rollback"]["revision"]:
                            raise ValueError("Rollback recovery target differs from the accepted ledger")
                        site_chart.rollback_target(inventory.ROOT, directory, state["rollback"], chart_pin, resuming=True)
                        slots = [accepted_values, command_json([*values, rollback_target[1:]])]
                        settings_digest(slots[1], observed_settings(_observation(directory, rollback_target)), rollback_settings)
                        workload_keys = slots[0].get("releaseWorkloadImages", {}) | slots[1].get("releaseWorkloadImages", {})
                        helm_keys = slots[0].get("releaseHelmValues", {}) | slots[1].get("releaseHelmValues", {})
                        external = release_workloads.previous(directory, rollback_target, workload_keys)
                        attempted_helm = release_helm.enrolled(directory, rollback_target, helm_keys)
                        auxiliaries = {key: row["values"] for key, row in attempted_helm.items()}
                    else:
                        overlay = (_prepared_overlay(prepared_path, args.revision, prepared_digest) if prepared_digest
                                   else inventory.read(prepared_path))
                        external = overlay.get("releaseWorkloadImages", {})
                        auxiliaries = overlay.get("releaseHelmValues", {})
                    before = release_workloads.previous(directory, accepted, external)
                    prior_helm = release_helm.enrolled(directory, accepted, auxiliaries)
                    inventory.recover_each([
                        ("Helm", partial(release_helm.restore, site, prior_helm, auxiliaries, image_bindings,
                                         attempted_records=attempted_helm)),
                        ("workloads", partial(release_workloads.restore, site, directory, accepted, external, before)),
                    ])
                    if rev != accepted and before:
                        release_workloads.confirmed(site, directory, rev, before)
                    if rev != accepted and prior_helm:
                        expected = {key: row["values"] for key, row in prior_helm.items()}
                        release_helm.snapshot(site, directory, rev, expected, expected)
                if rev != accepted:
                    saved = directory / ("workloads-" + accepted + ".json")
                    following = directory / ("workloads-" + rev + ".json")
                    if saved.is_file() and not following.exists():
                        inventory.write(following, inventory.read(saved))
                previous["current"]["revision"] = rev
                observed = live_readback(site, previous, formal, legacy, values_fingerprint=expected_settings)
                if rollback_target:
                    # Preserve the journal if the attempted target changed during live recovery.
                    site_chart.rollback_target(inventory.ROOT, directory, state["rollback"], chart_pin, resuming=True)
                if committed:
                    site_chart.verify_restored(inventory.ROOT, directory, state["current"], source["revision"],
                                               source_pin and source_pin["observed_sha256"], withdrawal=True)
                expected_digest = origin.get("imageBindingsDigest")
                if expected_digest and rev == accepted and observed.get("imageBindingsDigest") != expected_digest:
                    raise ValueError("Withdrawal did not restore the last confirmed image bindings")
                if rev != accepted:
                    # Identical values after an external recovery cannot identify the chart Helm applied.
                    site_chart.restored(inventory.ROOT, directory, previous["current"], observed,
                                        state["current"], accepted_chart, executed=False)
                    inventory.validate(previous, catalog)
                    inventory.write(directory / ("observed-" + rev + ".json"), observed)
                    inventory.write(directory / ("bindings-" + rev + ".json"), observed["legacyBindings"])
                    inventory.write(legacy_path, observed["legacyBindings"])
                    inventory.write(state_file, previous)
                site_delivery.pause(directory, "withdraw", args.revision)
            accepted_state = pending if args.command == "confirm" else previous
            if not delivery_fields or not site_promotion.finish_journal(directory, accepted_state, command=args.command):
                pending_file.unlink()
                prepared_path.unlink(missing_ok=True)
            return
        if args.command in {"sweep", "discard"}:
            if args.command == "sweep" and pending:
                print("Pending release", pending["current"]["revision"], "protects the current and prepared artifacts")
                return
            holds = inventory.site_holds(site, catalog, args.in_use)
            ledger = Path(site["candidateDirectory"])
            staged = [inventory.read(f) for f in ledger.glob("*/*.json")]
            receipts = list(completed) if completed is not None else _completed_builds(site, args.completed_build, catalog)
            discard = args.command == "discard"
            abandoned = {(r["role"], r["manifest_digest"]): _discard_evidence(site, r)
                         for r in receipts} if discard else {}

            def check_discard(rec):
                if discard and abandoned[rec["role"], rec["manifest_digest"]] != _discard_evidence(site, rec):
                    raise ValueError("Candidate evidence changed during discard")

            current = revision_number(state["current"]["revision"]) if state else 0
            promotion = directory / "last-promoted.json"
            promoted = min(current, revision_number(inventory.read(promotion))) if promotion.exists() else 0
            due = set()
            for record in staged:
                rec = record["receipt"]
                if args.command == "sweep" and release_oci.previous_index(rec, catalog.get(rec["role"], {})):
                    ref = ("sim-platform-build/" + rec["role"], rec["manifest_digest"])
                    holds.add(ref)
                    print("Retain candidate from previous upstream index for review:", "@".join(ref))
                    continue
                if "plannedRevision" not in record or record.get("retireLocal"):
                    continue
                build = (rec["role"], rec["manifest_digest"])
                planned = revision_number(record["plannedRevision"])
                if planned <= promoted:
                    due.add(build)
                elif planned > current and build not in abandoned:
                    holds.add(("sim-platform-build/" + rec["role"], rec["manifest_digest"]))
            if not site.get("consumers"):
                raise ValueError("Register all consumer clusters before retiring images")
            configs = [(site["candidate"], candidate)] if args.command == "discard" else [
                (site["formal"], formal), (site["candidate"], candidate)]
            for settings, registry in configs:
                authorities = [settings["pull"], urlsplit(registry.url).netloc]
                for cmd in site["consumers"]:
                    holds.update(split_ref(ref) for ref in collect(cmd, authorities, registry))
            if args.command == "sweep":
                if not state or pending:
                    raise ValueError("Cleanup requires a confirmed release and no pending publication")
                observed = live_readback(site, state, formal, legacy)
                holds.update(frozen_task_holds(site, catalog, observed))
                unknown = formal.repositories() - {"sim-platform/" + role for role in catalog}
                if unknown:
                    raise ValueError(f"Unexpected repositories in formal storage: {sorted(unknown)}")
                inventory.retire_versions(formal, state, catalog, holds, True)
            else:
                if pending:
                    for key, row in pending["current"]["images"].items():
                        holds.add(("sim-platform-build/" + key.split("/")[0], split_ref(row["source"])[1]))
                # Even after switching to formal images, a queued seed task can still need the candidate.
                # Do not require a primary API before first install or when nothing can be retired.
                if (state or pending) and any(("sim-platform-build/" + role, sha) not in holds
                                              for role, sha in abandoned):
                    holds.update(frozen_task_holds(site, catalog, None, legacy))
            if args.command == "sweep":
                ledger.mkdir(mode=0o700, parents=True, exist_ok=True)
                keep_days = site["candidateRetentionDays"]
                if keep_days <= 0:
                    raise ValueError("Candidate retention must be positive")
                now = time.time()
                sweep_unregistered(candidate, ledger, holds, now - keep_days * 86400, now)
                accepted = {(k.split("/")[0], split_ref(r["source"])[1])
                            for slot in state.values() if slot for k, r in slot["images"].items()}
                for record in staged:
                    rec = record["receipt"]
                    build = (rec["role"], rec["manifest_digest"])
                    if ("sim-platform-build/" + rec["role"], rec["manifest_digest"]) in holds:
                        continue
                    if (record.get("retireLocal") or build in accepted or build in due
                            or now - record["staged"] >= keep_days * 86400):
                        receipts.append(rec)
            finished = []
            for rec in receipts:
                role, sha, recipe = check_receipt(rec, catalog, retiring=True)
                repo = "sim-platform-build/" + role
                if (repo, sha) in holds:
                    continue
                tag = candidate_tag(rec)
                pattern = (inventory.CANDIDATE_TAG if not discard and "local_tag" in rec
                           else re.compile(re.escape(tag) + r"\Z"))
                old = candidate.manifest(repo, tag, missing=True)
                if old and old[0] != sha:
                    raise ValueError(f"Candidate tag differs from its build receipt: {tag}")
                retiring = inventory.expired(candidate, repo, {}, holds, pattern=pattern, completed={sha})
                # Distribution deletes by digest, including every alias. Recheck ownership after walking the index.
                if discard and retiring and (not old or retiring != inventory.expired(
                        candidate, repo, {}, holds, pattern=pattern, completed={sha})):
                    raise ValueError("Candidate tags changed during discard")
                check_discard(rec)
                for d in retiring:
                    candidate.retire(repo, d)
                if candidate.manifest(repo, sha, missing=True) is None:
                    if discard and candidate.manifest(repo, tag, missing=True):
                        raise ValueError("Candidate tag changed during discard")
                    check_discard(rec)
                    finished.append(rec)
            local = [r for r in finished if "local_tag" in r]
            deferred = set()
            if local or (state and not discard):
                deferred = sync_host(state or {"current": {"images": {}}, "rollback": None},
                                     site["formal"].get("dockerPull", site["formal"]["pull"]) if state else urlsplit(candidate.url).netloc,
                                     local, {d for _, d in holds}, True, catalog, inventory.RELEASE_TAG, formal,
                                     candidate_holds={d for repo, d in holds if repo.startswith("sim-platform-build/")},
                                     candidate_authorities=(site["candidate"]["pull"], urlsplit(candidate.url).netloc),
                                     previous_authority=site.get("previousDockerAuthority") if state else None,
                                     candidate_only=discard)
            for rec in finished:
                check_discard(rec)
                path = ledger / rec["role"] / (rec["manifest_digest"][7:] + ".json")
                if rec.get("local_tag") in deferred:
                    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    record = inventory.read(path) if path.exists() else {"receipt": rec, "staged": time.time()}
                    record.pop("plannedRevision", None)
                    inventory.write(path, {**record, "retireLocal": True})
                    continue
                path.unlink(missing_ok=True)
                proof_path(directory, rec["role"], rec["manifest_digest"]).unlink(missing_ok=True)
            return


def configure(commands):
    if __package__:
        from . import plan_site_checks
    else:
        import plan_site_checks
    checks = commands.add_parser("qualify-site-checks", allow_abbrev=False,
                                 help="Verify every live Job and successful Pod against one reviewed site batch")
    plan_site_checks.arguments(checks)
    checks.add_argument("--checks", nargs=2, required=True, metavar=("FILE", "SHA256"))
    checks.add_argument("--submission-sha256", help="Required receipt digest for Jobs created by submit_site_checks")
    pilot = commands.add_parser("qualify-cpu-pilot", help="Check all three live initial CPU Jobs at an empty site")
    pilot.add_argument("--site", type=Path, required=True)
    pilot.add_argument("--print-jobs", action="store_true",
                       help="Print the three staged Job templates without contacting the registry or cluster")
    for key in ("review", "plan"):
        pilot.add_argument("--" + key, dest="cpu_" + key, required=True, nargs=2, metavar=("FILE", "SHA256"))
    resume = commands.add_parser("resume-updates", help="Re-enable main events for the reviewed site, without publishing")
    resume.add_argument("--site", type=Path, required=True)
    resume.add_argument("--from", dest="expected", required=True, help="Current confirmed Helm revision")
    resume.add_argument("--expect-main", required=True)
    resume.add_argument("--state-sha256", required=True)
    resume.add_argument("--paused-sha256", required=True)
    for name in ("stage", "qualify", "reserve", "prepare", "promote", "confirm", "withdraw", "sweep", "discard", "enroll", "rollback", "compact"):
        parser = commands.add_parser(name, allow_abbrev=name != "reserve")
        parser.add_argument("--site", type=Path, required=True)
        if name == "stage":
            parser.add_argument("--qualification-inputs", action="store_true",
                                help="Print JSON with the site role, image and Job template annotations")
            source = parser.add_mutually_exclusive_group()
            source.add_argument("--archive-registry", help="Loopback Distribution restored from the registered OCI archive")
            source.add_argument("--oci-archive", type=Path, help="Verified upstream OCI tar for one platform")
            source.add_argument("--oci-store", type=Path, help="Verified local OCI store for a project build")
        if name in {"stage", "qualify", "reserve", "prepare", "promote"}:
            parser.add_argument("--plan-sha256", help="Required byte digest of a local main event release plan")
        if name in {"stage", "qualify"}:
            parser.add_argument("--for-plan", type=Path, help="Planned build. Qualification requires --plan-sha256")
            parser.add_argument("receipt", type=Path)
        if name == "rollback":
            parser.add_argument("--from", dest="expected", required=True)
        if name == "reserve":
            parser.add_argument("--after-failed-cpu-pilot", nargs=2, action="append",
                                metavar=("PENDING_SHA256", "OVERLAY_SHA256"),
                                help="Archive a failed r2 after restoration to r3 and reserve only the same pilot at r4. "
                                     "Requires a separate prepare before promotion. Does not copy tags.")
        if name == "promote":
            parser.add_argument("--reviewed-chart", nargs=2, metavar=("MAIN_COMMIT", "CHART_SHA256"),
                                help="Use this independently reviewed main chart for a manual promotion")
        if name == "qualify":
            parser.add_argument("--job", required=True)
        if name == "enroll":
            parser.add_argument("--legacy-registry", required=True)
            parser.add_argument("--legacy-pull", required=True)
        if name in {"reserve", "prepare", "promote"}:
            parser.add_argument("plan", type=Path)
            parser.add_argument("--checks", nargs=2, metavar=("FILE", "SHA256"),
                                help="Original Job draft and digest for a batch-qualified site plan")
            parser.add_argument("--from", dest="expected", required=True)
            for key in ("review", "plan"):
                parser.add_argument("--cpu-" + key, nargs=2, metavar=("FILE", "SHA256"),
                                    help="Independent pilot input pins for a three-role initial CPU publication")
            values = parser.add_mutually_exclusive_group(required=True)
            values.add_argument("--values", type=Path, help="Next values for a manual plan")
            values.add_argument("--accepted-values", type=Path, help="Full previous values for a pinned local main event")
        if name in {"prepare", "promote"}:
            parser.add_argument("--model-receipts", nargs=2, metavar=("FILE", "SHA256"),
                                help="Pinned model qualification receipts after reserving the same site plan")
        if name in {"confirm", "withdraw"}:
            parser.add_argument("revision")
        if name in {"promote", "sweep", "discard", "rollback"}:
            parser.add_argument("--in-use", type=Path, help="Additional references for this cleanup only")
            parser.add_argument("--completed-build", action="append", type=Path, default=[], required=name == "discard")
