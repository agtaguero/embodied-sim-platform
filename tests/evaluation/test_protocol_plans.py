"""Persistent planning is not execution, and blocked cases remain in the denominator."""
import json

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_protocols import ProtocolError, digest, get_protocol
from local_platform.protocol_plans import ProtocolPlanService, mount_protocol_plans_api
from local_platform.protocol_plans.service import encoded
from local_platform.protocol_plans.service import MAX_OFFSET

ROBOTWIN = "robotwin-serial-native.v4"
LIBERO = "libero-vla-default.v1"
ROBODOJO = "robodojo-simulation42.v2"


@pytest.fixture
def api(tmp_path):
    service = ProtocolPlanService(tmp_path)
    app = FastAPI()
    mount_protocol_plans_api(app, service)
    with TestClient(app) as client:
        yield client, service


def selection(protocol_id=LIBERO, *, full=False, **overrides):
    protocol = get_protocol(protocol_id)
    result = {"protocol_id": protocol_id, "expected_sha256": protocol["sha256"]}
    if not full:
        result["configuration_ids"] = [protocol["configurations"][0]["id"]]
    if overrides:
        result["overrides"] = overrides
    return result


def create(client, *, selected=None, name="Frozen subset", path="/api/protocol-plans", key=None):
    response = client.post(path, json={"name": name, "selection": selected or selection()},
                           headers={"Idempotency-Key": key} if key else {})
    assert response.status_code == 201, response.text
    return response.json()


def test_catalog_resolves_configuration_defaults_without_execution(api):
    client, _ = api
    catalog = client.get("/api/evaluation-protocols").json()["items"]
    assert [item["id"] for item in catalog if item["benchmark_id"] == "robocasa"] == ["robocasa-pretrain-default.v4"]
    assert len(catalog) == 9 and all(not item["executable"] for item in catalog)
    assert [item["id"] for item in catalog if item["benchmark_id"] == "simpler"] == ["simpler-visual-matching.v1", "simpler-octo-bridge.v1"]
    assert [item["id"] for item in catalog if item["benchmark_id"] == "robotwin"] == [ROBOTWIN]
    assert client.get("/api/evaluation-protocols/robotwin-easy-hard.v1").status_code == 404
    protocol = client.get("/api/evaluation-protocols/" + LIBERO).json()
    config = protocol["configurations"][0]
    assert config["episodes"] == 50 and config["robot_id"] and config["groups"]
    assert client.get("/api/evaluation-protocols/unknown").status_code == 404
    assert client.post("/api/evaluation-protocols/inspect-sources", json={"source_roots": {"libero": "/tmp"}}).status_code == 405


def test_complete_robotwin_persists_all_10000_blocked_cases_and_export(api, tmp_path):
    client, service = api
    record = create(client, selected=selection(ROBOTWIN, full=True))
    plan = record["plan"]
    assert plan["classification"] == "complete"
    assert plan["requested_cases"] == plan["blocked_cases"] == plan["effective_case_denominator"] == 10000
    assert not plan["execution_available"] and not plan["official_score_available"]
    assert "cases" not in plan and "protocol_snapshot" not in record
    url = "/api/protocol-plans/" + record["id"]
    exported = client.get(url + "/export")
    assert exported.status_code == 200
    assert "attachment" in exported.headers["content-disposition"]
    frozen = exported.json()
    cases = frozen["plan"]["cases"]
    assert len(cases) == 10000 and all(item["status"] == "BLOCKED" and item["blockers"] for item in cases)
    assert all(item["scenario"]["actual_seed"] is None for item in cases)
    restarted = ProtocolPlanService(tmp_path)
    assert restarted.get(record["id"]) == record
    assert restarted.get(record["id"], full=True) == frozen
    assert client.post(url + "/start", json={}).status_code == 404
    assert not hasattr(service, "submit")


