"""Offline CPU seed diagnosis from synthetic Helm output. No site data or release operations."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import patch

import pytest

from scripts.dev import cpu_pilot_qualification as cpu, release_inventory as ledger, release_site, seed_recovery as recovery
from scripts.dev.plan_image_release import fingerprint


def _render(values):
    config = values["clusterConfigMap"]
    docs = [dict(kind="ConfigMap", metadata=dict(name=config),
                 data={"cluster.json": json.dumps(values["clusterConfiguration"])}),
            dict(kind="ConfigMap", metadata=dict(name="station-web-proxy"), data={"api.location": "proxy"})]
    for name in ("api", "orchestrator", "web"):
        web = name == "web"
        volume, source = ("proxy", "station-web-proxy") if web else ("config", config)
        directory = "/etc/sim-platform/web" if web else "/etc/sim-platform"
        container = dict(name=name, image=values["images"]["web" if web else "control"],
                         volumeMounts=[dict(name=volume, mountPath=directory, readOnly=True)])
        if not web:
            container["env"] = [dict(name="SIM_PLATFORM_CLUSTER_CONFIG", value=directory + "/cluster.json")]
        pod = dict(containers=[container], volumes=[dict(name=volume, configMap=dict(name=source))])
        if name == "orchestrator" and values.get("controllerDataClaim"):
            pod["volumes"].append(dict(name="controller-data", persistentVolumeClaim=dict(
                claimName=values["controllerDataClaim"])))
            container["volumeMounts"].append(dict(name="controller-data", mountPath="/var/lib/sim-platform",
                                                  subPath="platform"))
            container["env"].append(dict(name="SIM_PLATFORM_DATA", value="/var/lib/sim-platform"))
        key = "checksum/web-config" if web else "checksum/cluster-config"
        template = dict(metadata=dict(annotations={key: "a" * 64}), spec=pod)
        spec = dict(template=template, replicas=values["replicas"][name])
        docs.append(dict(kind="Deployment", metadata=dict(name="station-" + name), spec=spec))
    return "\n---\n".join(json.dumps(doc) for doc in docs).encode() + b"\n"


def _snapshot(images, *, candidate):
    authority = "stage.invalid/sim-platform-build" if candidate else "formal.invalid/sim-platform"
    refs = {name: f"{authority}/{name}@{digest}" for name, digest in images.items()}
    values = ledger.read(ledger.ROOT / "config/kubernetes/workstation-cpu.example.json")
    values["clusterConfiguration"]["profiles"][0]["image"] = refs.pop("worker-data")
    values["images"] = refs
    values["releaseImageBindings"] = release_site.image_bindings(values)
    effective = dict(deepcopy(values), clusterConfigMap="cpu-config", defaultedByChart=True)
    return values, effective, _render(effective)


def _inputs(target=2):
    site = dict(release="station", namespace="test-system", qualificationNamespace="check-cpu",
                candidate=dict(url="https://stage.invalid", pull="stage.invalid"),
                formal=dict(url="https://formal.invalid", pull="formal.invalid", credentials="private-setting"))
    catalog = ledger.read(ledger.CATALOG)
    images = {role: "sha256:" + fingerprint(role) for role in recovery.checks.pilot.ROLES}
    before, attempt = _snapshot(images, candidate=True), _snapshot(images, candidate=False)
    seed, revision, restored = (f"r{r}" for r in (target - 1, target, target + 1))
    plan = dict(images=images, revision=revision)
    rows = {}
    for role, digest in images.items():
        spec = catalog[role]
        recipe = spec["dockerfile"] + ("#" + spec["target"] if "target" in spec else "")
        rows[role] = dict(source=f"sim-platform-build/{role}@{digest}", recipe=recipe, source_commit="d" * 40)
    pending = ledger.advance(None, dict(revision=revision, images=rows), "none", catalog)
    prepared = release_site.image_overlay(attempt[0])
    pending["preparedBindingsDigest"] = release_site.bindings_digest(revision, prepared)
    pending.update({cpu.GROUP: "a" * 64, cpu.SITE: fingerprint(site), cpu.INPUTS: "b" * 64},
                   **cpu.settings(site, plan, attempt[0]))
    original = dict(name=site["release"], namespace=site["namespace"], info=dict(status="deployed"), version=target - 1)
    pending[recovery.KEY] = recovery.seed_fingerprint(site, plan, original, *before)
    history = [dict(revision=r, status=s, description="private-setting")
               for r, s in enumerate(("superseded", "failed", "deployed"), target - 1)]
    return dict(site=site, pending=pending, prepared=prepared, history=history, status=dict(original, version=target + 1),
                snapshots={seed: before, revision: attempt, restored: deepcopy(before)})


def _files(base, inputs):
    def save(name, data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        path = base / name
        path.write_bytes(raw)
        return [str(path), sha256(raw).hexdigest()]

    argv = []
    for field, data in inputs.items():
        if field != "snapshots":
            argv.extend(["--" + field, *save(field, data)])
    for rev, row in inputs["snapshots"].items():
        argv.extend(["--snapshot", rev])
        for key, data in zip(("values", "all", "manifest"), row, strict=True):
            argv.extend(save(rev + "-" + key, data))
    return argv


@pytest.mark.parametrize("pinned", [False, True])
def test_offline_diagnosis_never_grants_authority_or_writes(tmp_path, monkeypatch, capsys, pinned):
    def forbidden(*args, **kwargs):
        pytest.fail("No live checks, subprocesses, ledger operations or locks")

    inputs = _inputs()
    if not pinned:
        del inputs["pending"][recovery.KEY]
    argv = _files(tmp_path, inputs)
    originals = {p: p.read_bytes() for p in tmp_path.iterdir()}
    for module, name in ((ledger, "write"), (ledger, "lock"), (recovery.flow, "command_json"),
                         (recovery.flow, "client"), (subprocess, "Popen")):
        monkeypatch.setattr(module, name, forbidden)
    assert recovery.main(argv) == 0
    output = capsys.readouterr()
    assert not output.err and "private-setting" not in output.out and "invalid" not in output.out
    report = json.loads(output.out)
    assert report["status"] == ("review-required" if pinned else "missing-seed-pin")
    assert report["seed_pin_verified"] is pinned
    assert [report[k + "_revision"] for k in ("seed", "failed", "restored")] == ["r1", "r2", "r3"]
    for field in ("site_verified", "deployed", "approved", "can_replan", "can_migrate", "can_delete"):
        assert report[field] is False
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == originals


@pytest.mark.parametrize("claim", [None, "", "other-data", "pilot-data"])
def test_offline_recovery_compares_seed_and_formal_controller_claims(claim):
    data = _inputs()
    before, attempt, after = data["snapshots"].values()
    for seed in (before, after):
        seed[1]["controllerDataClaim"] = "pilot-data"
    if claim is not None:
        for settings in attempt[:2]:
            settings["controllerDataClaim"] = claim
    for revision, (supplied, effective, _) in data["snapshots"].items():
        data["snapshots"][revision] = supplied, effective, _render(effective)
    data["pending"][cpu.SEED] = recovery._seed_digest(data["site"], 1, *data["snapshots"]["r1"])
    data["pending"][cpu.VALUES] = fingerprint(attempt[0])
    if claim == "pilot-data":
        assert recovery.diagnose(**data)["seed_pin_verified"]
    else:
        with pytest.raises(recovery.SnapshotError, match="failed revision"):
            recovery.diagnose(**data)


def test_standalone_confirm_reopens_the_persistent_seed_before_comparing_the_live_claim(tmp_path):
    data = _inputs()
    site, pending = data["site"], data["pending"]
    # Run the documented script outside the checkout, with only synthetic Helm replies.
    helm = ("import json, sys; from pathlib import Path; "
            "sys.stdout.write(json.loads(Path('helm.json').read_bytes())[' '.join(sys.argv[3:])])")
    site["formal"].pop("credentials")
    site.update(stateDirectory=str(tmp_path), helm=[sys.executable, "-B", "-c", helm], kubectl=[])
    supplied, effective, _ = data["snapshots"]["r1"]
    effective["controllerDataClaim"] = "pilot-data"
    manifest = _render(effective).decode()
    pending[cpu.SITE] = fingerprint(site)
    pending[cpu.SEED] = recovery._seed_digest(site, 1, supplied, effective, manifest)
    # The r1 manifest is valid. The drift belongs to r2, which lost that PVC.
    attempted, live, _ = data["snapshots"]["r2"]
    ledger.write(tmp_path / "helm.json", {
        "get values station --revision 1 -o json": json.dumps(supplied),
        "get values station --revision 1 --all -o json": json.dumps(effective),
        "get manifest station --revision 1": manifest,
        "status station -o json": json.dumps(dict(version=2, info=dict(status="deployed"))),
        "get values station --all -o json": json.dumps(live),
        "get values station --revision 2 -o json": json.dumps(attempted),
    })
    ledger.write(tmp_path / "site.json", site)
    ledger.write(tmp_path / "pending.json", pending)
    ledger.write(tmp_path / "prepared-image-values.json", data["prepared"])
    result = subprocess.run(
        [sys.executable, "-B", "-s", ledger.ROOT / "scripts/dev/manage_release_images.py",
         "confirm", "--site", "site.json", "r2"],
        cwd=tmp_path, env={"XDG_RUNTIME_DIR": str(tmp_path)}, capture_output=True, text=True,
    )
    assert result.returncode and "must retain the CPU seed's controller PVC" in result.stderr, result.stderr
    assert ledger.read(tmp_path / "pending.json") == pending and not (tmp_path / "releases.json").exists()


def _chart_snapshots(tmp_path):
    import shutil
    import yaml

    if not shutil.which("helm"):
        pytest.skip("Rendering both first-site revisions requires Helm")
    data = _inputs()
    site = data["site"]
    chart = ledger.ROOT / "config/kubernetes/chart"
    defaults = yaml.safe_load((chart / "values.yaml").read_bytes())

    def render(phase):
        draft = data["snapshots"][phase][0]
        worker = recovery.checks.pilot_worker(draft["clusterConfiguration"])
        refs = {**draft["images"], "worker-data": worker.image}
        jobs = {role: {"spec": {"template": {"spec": {"containers": [{"image": image}]}}}}
                for role, image in refs.items()}
        result = recovery.checks._workstation(jobs, [("192.0.2.17", "6443")], "check-cpu", "pilot-data")
        site.update(release=result["release"], namespace=result["namespace"])
        values = result["values"]
        path = tmp_path / phase
        path.write_text(json.dumps(values))
        manifest = subprocess.check_output(["helm", "template", site["release"], str(chart),
                                            "-n", site["namespace"], "-f", path])
        return values, {**defaults, **values}, manifest

    return data, render("r1"), render("r2")


def test_seed_recovery_compares_real_candidate_and_formal_chart_templates(tmp_path):
    data, r1, r2 = _chart_snapshots(tmp_path)
    site, pending = data["site"], data["pending"]
    images = release_site.records(pending)
    data["snapshots"] = {"r1": r1, "r2": r2, "r3": deepcopy(r1)}
    data["status"].update(name=site["release"], namespace=site["namespace"])
    plan = dict(revision="r2", images=images)
    pending.update(cpu.settings(site, plan, r2[0]))
    pending[cpu.SITE] = fingerprint(site)
    pending[recovery.KEY] = recovery.seed_fingerprint(site, plan, dict(data["status"], version=1), *r1)
    assert recovery.diagnose(**data)["seed_pin_verified"]
    data["snapshots"]["r2"] = (*r2[:2], r1[2])
    with pytest.raises(recovery.SnapshotError, match="failed revision"):
        recovery.diagnose(**data)


def test_later_helm_seed_with_truncated_older_history_is_read_only():
    inputs = _inputs(10)
    inputs["history"].insert(0, dict(revision=8, status="failed"))
    saved = deepcopy(inputs)
    assert recovery.diagnose(**inputs)["restored_revision"] == "r11"
    assert inputs == saved


def test_script_accepts_status_with_release_payload_and_get_manifest_newline(tmp_path, capsys, monkeypatch):
    data = _inputs()
    user, _, manifest = data["snapshots"]["r3"]
    data["status"].update(config=user, manifest=manifest[:-1].decode())
    script = Path(recovery.__file__)
    monkeypatch.syspath_prepend(str(script.parent))
    monkeypatch.setattr(sys, "argv", [str(script), *_files(tmp_path, data)])
    # Script mode imports the sibling modules by their short names. Keep the suite's import state intact.
    with patch.dict(sys.modules), pytest.raises(SystemExit) as result:
        runpy.run_path(str(script), run_name="__main__")
    assert result.value.code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "review-required"


def test_before_upgrade_seed_requires_deployed_site_and_exact_candidate_roles():
    data = _inputs()
    site = data["site"]
    plan = dict(images=release_site.records(data["pending"]), revision="r2")
    original = dict(data["status"], version=1)
    supplied, effective, manifest = data["snapshots"]["r1"]
    pin = recovery.seed_fingerprint(site, plan, original, supplied, effective, manifest.decode())
    assert pin == data["pending"][recovery.KEY] and len(pin) == 64
    assert recovery.seed_fingerprint(site, plan, original, supplied, effective, manifest + b"\n") != pin
    assert recovery.seed_fingerprint(site, plan, original, supplied, dict(effective, extra=True), manifest) != pin
    for wrong in (dict(original, name="other"), dict(original, version=True), dict(original, version=3),
                  dict(original, config={"private-setting": 1}), dict(original, manifest="private-setting"),
                  dict(original, namespace="other"), dict(original, info={"status": "failed"})):
        with pytest.raises(recovery.SnapshotError):
            recovery.seed_fingerprint(site, plan, wrong, supplied, effective, manifest)
    for fault in ("role", "worker", "missing-route", "bindings", "formal", "empty-manifest"):
        user, live, raw = deepcopy(data["snapshots"]["r2" if fault == "formal" else "r1"])
        for values in (user, live):
            profile = values["clusterConfiguration"]["profiles"][0]
            if fault == "role":
                values["images"]["web"] = values["images"]["control"]
            if fault == "worker":
                profile["image"] = values["images"]["control"]
            if fault == "missing-route":
                profile["handlers"].remove("dataset.preview")
            values["releaseImageBindings"] = {} if fault == "bindings" else release_site.image_bindings(values)
        with pytest.raises(recovery.SnapshotError):
            recovery.seed_fingerprint(site, plan, original, user, live, b" " if fault == "empty-manifest" else raw)


@pytest.mark.parametrize("change", [
    lambda d: d["site"].update(namespace="other"),
    lambda d: d["status"].update(name="other"),
    lambda d: d["status"].update(version=3.0),
    lambda d: d["status"].update(config=d["snapshots"]["r2"][0]),
    lambda d: d["status"].update(manifest=d["snapshots"]["r2"][2].decode()),
    lambda d: d["status"]["info"].update(status="failed"),
    lambda d: d["history"][0].update(revision=True),
    lambda d: d["history"][1].update(status="superseded"),
    lambda d: d["history"].append(dict(revision=4, status="deployed")),
    lambda d: d["history"].insert(0, dict(revision=1, status="failed")),
    lambda d: d["pending"].update(qualificationOnly=True),
    lambda d: d["pending"].update(rollback=d["pending"]["current"]),
    lambda d: d["pending"].pop(cpu.GROUP),
    lambda d: d["pending"].pop(cpu.CONFIG),
    lambda d: d["pending"].update({recovery.KEY: "e" * 64}),
    lambda d: d["pending"]["current"]["images"]["web"].update(tag="r1"),
    lambda d: d["pending"]["current"]["images"].pop("worker-data"),
    lambda d: d["prepared"]["releaseImageBindings"].clear(),
    lambda d: d["snapshots"].pop("r2"),
    lambda d: d["snapshots"]["r3"][1].update(defaultedByChart=False),
    lambda d: d["snapshots"]["r3"][0].update(defaultedByChart=True),
    lambda d: d["snapshots"]["r2"][0].update(defaultedByChart=True),
    lambda d: d["snapshots"]["r2"][1]["clusterConfiguration"].update(dispatch_workers=2),
    lambda d: d["snapshots"].update(r2=(*d["snapshots"]["r2"][:2], d["snapshots"]["r1"][2])),
    lambda d: d["snapshots"].update(r2=(*d["snapshots"]["r2"][:2],
                                        d["snapshots"]["r2"][2].replace(b'"replicas": 1', b'"replicas": 2'))),
    lambda d: d["snapshots"].update(r3=(*d["snapshots"]["r3"][:2], d["snapshots"]["r3"][2] + b"\n")),
])
def test_inconsistent_evidence_is_rejected(change):
    inputs = _inputs()
    change(inputs)
    with pytest.raises(recovery.SnapshotError):
        recovery.diagnose(**inputs)


def test_matching_but_replaced_seed_and_rollback_do_not_satisfy_the_original_pin():
    inputs = _inputs()
    for rev in ("r1", "r3"):
        inputs["snapshots"][rev][1].update(newDefault=2)
    with pytest.raises(recovery.SnapshotError, match="original and restored"):
        recovery.diagnose(**inputs)


def test_cli_rejects_unpinned_duplicate_symlink_and_sensitive_input(tmp_path, capsys):
    inputs = _inputs()
    args = _files(tmp_path, inputs)
    linked = tmp_path / "private-setting"
    linked.symlink_to(tmp_path / "status")
    for bad in (args + ["--private-setting"], args + args[:3], args + args[-8:],
                [str(linked) if a == str(tmp_path / "status") else a for a in args],
                [*args[:-1], "a" * 64]):
        with pytest.raises(SystemExit) as exc:
            recovery.main(bad)
        out = capsys.readouterr()
        assert exc.value.code == 2 and not out.out and "private-setting" not in out.err
    for name, raw in (("pending", b'{"key":2,"key":"private-setting"}'), ("r2-manifest", b"private-setting: [")):
        args = _files(tmp_path, inputs)
        index = args.index(str(tmp_path / name))
        Path(args[index]).write_bytes(raw)
        args[index + 1] = sha256(raw).hexdigest()
        with pytest.raises(SystemExit) as exc:
            recovery.main(args)
        out = capsys.readouterr()
        assert exc.value.code == 2 and not out.out and "private-setting" not in out.err
