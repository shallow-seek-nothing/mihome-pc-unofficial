"""Data-provider adapters (split out of web/server.py for the plugin era)."""
from .base import Provider
from .cloud import CloudProvider
from .demo import DemoProvider
from .view import ProviderView

__all__ = ["Provider", "DemoProvider", "CloudProvider", "ProviderView"]
