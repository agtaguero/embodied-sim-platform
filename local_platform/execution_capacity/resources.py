"""Portable, immutable resource quantities shared by local and remote executors."""
from dataclasses import asdict, dataclass
import hashlib
import json
import re

MAX_QUANTITY = 2**63 - 1
RESOURCE_FIELDS = ('cpu_slots', 'memory_mib', 'gpu_memory_mib', 'ephemeral_storage_mib')


def quantity(value, name, *, zero=False):
    if type(value) is not int or not (0 if zero else 1) <= value <= MAX_QUANTITY:
        raise ValueError(name + ' must be a ' + ('nonnegative' if zero else 'positive') + ' SQLite integer')
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@dataclass(frozen=True)
class Resources:
    cpu_slots: int
    memory_mib: int
    gpu_memory_mib: int
    ephemeral_storage_mib: int

    def __post_init__(self):
        for name in RESOURCE_FIELDS:
            quantity(getattr(self, name), name, zero=name == 'gpu_memory_mib')

    @property
    def gpu_count(self):
        return int(self.gpu_memory_mib > 0)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict) or set(value) != set(RESOURCE_FIELDS):
            raise ValueError('Resources must declare exactly CPU, RAM, VRAM and ephemeral storage')
        return cls(**value)


@dataclass(frozen=True)
class ResourceRequest:
    resources: Resources
    profile_id: str
    profile_sha256: str
    gpu_memory_policy: str = 'minimum'

    def __post_init__(self):
        if not isinstance(self.resources, Resources):
            raise ValueError('Resource request requires validated resource quantities')
        if not isinstance(self.profile_id, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', self.profile_id) is None:
            raise ValueError('Resource profile id must be a bounded identifier')
        if not isinstance(self.profile_sha256, str) or re.fullmatch(r'[a-f0-9]{64}', self.profile_sha256) is None:
            raise ValueError('Resource profile must carry its SHA-256 identity')
        if self.gpu_memory_policy not in {'minimum', 'whole_device'}:
            raise ValueError('GPU memory policy must be minimum or whole_device')
        if self.gpu_memory_policy == 'whole_device' and not self.resources.gpu_count:
            raise ValueError('Whole-device memory requires a GPU request')

    def to_dict(self):
        return {'resources': self.resources.to_dict(), 'profile_id': self.profile_id,
                'profile_sha256': self.profile_sha256, 'gpu_memory_policy': self.gpu_memory_policy}

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict) or set(value) != {'resources', 'profile_id', 'profile_sha256', 'gpu_memory_policy'}:
            raise ValueError('Invalid resource request schema')
        return cls(Resources.from_dict(value['resources']), value['profile_id'], value['profile_sha256'],
                   value['gpu_memory_policy'])
