import copy

import pytest

from local_platform.generation_control.campaign import Campaign, Coordinator, NodeError, preflight, state_lock


def config(nodes=1, batches=2):
    return {"name": "bounded production", "max_total_bytes": 8 * 1024**3,
            "nodes": [{"id": f"node-{i}", "url": f"http://127.0.0.1:{8080+i}", "resource_id": f"host/gpu-{i}"} for i in range(nodes)],
            "workloads": [{"id": f"work-{i}", "node_id": f"node-{i}", "batches": batches,
                           "request": {"recipe_id": "registered-recipe", "target_episodes": 2, "seed": 42+i}} for i in range(nodes)]}


class FakeNode:
    """Control-plane protocol fixture only; not native acceptance evidence."""
    def __init__(self):
        self.plans, self.jobs, self.datasets, self.keys = {}, {}, {}, {}
        self.available = True
        self.lose_submit_response = False
        self.lose_dataset_response = False
        self.calls = []
        self.family_override = None

    def request(self, method, path, body=None, key=None):
        self.calls.append((method, path, key))
        if path == "/api/generation-recipes":
            return {"items": [{"id": "registered-recipe", "available": self.available, "reason": "not validated"}]}
        if method == "GET" and path == "/api/generations":
            return {"items": copy.deepcopy(list(self.jobs.values()))}
        if method == "POST" and path == "/api/generation-plans":
            if key in self.keys:
                return copy.deepcopy(self.keys[key])
            number = len(self.plans)
            plan = {"id": f"plan-{number}", "status": "READY" if self.available else "BLOCKED", "request": body,
                    "recipe": {"id": body["recipe_id"], "identity_sha256": "provider-v1"}, "sha256": f"plan-hash-{number}"}
            self.plans[plan["id"]] = plan
            self.keys[key] = plan
            return copy.deepcopy(plan)
        if method == "POST" and path == "/api/generations":
            if key not in self.keys:
                plan = self.plans[body["plan_id"]]
                number = len(self.jobs)
                job = {"id": f"job-{number}", "plan_id": plan["id"], "status": "running", "accepted_episodes": 0,
                       "dataset_id": f"dataset-{number}"}
                self.keys[key] = job
                self.jobs[job["id"]] = job
            if self.lose_submit_response:
                self.lose_submit_response = False
                raise NodeError("simulated connection lost after server committed")
            return copy.deepcopy(self.keys[key])
        if method == "GET" and path.startswith("/api/generations/"):
            return copy.deepcopy(self.jobs[path.rsplit("/", 1)[-1]])
        if method == "GET" and path.startswith("/api/datasets/"):
            if self.lose_dataset_response:
                self.lose_dataset_response = False
                raise NodeError("dataset response temporarily lost")
            return copy.deepcopy(self.datasets[path.rsplit("/", 1)[-1]])
        if method == "POST" and path.endswith("/cancel"):
            job = self.jobs[path.split("/")[-2]]
            job["status"] = "cancelled"
            return copy.deepcopy(job)
        raise AssertionError((method, path))

    def complete(self, status="succeeded"):
        for job in self.jobs.values():
            if job["status"] != "running":
                continue
            plan = self.plans[job["plan_id"]]
            count = plan["request"]["target_episodes"]
            job.update(status=status, accepted_episodes=count)
            self.datasets[job["dataset_id"]] = {"generation_id": job["id"], "status": "READY",
                "native_success_verified": True, "accepted_episodes": count, "plan_sha256": plan["sha256"],
                "sha256": "dataset-hash", "size_bytes": 1024,
                "episodes": [{"source_family_id": self.family_override or f"family-{plan['request']['seed']}-{i}",
                              "split": plan["request"]["split"]} for i in range(count)]}


def test_two_nodes_dispatch_in_parallel_but_each_node_has_one_job(tmp_path):
    nodes = {f"node-{i}": FakeNode() for i in range(2)}
    runner = Coordinator(config(2), tmp_path / "state.json", nodes)
    assert runner.tick()["status_counts"] == {"pending": 2, "running": 2}
    assert all(len(node.jobs) == 1 for node in nodes.values())
    runner.tick()
    assert all(len(node.jobs) == 1 for node in nodes.values())
    for node in nodes.values():
        node.complete()
    runner.tick()
    runner.tick()
    assert all(len(node.jobs) == 2 for node in nodes.values())
    for node in nodes.values():
        node.complete()
    summary = runner.tick()
    assert summary["all_succeeded"] and summary["accepted_episodes"] == 8
    seeds = [item["request"]["seed"] for item in runner.state["items"]]
    assert len(set(seeds)) == 4


def test_response_loss_and_coordinator_restart_do_not_duplicate_job(tmp_path):
    node = FakeNode()
    node.lose_submit_response = True
    path = tmp_path / "state.json"
    runner = Coordinator(config(batches=1), path, {"node-0": node})
    runner.tick()
    assert len(node.jobs) == 1 and runner.state["items"][0]["job_id"] is None
    resumed = Coordinator(config(batches=1), path, {"node-0": node})
    resumed.tick()
    assert len(node.jobs) == 1 and resumed.state["items"][0]["job_id"] == "job-0"
    node.complete()
    assert resumed.tick()["all_succeeded"]
    resumed.tick()
    assert len(node.jobs) == 1


