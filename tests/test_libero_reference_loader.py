"""Source drift must fail before importing the simulator or training stack."""
import hashlib
import sys
from types import ModuleType

import pytest

from local_platform.protocol_execution import reference


def test_source_drift_rejected_before_import(tmp_path, monkeypatch):
    path = tmp_path / 'metric.py'
    path.write_text("raise AssertionError('must not import')\n")
    monkeypatch.setattr(reference, 'REFERENCE_SOURCE_FILES', {'metric.py': '0' * 64})
    with pytest.raises(ValueError, match='evaluator input changed'):
        reference.load_metric(tmp_path)


def test_foreign_module_rejected_before_import(tmp_path, monkeypatch):
    path = tmp_path / 'metric.py'; path.write_bytes(b'fixture')
    monkeypatch.setattr(reference, 'REFERENCE_SOURCE_FILES', {'metric.py': hashlib.sha256(b'fixture').hexdigest()})
    foreign = ModuleType('libero.foreign'); foreign.__file__ = '/another-source/foreign.py'
    monkeypatch.setitem(sys.modules, foreign.__name__, foreign)
    with pytest.raises(ValueError, match='another source'):
        reference.load_metric(tmp_path)