def test_preview_subset_custom_and_paired_aggregation(api):
    client, _ = api
    subset = client.post("/api/protocol-plans/preview", json=selection()).json()
    assert subset["classification"] == "official_subset" and subset["requested_cases"] == 50
    assert subset["denominators"]["reference_selected_cases"] == 50 and "cases" not in subset
    custom = client.post("/api/protocol-plans/preview", json=selection(episodes=2)).json()
    assert custom["classification"] == "custom" and custom["requested_cases"] == 2
    assert custom["reference_selected_cases"] == 50 and custom["deviations"]
    configs = get_protocol(ROBODOJO)["configurations"]
    paired_config = next(c for c in configs if sum(x["task_id"] == c["task_id"] for x in configs) > 1)
    chosen = {**selection(ROBODOJO), "configuration_ids": [paired_config["id"]]}
    paired = client.post("/api/protocol-plans/preview", json=chosen).json()
    assert paired["incomplete_aggregation_groups"]


def test_task_set_roundtrip_copy_idempotency_and_archive(api):
    client, service = api
    chosen = selection(episodes=2)
    taskset = create(client, selected=chosen, path="/api/protocol-task-sets", key="same-key")
    read = client.get("/api/protocol-task-sets/" + taskset["id"]).json()
    assert read == taskset
    saved = create(client, selected=read["selection"], key="same-key")
    assert saved["plan"]["sha256"] == read["plan"]["sha256"]
    url = "/api/protocol-plans/" + saved["id"]
    clone = client.post(url + "/copy", json={"name": "copy"}, headers={"Idempotency-Key": "copy-key"}).json()
    assert clone["id"] != saved["id"] and clone["source_plan_id"] == saved["id"]
    assert clone["selection"] == saved["selection"] and clone["plan"] == saved["plan"]
    assert client.post(url + "/copy", json={"name": "copy"}, headers={"Idempotency-Key": "copy-key"}).json() == clone
    assert client.post(url + "/copy", json={"name": "different"}, headers={"Idempotency-Key": "copy-key"}).status_code == 409
    archived = client.post(url + "/archive", json={"archived": True}).json()
    assert archived["archived"] and archived["created_at"] == saved["created_at"]
    assert client.get("/api/protocol-plans").json()["total"] == 2
    assert client.get("/api/protocol-plans?archived=false").json()["total"] == 1
    assert client.get("/api/protocol-plans?archived=true").json()["items"] == [archived]
    assert client.get("/api/protocol-task-sets").json()["total"] == 1
    assert client.get("/api/protocol-plans/" + taskset["id"]).status_code == 404
    assert client.post(url + "/archive", json={"archived": False}).json() == saved
    assert service.get(saved["id"], full=True)["plan"]["cases"]


def test_stable_idempotency_replay_conflicts_and_normalized_order(api):
    client, _ = api
    protocol = get_protocol(LIBERO)
    chosen = selection()
    chosen["configuration_ids"] = [x["id"] for x in protocol["configurations"][:2]][::-1]
    chosen["overrides"] = {"eval_seeds": [3, 1], "episodes": 1}
    first = create(client, selected=chosen, key="save-key")
    chosen["configuration_ids"].reverse()
    chosen["overrides"]["eval_seeds"].reverse()
    assert create(client, selected=chosen, key="save-key") == first
    assert first["selection"]["configuration_ids"] == chosen["configuration_ids"]
    assert first["selection"]["overrides"]["eval_seeds"] == [1, 3]
    assert client.post("/api/protocol-plans", json={"name": "changed", "selection": chosen},
                       headers={"Idempotency-Key": "save-key"}).status_code == 409
    assert client.post("/api/protocol-plans", json={"name": "valid", "selection": chosen},
                       headers={"Idempotency-Key": " "}).status_code == 422


