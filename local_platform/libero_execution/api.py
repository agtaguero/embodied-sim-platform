from local_platform.protocol_plans.execution_api import mount_native_execution_api
from .models import ExecutionCreate, RunBudget
from .versions import model_versions


def mount_libero_execution_api(app, service):
    return mount_native_execution_api(app, service, namespace='libero',
                                      create_schema=ExecutionCreate, budget_schema=RunBudget, model_catalog=model_versions)
