"""Single-controller, cross-node execution using real Kubernetes Jobs.

Native worker environments import this package without controller dependencies.
Public controller conveniences are resolved only when explicitly requested.
"""
from importlib import import_module

_EXPORTS = {"AttemptStore": "store", "ClusterConfiguration": "configuration",
            "ClusterExecutor": "executor", "ClusterProfile": "configuration", "GPUClass": "configuration",
            "KubernetesClient": "kubernetes", "Volume": "configuration"}


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    return getattr(import_module("." + _EXPORTS[name], __name__), name)

__all__ = ["AttemptStore", "ClusterConfiguration", "ClusterExecutor", "ClusterProfile",
           "GPUClass", "KubernetesClient", "Volume"]
