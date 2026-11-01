"""Independent metadata registration for original and derived data assets.

Registration does not download, inspect, replay, or modify generation datasets.
"""

from .api import mount_data_assets_api
from .service import DataAssetService

__all__ = ["DataAssetService", "mount_data_assets_api"]
