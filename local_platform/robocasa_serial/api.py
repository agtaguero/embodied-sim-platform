from local_platform.models.cluster_qualification import serial_model_options
from local_platform.protocol_plans.execution_api import mount_native_execution_api
from .models import ExecutionCreate, RunBudget


def mount_robocasa_serial_api(app, service):
    return mount_native_execution_api(app, service, namespace='robocasa-serial',
                                      create_schema=ExecutionCreate, budget_schema=RunBudget,
                                      model_catalog=serial_model_options)
