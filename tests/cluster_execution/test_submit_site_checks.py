"""Create pinned site checks on a fake API and carry their first UIDs through qualification."""

from copy import deepcopy
import json
import subprocess

import pytest

from scripts.dev import manage_release_images, site_delivery, site_qualifications as proofs, submit_site_checks as submit
from . import test_site_checks as checks

batch, stage, site, base_station = checks.batch, checks.stage, checks.site, checks.station
trial, before, reviewed = checks.trial, checks.before, checks.reviewed
CLIENT = ["kubectl", "--kubeconfig", "/private/fixture", "--context", "local-qualification"]


@pytest.fixture
def station(base_station):
    settings = checks.chain.ledger.read(base_station.settings)
    checks.chain.write(base_station.settings, dict(settings, kubectl=CLIENT))
    return base_station


@pytest.fixture
def pending(reviewed, monkeypatch):
    case = reviewed
    case.submit = case.argv[2:]
    originals = checks.chain.ledger.read(case.output)["jobs"]
    names = {job["metadata"]["name"]: role for role, job in originals.items()}
    case.records = {role: proofs.submission_path(case.base, name) for name, role in names.items()}
    case.sent, case.calls = set(), []
    case.respond = lambda op, role, value: json.dumps(value).encode() if value else b""
    previous = subprocess.run

    def fake(cmd, **kwargs):
        if cmd[0] != "kubectl":
            return previous(cmd, **kwargs)
        prefix = [*CLIENT, "-n", "test-jobs", "--request-timeout=20s"]
        assert cmd[:len(prefix)] == prefix and cmd[-2:] == ["-o", "json"]
        data = kwargs.pop("input")
        assert kwargs == dict(capture_output=True, check=True, timeout=30)
        args = cmd[len(prefix):-2]
        if args == ["create", "-f", "-"]:
            op = "create"
            job = json.loads(data)
            role = names[job["metadata"]["name"]]
            assert role not in case.sent and case.records[role].parent.is_dir()
            assert job["metadata"]["annotations"].pop(proofs.MARKER) == case.checks[2]
            assert job == originals[role]
            case.sent.add(role)
            case.live[role][0]["metadata"]["annotations"][proofs.MARKER] = case.checks[2]
            value = deepcopy(case.live[role][0])
            del value["status"]
        elif args[:2] == ["get", "job"]:
            assert not data and args[3:] in ([], ["--ignore-not-found"])
            op = "preflight" if args[3:] else "read"
            role = names[args[2]]
            assert op == "preflight" or role in case.sent
            value = deepcopy(case.live[role][0]) if role in case.sent else None
        else:
            op = "pods"
            assert not data and args[:3] == ["get", "pods", "-l"]
            role, = [r for r, (job, _) in case.live.items()
                     if args[3] == "batch.kubernetes.io/controller-uid=" + job["metadata"]["uid"]]
            value = deepcopy(case.live[role][1])
        case.calls.append((op, role))
        return subprocess.CompletedProcess(cmd, 0, case.respond(op, role, value), checks.EXAMPLE.encode())

    monkeypatch.setattr(subprocess, "run", fake)
    return case


def execute(case, capsys):
    submit.main([*case.submit, "--execute"])
    out, err = capsys.readouterr()
    assert not err and all(value not in out for value in (checks.EXAMPLE, "/private", "/app/check", "job-worker"))
    result = json.loads(out)
    assert result["submitted"] and not result["qualified"] and not result["deployed"]
    return result["submission_sha256"]


def blocked(case, capsys):
    with pytest.raises(SystemExit, match="2"):
        submit.main([*case.submit, "--execute"])
    out, err = capsys.readouterr()
    assert not out and checks.EXAMPLE not in err and "/private/" not in err
    assert not any(p.exists() for p in case.paths.values()) and not case.pending.exists() and not case.formal.copies


