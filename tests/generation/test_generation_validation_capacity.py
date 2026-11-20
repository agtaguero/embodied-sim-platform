"""Offline capture validation uses the same admission and ownership lifecycle."""
import importlib
import sys

import pytest


@pytest.mark.parametrize('name', ['validate_data_capture','validate_native_capture'])
def test_capture_validation_starts_pool_before_service_and_closes_after_failure(name,tmp_path,monkeypatch):
    module=importlib.import_module('scripts.validation.'+name)
    from scripts.validation.validate_generation_capability import ValidationManager
    from local_platform.execution_capacity import ExecutionCapacity
    managers=[]
    def manager(directory):
        value=ValidationManager(directory,capacity=ExecutionCapacity(directory,cpu_slots=2))
        managers.append(value)
        return value
    monkeypatch.setattr(module,'ValidationManager',manager)
    recipe={'id':'fixture','task_id':'PushCube-v1','available':True,'dependencies_available':True,
            'capture_backend':'portable','identity_sha256':'fixture','execution':{'code_sha256':'fixture'}}
    catalog_name = 'task_catalog' if name == 'validate_native_capture' else 'capture_catalog'
    monkeypatch.setattr(module,catalog_name,lambda *args,**kwargs:{'items':[recipe]})
    if name=='validate_native_capture':
        monkeypatch.setattr(module,'get_catalog',lambda *args,**kwargs:{'items':[]})
    def fail_before_native_execution(*args,**kwargs):
        managers[0].compute_lock.assert_owner()
        assert managers[0].compute_lock.snapshot()['active_count']==0
        raise RuntimeError('synthetic client failure')
    monkeypatch.setattr(module,'TestClient',fail_before_native_execution)
    args=[name,'--data-dir',str(tmp_path/'data'),'--report',str(tmp_path/'report.json')]
    if name=='validate_native_capture':
        args+=['--task','PushCube-v1']
    monkeypatch.setattr(sys,'argv',args)
    with pytest.raises(RuntimeError,match='synthetic client failure'):
        module.main()
    assert len(managers)==1 and managers[0].compute_lock._closed
    assert (tmp_path/'report.json').is_file()
