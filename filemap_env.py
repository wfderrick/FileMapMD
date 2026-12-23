"""Read FileMapMD settings, falling back to FileMap and Sitefile environment names."""
from __future__ import annotations

import os


PREFIXES = ("FILEMAPMD_", "FILEMAP_", "SITEFILE_")


def setting(name, default=None):
    """Return FILEMAPMD_<name>, then FILEMAP_<name>, then SITEFILE_<name>, otherwise default.

    An empty string is a real value so tests can disable PostgreSQL with
    SITEFILE_POSTGRES_DSN="", FILEMAP_POSTGRES_DSN="", or FILEMAPMD_POSTGRES_DSN="".
    """
    for prefix in PREFIXES:
        value = os.environ.get(prefix + name)
        if value is not None:
            return value
    return default


def pop_setting(env, name, default=None):
    """Remove all branded names from a copied environment and return the preferred value."""
    values = [env.pop(prefix + name, None) for prefix in PREFIXES]
    for value in values:
        if value is not None:
            return value
    return default


def is_app_env(key):
    upper = key.upper()
    return upper.startswith(PREFIXES)