def test_only_explicit_execute_submits_once_and_qualified_receipts_reach_reservation(pending, capsys, monkeypatch):
    case = pending
    submit.main(case.submit)
    assert not json.loads(capsys.readouterr().out)["submitted"]
    with site_delivery.writer(case.base):
        blocked(case, capsys)
    assert not case.calls and not any(p.parent.exists() for p in case.records.values())
    pin = execute(case, capsys)
    originals = {role: path.stat().st_ino for role, path in case.records.items()}
    assert execute(case, capsys) == pin and case.sent == case.receipts.keys()
    for role, path in case.records.items():
        assert path.stat().st_ino == originals[role] and not path.stat().st_mode & 0o077
        assert not path.parent.stat().st_mode & 0o077 and checks.EXAMPLE not in path.read_text()
        assert checks.chain.ledger.read(path)["jobUID"] == "job-" + role
    with pytest.raises(ValueError, match="submission"):
        manage_release_images.main()
    case.argv += ["--submission-sha256", pin]
    manage_release_images.main()
    assert json.loads(capsys.readouterr().out)["qualified"]
    for role, path in case.paths.items():
        proof = checks.chain.ledger.read(path)
        assert proof[proofs.SUBMISSION] == pin and proof["jobUID"] == "job-" + role
    read = checks.chain.release_site.command_json

    def configmap(cmd):
        assert cmd[:len(CLIENT)] == CLIENT
        return read(["kubectl", *cmd[len(CLIENT):]])

    monkeypatch.setattr(checks.chain.release_site, "command_json", configmap)
    case.call("reserve", extra=case.checks)
    assert checks.chain.ledger.read(case.pending)[proofs.KEY]["checksSha256"] == case.checks[2]


@pytest.mark.parametrize("flags", [[], ["--context", "a", "--context", "b"], ["--context", "a", "-n", "workspace"],
                                   ["--context", "a", "--kubeconfig", "relative"], ["--context", "--help"],
                                   ["--context", "a", "delete", "jobs"]])
def test_client_does_not_use_ambient_context_or_allow_extra_commands(flags):
    with pytest.raises(ValueError):
        submit.site_check_jobs.client(dict(kubectl=["kubectl", *flags], qualificationNamespace="test-jobs"))


@pytest.mark.parametrize("fault", ["marker", "suspended"])
def test_draft_cannot_pretend_it_was_submitted_or_request_an_unschedulable_job(fault):
    job = checks.template()
    if fault == "marker":
        job["metadata"]["annotations"][proofs.MARKER] = "a" * 64
    else:
        job["spec"]["suspend"] = True
    with pytest.raises(ValueError):
        checks.planner._template(job, "worker-data", {}, "", {})


@pytest.mark.parametrize("fault", ["timeout", "lost-reply", "duplicate-keys", "namespace", "command", "image", "uid"])
def test_uncertain_create_cannot_be_adopted_from_a_matching_live_job(pending, capsys, fault):
    case = pending
    encode = case.respond

    def intercept(op, role, value):
        if op == "create":
            if fault == "timeout":
                raise subprocess.TimeoutExpired(checks.EXAMPLE, 30, stderr=checks.EXAMPLE)
            if fault == "lost-reply":
                raise subprocess.CalledProcessError(1, checks.EXAMPLE, output=checks.EXAMPLE)
            if fault == "duplicate-keys":
                return b'{"kind": "ignored", ' + encode(op, role, value)[1:]
            if fault in {"namespace", "uid"}:
                value["metadata"][fault] = ""
            else:
                value["spec"]["template"]["spec"]["containers"][1][fault] = checks.EXAMPLE
        return encode(op, role, value)

    case.respond = intercept
    blocked(case, capsys)
    assert len(case.sent) == 1
    first, = case.sent
    assert case.records[first].parent.is_dir() and not case.records[first].exists()
    case.respond = encode
    blocked(case, capsys)
    assert len(case.calls) == len(case.records) + 1


def test_interruption_after_recording_uid_resumes_only_unsent_roles(pending, capsys):
    case = pending
    encode = case.respond

    def interrupt(op, role, value):
        if op == "read":
            raise subprocess.TimeoutExpired(checks.EXAMPLE, 30)
        return encode(op, role, value)

    case.respond = interrupt
    blocked(case, capsys)
    first, = case.sent
    original = case.records[first].read_bytes()
    case.respond = encode
    execute(case, capsys)
    assert case.sent == case.receipts.keys() and case.records[first].read_bytes() == original


