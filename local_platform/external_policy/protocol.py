"""Bounded deployment transport, separate from immutable model identity."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

MAX_JSON_BYTES = 1024 * 1024
TERMINAL = frozenset({'CLOSED', 'EXPIRED', 'FAILED'})
BUDGETS = {
    'max_contexts': (1, 1), 'max_episodes': (10000, 100000),
    'max_episode_commands': (100000, 100000), 'max_prediction_compute_ms': (300000, 300000),
    'rpc_wait_timeout_ms': (5000, 60000), 'recovery_deadline_ms': (600000, 600000),
    'startup_timeout_seconds': (1800, 1800),
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def clone(value):
    return json.loads(canonical(value))


def endpoint_parts(endpoint):
    """Numeric loopback only; localhost is pinned to IPv4, never DNS/proxy routed."""
    if not isinstance(endpoint, str) or any(c.isspace() or ord(c) < 32 for c in endpoint):
        raise ValueError('Invalid external policy control endpoint')
    try:
        parsed = urlsplit(endpoint)
        host = parsed.hostname
        address = ipaddress.ip_address('127.0.0.1' if host == 'localhost' else host)
        if (parsed.scheme != 'http' or not address.is_loopback or not parsed.port
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or '\\' in endpoint or '%' in (host or '')):
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise ValueError('External policy control requires loopback HTTP and an explicit port') from exc
    return str(address), parsed.port, parsed.path.rstrip('/')


def auth_token(auth_env):
    if not isinstance(auth_env, str) or not re.fullmatch(r'[A-Z_][A-Z0-9_]{0,127}', auth_env):
        raise ValueError('External control authentication requires an environment variable reference')
    value = os.environ.get(auth_env, '')
    if len(value) < 16 or len(value) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError('External control authentication environment variable is missing or invalid')
    return value


def session_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,96}', value):
        raise ValueError('Invalid external session identifier')
    return value


def private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError('External policy state directory must be private (0700)')
    return path


def write_private(path, value):
    path = Path(path)
    payload = canonical(value).encode()
    if len(payload) > MAX_JSON_BYTES:
        raise ValueError('Private session metadata exceeds size limit')
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_private(path):
    path = Path(path)
    if path.is_symlink() or path.stat().st_mode & 0o077 or path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError('External policy configuration must be a bounded private regular file')
    with path.open() as stream:
        return json.load(stream)


def checked_request(raw, descriptor):
    from local_platform.integration.external_bindings import validate_descriptor, descriptor_digest
    from local_platform.integration import validate_binding
    value = clone(raw)
    if set(value) != {'model_version', 'scope', 'binding', 'integration_plan', 'budgets', 'lease_seconds'}:
        raise ValueError('Session request fields differ from the external session contract')
    version = value['model_version']
    if not isinstance(version, dict) or set(version) != {'id', 'content_sha256', 'descriptor'}:
        raise ValueError('Session requires an exact immutable model version')
    normalized = validate_descriptor(version['descriptor'])
    if normalized != descriptor or version['descriptor'] != normalized or version['content_sha256'] != descriptor_digest(normalized):
        raise ValueError('External service model descriptor differs from the frozen version')
    if not isinstance(version['id'], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,95}', version['id']):
        raise ValueError('Invalid immutable model version identifier')
    plan = validate_binding(value['integration_plan'], require_current=True)
    if (plan.get('schema_version') != 'physical-policy-binding.v1' or plan['model_id'] != version['id']
            or plan.get('model_descriptor') != descriptor or plan['model_descriptor_sha256'] != version['content_sha256']):
        raise ValueError('External session integration plan differs from its model version')
    scope, binding = value['scope'], value['binding']
    scope_fields = {'project_id', 'run_id', 'attempt_id', 'shard_id', 'policy_epoch'}
    binding_fields = {'model_id', 'model_manifest_sha256', 'policy_runtime_release_id',
                      'policy_adapter_release_id', 'io_profile_id', 'execution_profile_id'}
    for item, fields in ((scope, scope_fields), (binding, binding_fields)):
        if not isinstance(item, dict) or set(item) != fields or any(not isinstance(x, str) or not 1 <= len(x) <= 128 for x in item.values()):
            raise ValueError('External session scope/binding fields are invalid')
    if (binding['model_id'] != version['id'] or binding['model_manifest_sha256'] != version['content_sha256']
            or binding['io_profile_id'] != descriptor['input_profile']):
        raise ValueError('External session wire binding differs from its model version')
    budgets = value['budgets']
    if not isinstance(budgets, dict) or set(budgets) != set(BUDGETS):
        raise ValueError('External session budgets must be explicit')
    for name, (_, maximum) in BUDGETS.items():
        if type(budgets[name]) is not int or not 1 <= budgets[name] <= maximum:
            raise ValueError('External session budget is invalid: ' + name)
    if type(value['lease_seconds']) is not int or not 1 <= value['lease_seconds'] <= 120:
        raise ValueError('External session lease must be 1..120 seconds')
    return value


def session_request(config):
    return {'model_version': clone(config['model_version']), 'scope': clone(config['scope']),
            'binding': clone(config['binding']), 'integration_plan': clone(config['integration_plan']),
            'budgets': {key: config.get(key, default) for key, (default, _) in BUDGETS.items()},
            'lease_seconds': config.get('lease_seconds', 30)}