def test_dataset_read_failure_cannot_mark_batch_success(tmp_path):
    node = FakeNode()
    runner = Coordinator(config(batches=1), tmp_path / "state.json", {"node-0": node})
    runner.tick()
    node.complete()
    node.lose_dataset_response = True
    assert not runner.tick()["finished"]
    assert runner.tick()["all_succeeded"]


def test_unverified_recipe_is_blocked_by_normal_admission(tmp_path):
    node = FakeNode()
    node.available = False
    assert not preflight(config(), {"node-0": node})["ready"]
    assert not node.plans
    runner = Coordinator(config(batches=1), tmp_path / "state.json", {"node-0": node})
    assert runner.tick()["status_counts"] == {"blocked": 1}
    assert not node.jobs


def test_partial_jobs_are_not_automatically_retried(tmp_path):
    node = FakeNode()
    runner = Coordinator(config(batches=1), tmp_path / "state.json", {"node-0": node})
    runner.tick()
    node.complete("partial")
    summary = runner.tick()
    assert summary["finished"] and not summary["all_succeeded"]
    runner.tick()
    assert len(node.jobs) == 1


def test_resume_rejects_config_change_and_parallel_owner(tmp_path):
    path = tmp_path / "state.json"
    with state_lock(path):
        Coordinator(config(), path, {"node-0": FakeNode()})
        with pytest.raises(ValueError, match="already open"):
            with state_lock(path):
                pass
    changed = config()
    changed["workloads"][0]["request"]["target_episodes"] = 3
    with pytest.raises(ValueError, match="configuration changed"):
        Coordinator(changed, path, {"node-0": FakeNode()})


def test_cancel_does_not_submit_pending_work_but_resolves_uncertain_submit(tmp_path):
    node = FakeNode()
    node.lose_submit_response = True
    runner = Coordinator(config(), tmp_path / "state.json", {"node-0": node})
    runner.tick()
    assert len(node.jobs) == 1
    assert runner.cancel()["status_counts"] == {"cancelled": 2}
    assert len(node.jobs) == 1 and node.jobs["job-0"]["status"] == "cancelled"


def test_cross_node_source_family_split_leak_is_rejected(tmp_path):
    spec = config(2, batches=1)
    spec["workloads"][1]["request"]["split"] = "DEV"
    nodes = {f"node-{i}": FakeNode() for i in range(2)}
    for node in nodes.values():
        node.family_override = "shared-source-family"
    runner = Coordinator(spec, tmp_path / "state.json", nodes)
    runner.tick()
    for node in nodes.values():
        node.complete()
    assert runner.tick()["status_counts"] == {"attention": 1, "succeeded": 1}


def test_cancel_unknown_submission_never_creates_job(tmp_path):
    node = FakeNode()
    runner = Coordinator(config(batches=1), tmp_path / "state.json", {"node-0": node})
    item = runner.state["items"][0]
    item.update(plan_id="plan-uncertain", submit_attempted=True, status="planned")
    assert not runner.cancel()["finished"]
    assert not runner.tick()["finished"]
    assert not node.jobs
    assert all(method == "GET" for method, _, _ in node.calls)


def test_lost_read_permission_keeps_node_reserved_and_job_cancellable(tmp_path, monkeypatch):
    node = FakeNode()
    runner = Coordinator(config(), tmp_path / "state.json", {"node-0": node})
    runner.tick()
    original = node.request
    def forbidden(method, path, body=None, key=None):
        if method == "GET" and path.startswith("/api/generations/"):
            raise NodeError("Node returned HTTP 403", 403)
        return original(method, path, body, key)
    monkeypatch.setattr(node, "request", forbidden)
    assert runner.tick()["status_counts"] == {"attention": 1, "pending": 1}
    runner.tick()
    assert len(node.jobs) == 1
    monkeypatch.setattr(node, "request", original)
    assert runner.tick()["status_counts"] == {"pending": 1, "running": 1}
    runner.cancel()
    assert node.jobs["job-0"]["status"] == "cancelled" and len(node.jobs) == 1


def test_uncertain_submit_auth_failure_never_advances_next_batch(tmp_path, monkeypatch):
    node = FakeNode()
    node.lose_submit_response = True
    runner = Coordinator(config(), tmp_path / "state.json", {"node-0": node})
    runner.tick()
    original = node.request
    def forbidden(method, path, body=None, key=None):
        if method == "POST" and path == "/api/generations":
            raise NodeError("Node returned HTTP 403", 403)
        return original(method, path, body, key)
    monkeypatch.setattr(node, "request", forbidden)
    assert runner.tick()["status_counts"] == {"attention": 1, "pending": 1}
    runner.tick()
    assert len(node.jobs) == 1
    runner.cancel()
    assert node.jobs["job-0"]["status"] == "cancelled"


@pytest.mark.parametrize("mutation", [
    lambda c: c.update(max_total_bytes=1024),
    lambda c: c["nodes"][0].update(url="http://remote.example"),
    lambda c: c["nodes"][0].update(url="https://user:secret@example.com"),
    lambda c: c["nodes"][0].update(url="https://example.com/path"),
    lambda c: c["workloads"][0]["request"].update(target_episodes=20, max_candidates=2),
    lambda c: c["workloads"].append({**c["workloads"][0], "id": "second"}),
    lambda c: c["nodes"].append({**c["nodes"][0], "id": "second", "url": "http://127.0.0.1:8082"}),
])
def test_invalid_campaigns_fail_before_network(mutation):
    spec = config()
    mutation(spec)
    with pytest.raises(ValueError):
        Campaign.model_validate(spec)