@pytest.mark.parametrize("source_kind", ["plan", "task_set"])
@pytest.mark.parametrize("target_kind", ["plan", "task_set"])
def test_derived_creation_persists_verified_source_across_record_kinds(api, source_kind, target_kind):
    client, service = api
    source = service.create({"name": "original", "selection": selection(episodes=2)}, kind=source_kind)
    original = service.get(source["id"], kind=source_kind, full=True)
    reference = {"kind": source_kind, "id": source["id"], "plan_sha256": source["plan"]["sha256"]}
    prefix = "/api/protocol-plans" if target_kind == "plan" else "/api/protocol-task-sets"
    response = client.post(prefix, json={"name": "adjusted", "selection": selection(episodes=3), "source": reference})
    assert response.status_code == 201, response.text
    derived = response.json()
    assert derived["source"] == {**reference, "name": source["name"], "relationship": "derived",
        "protocol_id": source["plan"]["protocol"]["id"], "protocol_sha256": source["plan"]["protocol"]["sha256"],
        "planner_sha256": source["provenance"]["planner_sha256"], "plan_changed": True, "planner_changed": False}
    assert derived["source_plan_id"] == (source["id"] if source_kind == "plan" else None)
    assert derived["source_task_set_id"] == (source["id"] if source_kind == "task_set" else None)
    assert derived["plan"]["requested_cases"] == 3 and derived["plan"]["sha256"] != source["plan"]["sha256"]
    assert client.get(prefix + "/" + derived["id"]).json()["source"] == derived["source"]
    assert client.get(prefix + "/" + derived["id"] + "/export").json()["source"] == derived["source"]
    assert client.get(prefix).json()["items"][0]["source"] == derived["source"]
    assert service.get(source["id"], kind=source_kind, full=True) == original


def test_source_rebuild_uses_current_planner_without_rewriting_old_snapshot(api, monkeypatch):
    client, service = api
    from local_platform.protocol_plans import service as implementation
    current = implementation.planner_identity()
    with monkeypatch.context() as old:
        old.setattr(implementation, "planner_identity", lambda: "a" * 64)
        source = service.create({"name": "old planner", "selection": selection(episodes=1)})
    assert service.get(source["id"])["binding"]["planner_status"] == "changed"
    reference = {"kind": "plan", "id": source["id"], "plan_sha256": source["plan"]["sha256"]}
    response = client.post("/api/protocol-plans", json={"name": "rebuilt", "selection": selection(episodes=1), "source": reference})
    assert response.status_code == 201, response.text
    rebuilt = response.json()
    assert rebuilt["provenance"]["planner_sha256"] == current
    assert rebuilt["source"]["planner_sha256"] == "a" * 64 and rebuilt["source"]["planner_changed"] is True
    assert rebuilt["source"]["plan_changed"] is False and rebuilt["binding"]["planner_status"] == "current"
    assert service.get(source["id"])["provenance"]["planner_sha256"] == "a" * 64


@pytest.mark.parametrize("change,status", [
    ({"id": "pp-missing"}, 404), ({"kind": "task_set"}, 404),
    ({"plan_sha256": "a" * 64}, 409), ({"kind": "model"}, 422),
    ({"name": "forged source name"}, 422), ({"planner_sha256": "a" * 64}, 422),
])
def test_source_reference_rejects_missing_wrong_kind_stale_and_forged_fields(api, change, status):
    client, service = api
    source = service.create({"name": "original", "selection": selection(episodes=1)})
    reference = {"kind": "plan", "id": source["id"], "plan_sha256": source["plan"]["sha256"], **change}
    response = client.post("/api/protocol-plans", json={"name": "derived", "selection": selection(episodes=2), "source": reference})
    assert response.status_code == status, response.text
    assert service.list()["total"] == 1


def test_source_cannot_claim_a_different_protocol_or_deleted_snapshot(api):
    client, service = api
    source = service.create({"name": "original", "selection": selection(episodes=1)})
    reference = {"kind": "plan", "id": source["id"], "plan_sha256": source["plan"]["sha256"]}
    payload = {"name": "derived", "selection": selection(ROBOTWIN, episodes=1), "source": reference}
    assert client.post("/api/protocol-plans", json=payload).status_code == 409
    with service.connection(write=True) as db:
        db.execute("DELETE FROM records WHERE id=?", (source["id"],))
    payload["selection"] = selection(episodes=1)
    assert client.post("/api/protocol-plans", json=payload).status_code == 404
    assert service.list()["total"] == 0


