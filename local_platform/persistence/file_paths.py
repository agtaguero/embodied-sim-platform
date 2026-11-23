"""The business file roots retained by migration and object-backed domain readers."""

FILE_ROOTS = (
    "runs",
    "datasets",
    "models",
    "protocol-executions",
    "comparison-reports",
    "resources/blobs",
    "resource-execution",
    "asset-inspections",
    "scene-compositions",
    "composed-tasks",
    "resource-evaluation-inputs",
    "model-generation",
    "generation/outputs",
    "generation/native-validations",
    "generation/native-validation-records",
    "generation/exports",
    "data-asset-compositions",
    "official-acquisitions",
    "cluster-model-qualifications",
    "cluster-external-models",
    "capture",
)


def private_file(name):
    name = name.lower()
    return (
        any(
            word in name
            for word in ("credential", "bearer-token", "auth-token", "access-token", "auth_token", "worker-token")
        )
        or name in {"token", "secret", ".env", "process-registry.json", "processes.json"}
        or name.endswith(("-private.json", "_private.json", ".key", ".pem", ".lock", ".pid"))
    )
