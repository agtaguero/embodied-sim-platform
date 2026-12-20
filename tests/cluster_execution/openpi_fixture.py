"""Source-only OpenPI workspace, without any executable build dependency."""

from scripts.dev.openpi_workspace import CLIENT_PROJECT


def openpi_files():
    backend = b'[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
    root = b"""
        [project]
        name = "openpi"
        version = "0.1.0"
        requires-python = ">=3.11"
        dependencies = ["openpi-client"]
        readme = "README.md"
        license = {file = "LICENSE"}
        [tool.uv.workspace]
        members = ["packages/*"]
        [tool.uv.sources]
        openpi-client = {workspace = true}
    """
    client = b"""
        [project]
        name = "openpi-client"
        version = "0.1.0"
        requires-python = ">=3.7"
        dependencies = ["numpy>=1.22.4,<2.0.0"]
    """
    files = {"pyproject.toml": root + backend, CLIENT_PROJECT: client + backend,
             "README.md": b"readme", "LICENSE": b"license", "uv.lock": b"locked"}
    packages = {name: {"source": {"editable": path}} for name, path in
                (("openpi", "."), ("openpi-client", "packages/openpi-client"))}
    versions = {"openpi": "0.1.0", "openpi-client": "0.1.0", "numpy": "1.26.4"}
    registered = {"src/openpi/__init__.py", "packages/openpi-client/src/openpi_client/__init__.py"}
    return files, packages, versions, registered
