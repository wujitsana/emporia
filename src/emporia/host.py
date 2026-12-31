"""The Hermes reads of `profile_paths`, for the runtime's copy of that file.

The functions are the ones of the plugin's `hermes_plugin/emporia/host.py`, word for word (a test keeps them equal): the
plugin's folder is installed alone, so it has its own. Imports cleanly with no Hermes installed.
"""

from __future__ import annotations


def current_secret_scope_home():
    """The home the current secret scope was built for."""
    try:
        from agent.secret_scope import current_secret_scope_home as held
    except ImportError:
        raise
    return held()


def hermes_home():
    """Hermes's profile home for this call (it follows a context-local override)."""
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        raise
    return get_hermes_home()


def mkdir_under_hermes_home():
    """Hermes's folder maker that refuses to bring back a deleted profile's home (the function itself)."""
    try:
        from hermes_constants import mkdir_under_hermes_home as guarded
    except ImportError:
        raise
    return guarded
