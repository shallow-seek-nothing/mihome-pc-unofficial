"""CloudProvider facade composed from capability mixins.

The class keeps the historical name and full method surface while the code now
lives in focused modules under ``mihome_pc.providers``.
"""
from .base import Provider
from .cloud_base import CloudBaseMixin
from .cloud_devices import CloudDevicesMixin
from .cloud_homes import CloudHomesMixin
from .cloud_messages import CloudMessagesMixin
from .cloud_scenes import CloudScenesMixin


class CloudProvider(CloudDevicesMixin, CloudHomesMixin, CloudScenesMixin,
                    CloudMessagesMixin, CloudBaseMixin, Provider):
    """Real devices: credentials from disk, specs cached per urn."""
