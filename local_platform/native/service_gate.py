"""Share a service directory owner across concurrent requests in one instance."""
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import threading

from fastapi import HTTPException


class ConcurrentServiceGate:
    """Other instances and surviving children block recovery, not sibling jobs."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.handle = None
        self.users = 0
        self.current = ContextVar('service_gate_' + str(id(self)), default=None)

    @property
    def descriptor(self):
        return self.current.get()

    @contextmanager
    def claim(self, capacity, recover):
        if capacity is None:
            raise RuntimeError('Native service requires the application resource pool')
        if getattr(capacity, "public_admission", False) is True:
            capacity.check_writable()
            yield None
            return
        capacity.assert_owner()
        if self.current.get() is not None:
            raise HTTPException(409, '同一请求不能嵌套原生作业')
        token = None
        with self.lock:
            if not self.users:
                handle = self.path.open('a')
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    handle.close()
                    raise HTTPException(409, '其他服务实例或尚未回收的子进程仍持有原生作业目录') from exc
                self.handle = handle
                token = self.current.set(handle.fileno())
                try:
                    recover()
                except BaseException:
                    self.current.reset(token)
                    self.handle.close()
                    self.handle = None
                    raise
            self.users += 1
            if token is None:
                token = self.current.set(self.handle.fileno())
        try:
            yield self.current.get()
        finally:
            self.current.reset(token)
            with self.lock:
                self.users -= 1
                if not self.users:
                    # Do not LOCK_UN: children retain this open description.
                    self.handle.close()
                    self.handle = None
