"""Image-local recipe inspection; display never grants execution admission."""


def generation_catalog(invocation, context):
    from local_platform.generation.catalog import get_catalog
    from local_platform.generation.worker import code_identity
    identifiers = invocation.get('recipe_ids')
    if (set(invocation) != {'recipe_ids'} or not isinstance(identifiers, list)
            or not 1 <= len(identifiers) <= 4096
            or any(not isinstance(value, str) or not value for value in identifiers)
            or len(set(identifiers)) != len(identifiers)):
        raise ValueError('Catalog inspection requires a bounded set of declared recipes')
    context.check()
    catalog = get_catalog({}, refresh=True, recipe_ids=identifiers, data_root=context.output)
    context.check()
    return {'status': 'succeeded', 'cleanup_complete': True, 'catalog': catalog,
            'worker_code_sha256': code_identity(),
            'cluster': {key: context.envelope[key] for key in ('image_digest', 'profile_sha256')}}
