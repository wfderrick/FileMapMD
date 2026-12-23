"""Read FileMap settings, falling back to legacy Sitefile environment names."""
from __future__ import annotations

import os


PREFIXES = ("FILEMAP_", "SITEFILE_")


def setting(name, default=None):
    """Return FILEMAP_<name> when present, otherwise SITEFILE_<name>, otherwise default.

    An empty string is a real value so tests can disable PostgreSQL with
    SITEFILE_POSTGRES_DSN="" or FILEMAP_POSTGRES_DSN="".
    """
    filemap = os.environ.get("FILEMAP_" + name)
    if filemap is not None:
        return filemap
    sitefile = os.environ.get("SITEFILE_" + name)
    if sitefile is not None:
        return sitefile
    return default


def pop_setting(env, name, default=None):
    """Remove both names from a copied environment and return the preferred value."""
    filemap = env.pop("FILEMAP_" + name, None)
    sitefile = env.pop("SITEFILE_" + name, None)
    if filemap is not None:
        return filemap
    if sitefile is not None:
        return sitefile
    return default


def is_app_env(key):
    upper = key.upper()
    return upper.startswith(PREFIXES)
