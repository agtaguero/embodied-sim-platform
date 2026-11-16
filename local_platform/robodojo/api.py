from local_platform.protocol_plans.execution_api import mount_native_execution_api
from .models import ExecutionCreate, RunBudget


def mount_robodojo_execution_api(app, service):
    return mount_native_execution_api(app, service, namespace="robodojo",
                                      create_schema=ExecutionCreate, budget_schema=RunBudget)
