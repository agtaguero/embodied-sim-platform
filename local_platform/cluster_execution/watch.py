"""Coalesce Kubernetes observations into bounded reconciliation hints."""

from __future__ import annotations

import logging
import threading
import time

from .models import ClusterUnavailable

ATTEMPT_LABEL = "execution.sim-platform.io/attempt"


class ObjectWatch:
    def __init__(self, client, *, limit=4096):
        self.client = client
        self.limit = limit
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.lock = threading.Lock()
        self.pending = set()
        self.full = False
        self.seen = {"jobs": {}, "pods": {}}
        self.versions = {}
        self.relists = {"jobs": 0, "pods": 0}
        self.disconnects = {"jobs": 0, "pods": 0}
        self.threads = []

    def _observation(self, kind, item, *, deleted=False):
        metadata = item.get("metadata", {})
        uid, version = metadata.get("uid"), metadata.get("resourceVersion")
        attempt = metadata.get("labels", {}).get(ATTEMPT_LABEL)
        if not all(isinstance(value, str) and value for value in (uid, version, attempt)):
            raise ClusterUnavailable("Managed object omitted its UID, resourceVersion or attempt label")
        observations = self.seen[kind]
        if not deleted and observations.get(uid) == (version, attempt):
            return
        if deleted:
            observations.pop(uid, None)
        elif len(observations) < self.limit or uid in observations:
            observations[uid] = (version, attempt)
        else:
            self.full = True
        if len(self.pending) < self.limit:
            self.pending.add(attempt)
        else:
            self.full = True
        self.changed.set()

    def refresh(self, kind):
        items, version = self.client.managed_snapshot(kind)
        with self.lock:
            previous = set(self.seen[kind])
            for item in items:
                self._observation(kind, item)
                previous.discard(item["metadata"]["uid"])
            for uid in previous:
                _, attempt = self.seen[kind].pop(uid)
                if len(self.pending) < self.limit:
                    self.pending.add(attempt)
                else:
                    self.full = True
            if kind not in self.versions:
                self.full = True
            self.versions[kind] = version
            self.relists[kind] += 1
            self.changed.set()
        return version

    def observe(self, kind, event):
        item = event["object"]
        with self.lock:
            if event["type"] == "BOOKMARK":
                version = item.get("metadata", {}).get("resourceVersion")
                if not isinstance(version, str) or not version:
                    raise ClusterUnavailable("Watch bookmark has no resourceVersion")
            elif event["type"] in {"ADDED", "MODIFIED", "DELETED"}:
                self._observation(kind, item, deleted=event["type"] == "DELETED")
                version = item["metadata"]["resourceVersion"]
            else:
                raise ClusterUnavailable("Kubernetes returned an unknown watch event")
            self.versions[kind] = version

    def _run(self, kind):
        delay = 0.25
        version = None
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                if version is None:
                    version = self.refresh(kind)
                for event in self.client.watch_managed(kind, version):
                    if self.stop.is_set():
                        return
                    self.observe(kind, event)
                    version = self.versions[kind]
            except (ClusterUnavailable, KeyError, TypeError):
                logging.getLogger(__name__).warning("Managed %s watch needs a fresh list", kind)
                version = None
                with self.lock:
                    self.disconnects[kind] += 1
            delay = 0.25 if time.monotonic() - started >= 4 else min(8, delay * 2)
            self.stop.wait(delay)

    def start(self):
        for kind in self.seen:
            thread = threading.Thread(target=self._run, args=(kind,), name="watch-" + kind, daemon=True)
            self.threads.append(thread)
            thread.start()

    def drain(self):
        with self.lock:
            keys, full = self.pending, self.full
            self.pending, self.full = set(), False
            self.changed.clear()
            return keys, full

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(timeout=10)
