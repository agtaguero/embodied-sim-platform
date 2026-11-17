"""One private policy process per session, owned by its independent supervisor."""
from __future__ import annotations

import argparse
import ctypes
import importlib
import os
from pathlib import Path
import signal
import sys
import threading
import time

from .protocol import read_private, write_private


def main():
    # Set before importing GPU/model libraries. SIGKILL also bounds orphaned
    # workers stuck inside native loading, which cannot handle Python signals.
    parent = os.getppid()
    if sys.platform != 'linux' or ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise RuntimeError('External worker requires Linux parent-death ownership')
    if os.getppid() != parent:
        raise RuntimeError('External supervisor exited during worker creation')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--ready-file', required=True, type=Path)
    args = parser.parse_args()
    config = read_private(args.config)
    if config['parent_pid'] != parent or os.getppid() != parent:
        raise RuntimeError('External worker parent identity differs from its supervisor')
    from concurrent.futures import ThreadPoolExecutor
    import grpc
    from local_platform.models.policy_runtime import PolicyCore, PolicyServiceV2, MAX_MESSAGE_BYTES
    from local_platform.rpc import policy_v2_pb2_grpc
    started = time.monotonic()
    request = config['request']
    module, name = config['adapter_factory'].split(':')
    adapter = getattr(importlib.import_module(module), name)(config['adapter_config'], request)
    core_config = {**request['budgets'], 'scope': request['scope'], 'binding': request['binding'],
                   'integration_plan': request['integration_plan'], 'token': config['token']}
    core = PolicyCore(core_config, adapter=adapter)
    if time.monotonic() - started > request['budgets']['startup_timeout_seconds']:
        raise TimeoutError('External worker startup budget exceeded')
    server = grpc.server(ThreadPoolExecutor(max_workers=16), options=[
        ('grpc.max_send_message_length', MAX_MESSAGE_BYTES), ('grpc.max_receive_message_length', MAX_MESSAGE_BYTES)])
    policy_v2_pb2_grpc.add_PolicyInferenceV2Servicer_to_server(PolicyServiceV2(core, request['integration_plan']), server)
    port = server.add_insecure_port('127.0.0.1:0')
    if not port:
        raise RuntimeError('Cannot bind external inference endpoint')
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    server.start()
    try:
        write_private(args.ready_file, {'session_id': config['session_id'], 'host_epoch': config['host_epoch'],
            'pid': os.getpid(), 'endpoint': f'127.0.0.1:{port}', 'protocol_version': '2.0.0',
            'manifest_sha256': adapter.manifest_sha256, 'weights_sha256': adapter.weights_sha256,
            'integration_plan_sha256': request['integration_plan']['sha256'], 'validation': core.validation,
            'startup_seconds': time.monotonic() - started})
        stopped.wait()
    finally:
        server.stop(0).wait(2)


if __name__ == '__main__':
    main()
