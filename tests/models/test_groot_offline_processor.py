"""Offline processor resolution preserves native configuration and scope."""
from types import SimpleNamespace

import pytest

from local_platform.vla.groot17 import COSMOS_REPOSITORY, _local_cosmos_processor


def test_native_processor_receives_only_fixed_local_path_and_original_options(tmp_path):
    calls = []
    result = object()

    def native(name, options):
        calls.append((name, options))
        return result

    processing = SimpleNamespace(build_processor=native)
    options = {"trust_remote_code": True, "local_files_only": False}
    with _local_cosmos_processor(processing, tmp_path):
        assert processing.build_processor(COSMOS_REPOSITORY, options) is result
    assert calls == [(str(tmp_path), {"trust_remote_code": True, "local_files_only": True})]
    assert options["local_files_only"] is False
    assert processing.build_processor is native


def test_unknown_processor_is_rejected_and_native_factory_restored(tmp_path):
    def native(*args):
        pytest.fail("An unregistered processor must never be loaded")

    processing = SimpleNamespace(build_processor=native)
    with pytest.raises(ValueError, match="unregistered"):
        with _local_cosmos_processor(processing, tmp_path):
            processing.build_processor("other/model", {})
    assert processing.build_processor is native


def test_native_failure_restores_factory(tmp_path):
    def native(*args):
        raise RuntimeError("native loading failed")

    processing = SimpleNamespace(build_processor=native)
    with pytest.raises(RuntimeError, match="native loading failed"):
        with _local_cosmos_processor(processing, tmp_path):
            processing.build_processor(COSMOS_REPOSITORY, {})
    assert processing.build_processor is native
