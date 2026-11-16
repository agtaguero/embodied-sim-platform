"""Process-local, bounded display caches; never evidence for execution admission."""
from collections import OrderedDict
from contextlib import nullcontext
import threading


def file_stamp(path):
    value = path.stat()
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


class ReadCache:
    def __init__(self, *, max_entries=32, max_bytes=128 * 1024**2, weight=lambda value: 1, max_loaders=2):
        if max_loaders is not None and (type(max_loaders) is not int or max_loaders < 1):
            raise ValueError('max_loaders must be a positive integer or None')
        self.max_entries, self.max_bytes, self.weight = max_entries, max_bytes, weight
        self.lock = threading.Lock()
        self.values, self.pending = OrderedDict(), {}
        self.bytes = 0
        self.loaders = nullcontext() if max_loaders is None else threading.BoundedSemaphore(max_loaders)

    def get(self, key, load):
        while True:
            with self.lock:
                if key in self.values:
                    value, size = self.values.pop(key)
                    self.values[key] = (value, size)
                    return value
                event = self.pending.get(key)
                if event is None:
                    event = self.pending[key] = threading.Event()
                    break
            event.wait()
        try:
            # Heavy IO/decode runs without a shared service/cache lock. Limit
            # cold concurrent decodes unless the caller owns resource admission.
            with self.loaders:
                value = load()
            size = self.weight(value)
            with self.lock:
                if size <= self.max_bytes:
                    self.values[key] = (value, size)
                    self.bytes += size
                    while len(self.values) > self.max_entries or self.bytes > self.max_bytes:
                        _, (_, removed) = self.values.popitem(last=False)
                        self.bytes -= removed
            return value
        finally:
            with self.lock:
                self.pending.pop(key).set()
