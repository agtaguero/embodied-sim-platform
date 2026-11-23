"""Image-local recipe inspection; display never grants execution admission."""


def image_runtimes(context):
    import json
    from pathlib import Path
    from local_platform.cluster_execution.pod import image_python

    bindings = Path(context.runtime_root) / "config/kubernetes/runtime-bindings.json"
    if not bindings.exists():
        return {}
    values = json.loads(bindings.read_bytes())
    if set(values) != {"runtimes"} or not isinstance(values["runtimes"],dict):
        raise ValueError("Invalid image runtime bindings")
    for options in values["runtimes"].values():
        if set(options) != {"python"}:
            raise ValueError("Invalid image interpreter binding")
        image_python(options["python"],context)
    return values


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
    catalog = get_catalog(image_runtimes(context), refresh=True, recipe_ids=identifiers, data_root=context.output)
    context.check()
    return {'status': 'succeeded', 'cleanup_complete': True, 'catalog': catalog,
            'worker_code_sha256': code_identity(),
            'cluster': {key: context.envelope[key] for key in ('image_digest', 'profile_sha256')}}
