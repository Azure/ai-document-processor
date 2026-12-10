"""Authenticated deployment identity and dependency inventory."""
from importlib import metadata
import json
import os
import platform
import azure.functions as func

bp = func.Blueprint()
PACKAGES = ('openai', 'azure-functions', 'azure-functions-durable', 'azure-identity',
            'azure-cosmos', 'azure-storage-blob', 'cryptography', 'azure-core',
            'requests', 'urllib3', 'aiohttp')


def runtime_info():
    versions = {}
    for package in PACKAGES:
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    return {'build_commit': os.getenv('BUILD_COMMIT'), 'python': platform.python_version(),
            'packages': versions}


@bp.function_name(name='health')
@bp.route(route='health', methods=['GET'], auth_level=func.AuthLevel.FUNCTION)
def health(req: func.HttpRequest):
    info = runtime_info()
    status = 200 if info['build_commit'] and all(info['packages'].values()) else 503
    return func.HttpResponse(json.dumps(info), status_code=status, mimetype='application/json')
