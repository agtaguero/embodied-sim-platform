"""Process-local presentation snapshots, never generation execution authority."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import threading
import time


PUBLIC_FIELDS = frozenset({
    "id", "name", "benchmark_id", "task_id", "backend_id", "method", "robot_id",
    "control_mode", "description", "available", "reason", "validation_status",
    "sampling_preset", "source_episode_count", "source_kind", "release", "prepared_version", "recipe_target", "preparation_state",
    "identity_sha256", "official_benchmark_score",
    "validation_accepted_episodes", "validation_target_episodes",
    "validation_quantity_shortfall", "validation_note",
    "dependencies_ready", "dependency_reason", "declaration_sha256", "validation_evidence_verified",
})


def public_catalog(value):
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        raise ValueError("Invalid generation catalog snapshot")
    from .catalog import recipe_definitions
    from local_platform.native.content import digest
    from .acceptance import evidence_meets_minimum
    # Disk and child-process snapshots already contain the public fields.
    # Only raw provider rows need the registry to derive their bindings.
    declarations = ({recipe["id"]: recipe for recipe, _ in recipe_definitions()}
                    if any("provider" in item for item in value["items"]) else {})
    items = []
    for item in value["items"]:
        public = {key: deepcopy(item[key]) for key in PUBLIC_FIELDS if key in item}
        declared = declarations.get(item["id"])
        if declared and "provider" in item:
            public["declaration_sha256"] = digest({key: item.get(key) for key in declared})
            evidence = item.get("validation_evidence") or {}
            public["validation_evidence_verified"] = bool(
                item.get("identity_sha256") and evidence.get("identity_sha256") == item["identity_sha256"]
                and evidence_meets_minimum(evidence, official_mimicgen=item.get("method") == "DEMO_AUGMENT"))
        items.append(public)
    return {"schema_version": value.get("schema_version", "generation-catalog.v1"),
            "items": items,
            "coverage": deepcopy(value.get("coverage", []))}


class CatalogSnapshot:
    def __init__(self, loader, *, ttl_seconds=60., clock=time.monotonic):
        self._loader, self._ttl, self._clock = loader, ttl_seconds, clock
        self._lock = threading.Lock()
        self._value = None
        self._checked_at = None
        self._error = None
        self._last_attempt = None
        self._running = False
        self._closed = False

    def read(self, *, refresh=False):
        with self._lock:
            expired = self._last_attempt is None or self._clock() - self._last_attempt >= self._ttl
            if not self._closed and not self._running and (refresh or self._last_attempt is None):
                self._running = True
                self._last_attempt = self._clock()
                self._error = None
                try:
                    threading.Thread(target=self._refresh, daemon=True,
                                     name="generation-catalog-snapshot").start()
                except RuntimeError as exc:
                    self._running = False
                    self._error = str(exc)
            result = deepcopy(self._value) if self._value is not None else {
                "schema_version": "generation-catalog.v1", "items": [], "coverage": []}
            state = "error" if self._error else "ready" if self._value is not None else "loading"
            result["catalog_status"] = {"state": state, "checked_at": self._checked_at,
                                        "error": self._error, "refreshing": self._running, "stale": expired,
                                        "verification_scope": "DISPLAY_SNAPSHOT"}
            return result

    def _refresh(self):
        try:
            value, error = public_catalog(self._loader()), None
        except BaseException as exc:
            value, error = None, str(exc)[:1000] or type(exc).__name__
        with self._lock:
            self._running = False
            # close() is irreversible: a late read cannot republish its result.
            if self._closed:
                return
            self._last_attempt = self._clock()
            if error is None:
                self._value = value
                self._checked_at = datetime.now(timezone.utc).isoformat()
            self._error = error

    def close(self):
        with self._lock:
            self._closed = True
            self._running = False
            self._error = "生成能力目录服务已停止"