def test_stage_retired_during_first_create_stops_the_remaining_jobs(pending, capsys):
    case = pending
    encode = case.respond

    def retire(op, role, value):
        if op == "create":
            staged = checks.images._candidate_path(case.site, checks.chain.ledger.read(case.receipts[role]))
            checks.chain.write(staged, dict(checks.chain.ledger.read(staged), retireLocal=True))
        return encode(op, role, value)

    case.respond = retire
    blocked(case, capsys)
    first, = case.sent
    assert case.records[first].exists() and not case.records[max(case.records)].parent.exists()


@pytest.mark.parametrize("fault", ["conflict", "altered", "obsolete", "during"])
def test_no_adoption_or_create_with_changed_inputs(pending, capsys, fault):
    case = pending
    first = min(case.records)
    if fault == "conflict":
        case.sent.add(max(case.records))
    elif fault == "altered":
        batch = checks.chain.ledger.read(case.output)
        batch["jobs"][first]["spec"]["template"]["spec"]["hostPID"] = True
        case.submit[case.submit.index("--checks") + 2] = checks.chain.write(case.output, batch)[1]
    elif fault == "obsolete":
        case.templates[first].write_text(checks.EXAMPLE)
    else:
        encode = case.respond

        def interrupt(op, role, value):
            if op == "preflight":
                case.output.write_bytes(case.output.read_bytes() + b" ")
            return encode(op, role, value)

        case.respond = interrupt
    blocked(case, capsys)
    reads = [("preflight", role) for role in sorted(case.records)]
    assert case.calls == (reads if fault in {"conflict", "during"} else [])
    assert not any(p.parent.exists() for p in case.records.values())


@pytest.mark.parametrize("fault", [
    "wrong-pin", "replaced", "missing-marker", "pod-owner", "failed-pod", "receipt", "missing-receipt", "timeout",
])
def test_final_qualification_requires_first_uid_and_valid_pods(pending, capsys, fault):
    case = pending
    pin = execute(case, capsys)
    case.argv += ["--submission-sha256", pin]
    role = max(case.records)
    job, listing = case.live[role]
    pod = listing["items"][0]
    if fault == "wrong-pin":
        case.argv[-1] = "1" * 64
    elif fault == "missing-marker":
        del job["metadata"]["annotations"][proofs.MARKER]
        with pytest.raises(ValueError, match="qualification batch"):
            case.call("qualify", role, extra=["--job", job["metadata"]["name"]])
    elif fault == "receipt":
        record = checks.chain.ledger.read(case.records[role])
        checks.chain.write(case.records[role], dict(record, jobUID="other"))
    elif fault == "missing-receipt":
        case.records[role].rename(case.records[role].with_suffix(".lost"))
        blocked(case, capsys)
    elif fault == "timeout":
        def timeout(*args):
            raise subprocess.TimeoutExpired(checks.EXAMPLE, 30, stderr=checks.EXAMPLE)

        case.respond = timeout
    elif fault == "failed-pod":
        pod["status"]["containerStatuses"][1]["state"]["terminated"]["exitCode"] = 1
    else:
        pod["metadata"]["ownerReferences"][0]["uid"] = "other"
        if fault == "replaced":
            job["metadata"]["uid"] = "other"
            job["spec"]["selector"]["matchLabels"]["batch.kubernetes.io/controller-uid"] = "other"
            blocked(case, capsys)
    with pytest.raises(ValueError) as failure:
        manage_release_images.main()
    assert checks.EXAMPLE not in str(failure.value)
    assert not any(p.exists() for p in case.paths.values()) and not case.pending.exists()


def test_submission_receipt_must_survive_until_publication(pending, capsys):
    case = pending
    case.argv += ["--submission-sha256", execute(case, capsys)]
    manage_release_images.main()
    assert json.loads(capsys.readouterr().out)["qualified"]
    checks.chain.write(next(iter(case.records.values())), {})
    with pytest.raises(ValueError, match="submission"):
        case.call("reserve", extra=case.checks)
    assert not case.pending.exists() and not case.formal.copies
