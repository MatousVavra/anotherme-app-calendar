"""Convenience SDK for AnotherMe applications.

Applications own their domain data and speak HTTP/MCP to Core; this package only wraps that
contract. It never imports Core and never reads provider credentials.
"""

from .app import create_app
from .config import Config, ConfigError
from .core_client import CoreClient, CoreError
from .db import AppDatabase, Migration, MigrationError
from .mcp import create_mcp, mount_mcp, tool

__all__ = [
    "AppDatabase",
    "Config",
    "ConfigError",
    "CoreClient",
    "CoreError",
    "Migration",
    "MigrationError",
    "create_app",
    "create_mcp",
    "mount_mcp",
    "tool",
]