def test_source_is_part_of_idempotency_identity_but_legacy_keys_are_preserved(api):
    client, service = api
    chosen = selection(episodes=1)
    source = create(client, selected=chosen, key="legacy-key")
    reference = {"kind": "plan", "id": source["id"], "plan_sha256": source["plan"]["sha256"]}
    payload = {"name": "derived", "selection": chosen, "source": reference}
    headers = {"Idempotency-Key": "derived-key"}
    first = client.post("/api/protocol-plans", json=payload, headers=headers)
    assert first.status_code == 201
    assert client.post("/api/protocol-plans", json=payload, headers=headers).json() == first.json()
    for alternate in (None, {**reference, "id": first.json()["id"]}):
        assert client.post("/api/protocol-plans", json={**payload, "source": alternate}, headers=headers).status_code == 409
    legacy = {"name": source["name"], "selection": chosen, "source": None}
    assert client.post("/api/protocol-plans", json=legacy, headers={"Idempotency-Key": "legacy-key"}).json() == source
    assert "source" not in source


@pytest.mark.parametrize("value", [MAX_OFFSET + 1, 2**63, 2**100])
def test_pagination_rejects_oversized_offset_before_sqlite_binding(api, value):
    client, service = api
    source = service.create({"name": "one", "selection": selection(episodes=1)})
    for path in ("/api/protocol-plans", "/api/protocol-task-sets", "/api/protocol-plans/" + source["id"] + "/cases"):
        assert client.get(path + f"?offset={value}").status_code == 422
        assert client.get(path + f"?offset={MAX_OFFSET}").status_code == 200
    with pytest.raises(HTTPException) as error:
        service.list(offset=value)
    assert error.value.status_code == 422


def test_catalog_drift_keeps_original_snapshot_readable_and_copyable(api, monkeypatch):
    client, service = api
    requested = selection(episodes=2)
    saved = create(client, selected=requested, key="before-drift")
    frozen = service.get(saved["id"], full=True)
    def changed(protocol_id, **kwargs):
        protocol = get_protocol(protocol_id)
        protocol["sha256"] = "f" * 64
        return protocol
    monkeypatch.setattr("local_platform.protocol_plans.service.get_protocol", changed)
    read = service.get(saved["id"], full=True)
    assert read["binding"]["catalog_status"] == "changed"
    assert read["plan"] == frozen["plan"] and read["protocol_snapshot"] == frozen["protocol_snapshot"]
    clone = service.copy(saved["id"], "old snapshot copy")
    assert clone["binding"]["catalog_status"] == "changed" and clone["plan"] == saved["plan"]
    replay = create(client, selected=requested, key="before-drift")
    assert replay["id"] == saved["id"] and replay["created_at"] == saved["created_at"]
    def missing(*args, **kwargs):
        raise ProtocolError("Unknown versioned protocol")
    monkeypatch.setattr("local_platform.protocol_plans.service.get_protocol", missing)
    assert service.get(saved["id"])["binding"]["catalog_status"] == "unavailable"
    assert service.copy(saved["id"], "unavailable catalog copy")["plan"] == saved["plan"]


def test_cases_and_history_have_bounded_stable_pagination(api):
    client, _ = api
    saved = create(client)
    create(client, name="second")
    url = "/api/protocol-plans/" + saved["id"] + "/cases"
    first = client.get(url + "?offset=0&limit=17").json()
    second = client.get(url + "?offset=7&limit=7").json()
    final = client.get(url + "?offset=14&limit=50").json()
    assert first["total"] == second["total"] == final["total"] == 50
    cases = first["items"] + second["items"] + final["items"]
    assert len({c["case_id"] for c in cases}) == 50
    assert first["denominators"]["blocked_cases"] == 50
    assert client.get(url + "?offset=50").json()["items"] == []
    assert client.get(url + "?limit=201").status_code == 422
    assert client.get(url + "?offset=-1").status_code == 422
    page = client.get("/api/protocol-plans?offset=1&limit=1").json()
    assert page["total"] == 2 and page["items"][0]["id"] == saved["id"]
    assert "cases" not in page["items"][0]["plan"]
    assert client.get("/api/protocol-plans?limit=101").status_code == 422


