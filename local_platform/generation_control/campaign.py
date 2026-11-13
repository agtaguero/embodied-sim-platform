"""Restartable batch production through each node's normal generation API.

This coordinator does not run simulators or grant capability admission. Nodes
retain their own compute locks, frozen identities, budgets and dataset storage.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, build_opener, ProxyHandler

from pydantic import BaseModel, ConfigDict, Field, model_validator

from local_platform.generation_control.models import GenerationRequest

TERMINAL = {"succeeded", "partial", "failed", "cancelled", "interrupted", "blocked"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    url: str
    resource_id: str = Field(min_length=1, max_length=160)
    token_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")

    @model_validator(mode="after")
    def validate_url(self):
        parsed = urlsplit(self.url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or
                parsed.username or parsed.password or parsed.query or parsed.fragment or
                parsed.path not in {"", "/"}):
            raise ValueError("Node URL must be an HTTP(S) origin without credentials, paths or query")
        if parsed.scheme == "http":
            try:
                local = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                local = parsed.hostname == "localhost"
            if not local:
                raise ValueError("Remote nodes require HTTPS or a loopback SSH tunnel")
        self.url = self.url.rstrip("/")
        return self


class Workload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    node_id: str
    request: GenerationRequest
    batches: int = Field(default=1, ge=1, le=10000)


class Campaign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    nodes: list[Node] = Field(min_length=1, max_length=32)
    workloads: list[Workload] = Field(min_length=1, max_length=10000)
    max_total_bytes: int = Field(ge=1024)

    @model_validator(mode="after")
    def validate_budget(self):
        for values, description in (([node.id for node in self.nodes], "node ids"),
                                    ([node.url for node in self.nodes], "node URLs"),
                                    ([node.resource_id for node in self.nodes], "physical resource ids"),
                                    ([item.id for item in self.workloads], "workload ids")):
            if len(values) != len(set(values)):
                raise ValueError(f"Duplicate {description}")
        ids = {node.id for node in self.nodes}
        if any(work.node_id not in ids for work in self.workloads):
            raise ValueError("Workload refers to an unknown node")
        if any(work.request.max_candidates < work.request.target_episodes for work in self.workloads):
            raise ValueError("Candidate budget cannot be smaller than episode target")
        if sum(work.batches for work in self.workloads) > 10000:
            raise ValueError("At most 10000 batch jobs per campaign")
        budget = sum(work.batches * work.request.max_bytes for work in self.workloads)
        if budget > self.max_total_bytes:
            raise ValueError(f"Sum of job byte budgets {budget} exceeds campaign max_total_bytes")
        # Source-family assignments are local to a service. Do not let different
        # workloads request the same recipe/seed in different TRAIN/DEV splits.
        seeds = set()
        for work in self.workloads:
            key = (work.request.recipe_id, work.request.seed)
            if key in seeds:
                raise ValueError("Each workload for a recipe must use a distinct master seed")
            seeds.add(key)
        return self


class NodeError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class HTTPNode:
    def __init__(self, node):
        self.node = node
        # Local requests must not leave the machine through inherited proxies.
        self.opener = build_opener(ProxyHandler({})) if urlsplit(node.url).hostname in {"localhost", "127.0.0.1", "::1"} else build_opener()

    def request(self, method, path, body=None, key=None):
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["Idempotency-Key"] = key
        if self.node.token_env:
            token = os.environ.get(self.node.token_env)
            if not token:
                raise NodeError(f"Missing token environment variable {self.node.token_env}")
            headers["Authorization"] = "Bearer " + token
        request = Request(self.node.url + path, data=json.dumps(body, allow_nan=False).encode() if body is not None else None,
                          method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=20) as response:
                payload = response.read(8 * 1024 * 1024 + 1)
                if len(payload) > 8 * 1024 * 1024:
                    raise NodeError("Node JSON response exceeds 8 MiB")
                value = json.loads(payload)
                if not isinstance(value, dict):
                    raise NodeError("Node response must be an object")
                return value
        except HTTPError as exc:
            # Do not persist upstream bodies that may contain paths or secrets.
            raise NodeError(f"Node returned HTTP {exc.code}", exc.code) from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise NodeError(f"Node request failed ({type(exc).__name__})") from exc


@contextmanager
def state_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("This campaign state is already open by another coordinator") from exc
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def save_state(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class Coordinator:
    """Use inside state_lock for the entire process lifetime."""
    def __init__(self, config, path, clients=None):
        self.config, self.path = Campaign.model_validate(config), Path(path)
        self.clients = clients or {node.id: HTTPNode(node) for node in self.config.nodes}
        self.config_hash = digest(self.config.model_dump())
        if self.path.exists():
            self.state = json.loads(self.path.read_text())
            if self.state.get("config_sha256") != self.config_hash:
                raise ValueError("Campaign configuration changed; keep the old state and use a new state file")
        else:
            items, used_seeds = [], set()
            for work in self.config.workloads:
                for index in range(work.batches):
                    request = work.request.model_dump()
                    # Derive shards from the recipe/master seed, independently of
                    # node and split, so moving a batch cannot change its family.
                    key = [request["recipe_id"], request["seed"], index]
                    seed = int(digest(key)[:8], 16) % (2**31)
                    if (request["recipe_id"], seed) in used_seeds:
                        raise ValueError("Derived seed collision; select different master seeds")
                    used_seeds.add((request["recipe_id"], seed))
                    request["seed"] = seed
                    items.append({"id": f"{work.id}-{index:05d}", "node_id": work.node_id,
                                  "request": request, "status": "pending", "plan_id": None,
                                  "job_id": None, "dataset_id": None, "accepted_episodes": 0})
            self.state = {"schema_version": "generation-campaign.v1", "config_sha256": self.config_hash,
                          "name": self.config.name, "created_at": datetime.now(timezone.utc).isoformat(),
                          "items": items, "nodes": [node.model_dump() for node in self.config.nodes]}
            self._save()

    def _save(self):
        save_state(self.path, self.state)

    def _key(self, item, operation):
        return "campaign-" + digest([self.config_hash, item["id"], operation])

    def _start(self, item):
        client = self.clients[item["node_id"]]
        if item["plan_id"] is None:
            plan = client.request("POST", "/api/generation-plans", item["request"], self._key(item, "plan"))
            if plan.get("status") != "READY":
                item.update(status="blocked", reason="; ".join(plan.get("reasons", ["Plan is not ready"])))
                self._save()
                return
            if plan.get("request") != item["request"] or plan.get("recipe", {}).get("id") != item["request"]["recipe_id"]:
                raise ValueError("Node returned a plan for a different request")
            item.update(plan_id=plan["id"], plan_sha256=plan["sha256"],
                        recipe_identity=plan["recipe"]["identity_sha256"], status="planned")
            self._save()
        if item["job_id"] is None:
            item["submit_attempted"] = True
            self._save()
            job = client.request("POST", "/api/generations", {"plan_id": item["plan_id"]}, self._key(item, "submit"))
            if job.get("plan_id") != item["plan_id"]:
                raise ValueError("Node returned a job for a different plan")
            item.update(job_id=job["id"], status="running")
            self._save()

    def _poll(self, item):
        client = self.clients[item["node_id"]]
        job = client.request("GET", "/api/generations/" + quote(item["job_id"], safe=""))
        if job.get("plan_id") != item["plan_id"] or job.get("id") != item["job_id"]:
            raise ValueError("Job identity changed on the assigned node")
        item.update(accepted_episodes=job.get("accepted_episodes", 0), attempted_candidates=job.get("attempted_candidates", 0),
                    rejected_candidates=job.get("rejected_candidates", 0), stopped_reason=job.get("stopped_reason"))
        status = job["status"]
        if status in TERMINAL and status != "blocked":
            # Cancelled status may be visible before candidate draining and dataset
            # publication. Never count a missing publication as complete success.
            if status == "succeeded":
                dataset = client.request("GET", "/api/datasets/" + quote(job["dataset_id"], safe=""))
                if (dataset.get("generation_id") != job["id"] or dataset.get("status") != "READY" or
                        not dataset.get("native_success_verified") or
                        dataset.get("accepted_episodes") != item["request"]["target_episodes"] or
                        dataset.get("plan_sha256") != item["plan_sha256"]):
                    raise ValueError("Published dataset does not satisfy the frozen batch")
                families = self.state.setdefault("source_family_splits", {})
                batch_families = {}
                for episode in dataset["episodes"]:
                    family, split = episode["source_family_id"], episode["split"]
                    if split != item["request"]["split"] or families.get(family, split) != split:
                        raise ValueError("A source family crosses dataset splits across campaign nodes")
                    batch_families[family] = split
                families.update(batch_families)
                item.update(dataset_sha256=dataset["sha256"], size_bytes=dataset["size_bytes"])
            item.update(status=status, dataset_id=job.get("dataset_id"))
        elif status not in {"queued", "running"}:
            raise ValueError("Unknown generation job status")
        else:
            item["status"] = "running"
        self._save()

    def tick(self):
        """Advance each node once, with at most one active campaign job per node."""
        if self.state.get("cancel_requested"):
            return self.cancel()
        for node in self.config.nodes:
            items = [item for item in self.state["items"] if item["node_id"] == node.id]
            active = next((item for item in items if item["status"] not in TERMINAL), None)
            if active is None:
                continue
            try:
                if active["job_id"]:
                    self._poll(active)
                else:
                    self._start(active)
                active.pop("last_error", None)
            except NodeError as exc:
                # An uncertain POST is retried with exactly the same key on the
                # same node. Never fail over and create duplicate native jobs.
                active["last_error"] = str(exc)
                if exc.status is not None and 400 <= exc.status < 500 and exc.status not in {408, 429}:
                    # A live or uncertain remote job still owns this node's slot.
                    # Losing permission to inspect it must not orphan the job or
                    # allow the next batch to start. Recovery/cancel remain possible.
                    status = "attention" if active["job_id"] or active.get("submit_attempted") else "blocked"
                    active.update(status=status, reason=str(exc))
            except (ValueError, KeyError, TypeError) as exc:
                status = "attention" if active["job_id"] or active.get("submit_attempted") else "blocked"
                active.update(status=status, reason=str(exc))
            self._save()
        return self.summary()

    def cancel(self):
        self.state["cancel_requested"] = True
        self._save()
        for item in self.state["items"]:
            if item["status"] in TERMINAL:
                continue
            if item["job_id"]:
                try:
                    self.clients[item["node_id"]].request("POST", "/api/generations/" + quote(item["job_id"], safe="") + "/cancel")
                except NodeError as exc:
                    item["last_error"] = str(exc)
                    self._save()
                    continue
            elif item["plan_id"] and item.get("submit_attempted"):
                # Never repeat a POST while cancelling: it might create a job
                # whose original request never reached the node. An ambiguous
                # outcome remains pending until a matching job can be found.
                try:
                    jobs = self.clients[item["node_id"]].request("GET", "/api/generations")["items"]
                    job = next((job for job in jobs if job.get("plan_id") == item["plan_id"] and not job.get("retry_of")), None)
                    if job is None:
                        item["last_error"] = "Cancellation awaits an uncertain submission outcome; no new job was created"
                        self._save()
                        continue
                    item["job_id"] = job["id"]
                    self._save()
                    self.clients[item["node_id"]].request("POST", "/api/generations/" + quote(item["job_id"], safe="") + "/cancel")
                except NodeError as exc:
                    item["last_error"] = str(exc)
                    self._save()
                    continue
            item["status"] = "cancelled"
            self._save()
        return self.summary()

    def summary(self):
        items = self.state["items"]
        counts = {status: sum(item["status"] == status for item in items) for status in sorted({item["status"] for item in items})}
        return {"name": self.config.name, "jobs": len(items), "status_counts": counts,
                "target_episodes": sum(item["request"]["target_episodes"] for item in items),
                "accepted_episodes": sum(item["accepted_episodes"] for item in items),
                "all_succeeded": all(item["status"] == "succeeded" for item in items),
                "finished": all(item["status"] in TERMINAL for item in items)}


def preflight(config, clients=None):
    config = Campaign.model_validate(config)
    clients = clients or {node.id: HTTPNode(node) for node in config.nodes}
    rows = []
    for node in config.nodes:
        catalog = clients[node.id].request("GET", "/api/generation-recipes")
        recipes = {item["id"]: item for item in catalog["items"]}
        for work in (work for work in config.workloads if work.node_id == node.id):
            recipe = recipes.get(work.request.recipe_id, {})
            rows.append({"workload_id": work.id, "node_id": node.id, "batches": work.batches,
                         "target_episodes": work.batches * work.request.target_episodes,
                         "available": recipe.get("available", False),
                         "reason": recipe.get("reason", "Recipe is not registered"),
                         "identity_sha256": recipe.get("identity_sha256")})
    return {"name": config.name, "workloads": rows, "ready": all(row["available"] for row in rows),
            "reserved_bytes": sum(work.batches * work.request.max_bytes for work in config.workloads)}
