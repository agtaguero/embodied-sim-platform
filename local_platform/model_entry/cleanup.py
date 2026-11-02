"""Retain local execution capacity until external session closure is confirmed."""
from __future__ import annotations

import threading
import uuid


class ExternalCleanup:
    def __init__(self, sessions, capacity):
        self.sessions, self.capacity = sessions, capacity
        self.lock = threading.RLock()
        self.held = {}
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = None

    def hold(self, lease, session_ids):
        with self.lock:
            self.held[id(lease)] = (lease, tuple(session_ids))
        self.wake.set()

    def _reconcile(self):
        self.sessions.recover()
        with self.lock:
            for key, (lease, identifiers) in list(self.held.items()):
                if all(self.sessions.cleanup_confirmed(identifier) for identifier in identifiers):
                    lease.release('failed')
                    del self.held[key]

    def start(self):
        self.sessions.recover()
        pending = self.sessions.pending()
        if pending:
            # Manager acquires ownership before this call and has not started
            # schedulers yet; reestablish the lost process's exclusive fence.
            lease = self.capacity.claim('external_session_cleanup', 'recovery-' + uuid.uuid4().hex,
                                        mode='exclusive', cancel=self.stop.is_set)
            if lease is None:
                raise RuntimeError('无法恢复外部会话的待清理资源占用')
            self.hold(lease, [item['id'] for item in pending])
        self.thread = threading.Thread(target=self._run, name='external-session-cleanup', daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop.is_set():
            self.wake.wait(5)
            self.wake.clear()
            with self.lock:
                needed = bool(self.held)
            if needed:
                self._reconcile()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=10)
            if self.thread.is_alive():
                raise RuntimeError('外部会话清理仍在等待确认，保留资源所有权')
        self._reconcile()
        with self.lock:
            if self.held or self.sessions.pending():
                raise RuntimeError('外部会话尚未确认关闭，保留持久清理记录及资源所有权')