@pytest.mark.parametrize("mutation", [
    {"expected_sha256": "a" * 64}, {"configuration_ids": []}, {"configuration_ids": ["unknown"]},
    {"configuration_ids": ["x", "x"]}, {"overrides": {"episodes": True}},
    {"overrides": {"episodes": "2"}}, {"overrides": {"eval_seeds": [1, {}]}},
    {"overrides": {"worker": "experimental"}}, {"dependency_blockers": {}},
    {"status": "succeeded"}, {"source_roots": {"libero": "/tmp"}},
])
def test_tampered_or_unsafe_client_inputs_are_rejected(api, mutation):
    client, _ = api
    chosen = {**selection(), **mutation}
    for path, body in [("/api/protocol-plans/preview", chosen),
                       ("/api/protocol-plans", {"name": "invalid", "selection": chosen})]:
        assert client.post(path, json=body).status_code in {409, 422}


def test_name_body_and_case_budget_limits(api):
    client, _ = api
    for name in ("", " ", "x" * 101):
        assert client.post("/api/protocol-plans", json={"name": name, "selection": selection()}).status_code == 422
    chosen = selection(ROBOTWIN, full=True, episodes=10000)
    assert client.post("/api/protocol-plans/preview", json=chosen).status_code == 422
    assert client.post("/api/protocol-plans/preview", content=b"x" * (256 * 1024 + 1)).status_code == 413
    assert client.post("/api/protocol-plans/preview", content=iter([b"x" * 200000, b"y" * 100000])).status_code == 413


@pytest.mark.parametrize("mutation", ["selection", "case", "snapshot", "provenance"])
def test_persisted_identity_or_case_tampering_cannot_be_read(api, mutation):
    client, service = api
    saved = create(client, selected=selection(episodes=1))
    with service.connection(write=True) as db:
        row = db.execute("SELECT document FROM records WHERE id=?", (saved["id"],)).fetchone()
        record = json.loads(row["document"])
        if mutation == "selection":
            record["selection"]["overrides"]["episodes"] = 2
        elif mutation == "case":
            record["plan"]["cases"][0]["scenario"]["init_state_index"] = 2
            record["plan"]["sha256"] = digest({k: v for k, v in record["plan"].items() if k != "sha256"})
        elif mutation == "snapshot":
            record["protocol_snapshot"]["version"] = 9
        else:
            record["provenance"]["protocol_version"] = 9
        db.execute("UPDATE records SET document=?,document_sha256=? WHERE id=?",
                   (encoded(record), digest(record), saved["id"]))
    assert client.get("/api/protocol-plans/" + saved["id"]).status_code == 409
    assert client.get("/api/protocol-plans/" + saved["id"] + "/export").status_code == 409


@pytest.mark.parametrize("protocol_id", ["robocasa-target50-pretrain.v3", "robocasa-target50-target.v3",
    "robotwin-easy-hard.v2", "robocasa-target50-pretrain.v2",
    "robocasa-target50-target.v2", "libero-benchmark-default.v2", "libero-benchmark-default.v1", "libero-full130-reference.v1",
    "libero-full130-platform-adapter.v2"])
def test_retired_protocol_cannot_be_previewed_created_or_copied_over_http(api, protocol_id):
    client, service = api
    chosen = selection(protocol_id)
    historical = service.create({"name": "Historical fixture", "selection": chosen})
    for path, body in (("/api/protocol-plans/preview", chosen),
                       ("/api/protocol-plans", {"name": "new", "selection": chosen}),
                       ("/api/protocol-task-sets", {"name": "new", "selection": chosen}),
                       (f"/api/protocol-plans/{historical['id']}/copy", {"name": "copy"})):
        assert client.post(path, json=body).status_code == 410
    assert client.get(f"/api/protocol-plans/{historical['id']}").status_code == 200
