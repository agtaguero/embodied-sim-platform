"""Service declaration discovery and observable, cancellable IO admission jobs."""
from fastapi import HTTPException, Query
from pydantic import Field

from ..model_registry.models import DeploymentCreate, Descriptor, StrictModel


class Discover(StrictModel):
    endpoint_url: str = Field(min_length=1, max_length=2048)
    auth_env_var: str = Field(pattern=r'^[A-Z_][A-Z0-9_]{0,127}$')


def mount_external_models_api(app, validations):
    @app.post('/api/external-model-services/describe')
    def describe(request: Discover):
        from ..external_policy import ExternalControlClient
        from ..integration.external_bindings import descriptor_digest
        try:
            checked = DeploymentCreate(endpoint_url=request.endpoint_url, auth_env_var=request.auth_env_var, expected_revision=0)
            descriptor = Descriptor.model_validate(ExternalControlClient(checked.endpoint_url, checked.auth_env_var).describe_model()).model_dump(exclude_none=True)
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, '无法读取推理服务声明：' + str(exc)[:500]) from exc
        return {'descriptor': descriptor, 'content_sha256': descriptor_digest(descriptor), 'readiness': 'DECLARED',
                'weights_attestation': 'provider_declared', 'protocol_io_checked': False}

    @app.get('/api/external-model-validations')
    def jobs(version_id: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
        return validations.list(version_id=version_id, page=page, page_size=page_size)

    @app.get('/api/external-model-validations/{identifier}')
    def job(identifier: str):
        return validations.get(identifier)

    @app.post('/api/external-model-validations/{identifier}/cancel')
    def cancel(identifier: str):
        return validations.cancel(identifier)
