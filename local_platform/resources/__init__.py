"""Versioned task resource metadata; execution admission is deliberately separate."""
from .service import ResourceService
from .api import mount_resource_api

__all__ = ["ResourceService", "mount_resource_api"]
