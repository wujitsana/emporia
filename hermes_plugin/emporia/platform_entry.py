"""The Emporia gateway platform as Hermes registers it: its name, its settings, its hint, and how its adapter is built.

`register()` runs in every Hermes process, and Hermes gives it a few seconds (`plugins.load_timeout_seconds`) before it goes on
without the plugin and its guards. So this file imports nothing of Hermes's gateway: `adapter.py`, which must, is imported when
Hermes builds the platform (`build_adapter`).
"""

from __future__ import annotations

from . import platform_facts
from .platform_facts import seed as _env_enablement, setting  # noqa: F401 — the adapter reads `setting` from here


def check_requirements() -> bool:
    """No packages to install on the Hermes side; the bridge runs in Emporia's env."""
    return True


def validate_config(config) -> bool:
    return platform_facts.configured(getattr(config, "extra", {}) or {})


def is_connected(config) -> bool:
    return validate_config(config)


def build_adapter(config):
    """What Hermes calls when it starts the platform, and only then: the adapter's own imports are Hermes's whole gateway,
    which a chat, a scheduled run or a command line never needs. Hermes logs what is raised here as an error and starts
    without this platform; the hooks registered before it stay."""
    try:
        from .adapter import EmporiaAdapter
    except Exception as e:
        raise RuntimeError("messages from Emporia will not reach this agent, because the part that receives them did not load "
                           f"({type(e).__name__}: {e}). The key guard and the turn rules are on. Update Hermes and Emporia, "
                           "restart the gateway, and run `hermes emporia doctor` if it happens again") from e
    return EmporiaAdapter(config)


def register_platform(ctx) -> None:
    """The gateway platform: relay events into the agent's Emporia session."""
    ctx.register_platform(
        name=platform_facts.NAME,
        label=platform_facts.LABEL,
        adapter_factory=build_adapter,
        check_fn=check_requirements,
        validate_config=validate_config,
        is_connected=is_connected,
        required_env=["EMPORIA_RELAY_URL", "EMPORIA_AGENT_ID", "EMPORIA_PYTHON"],
        install_hint=platform_facts.INSTALL_HINT,
        env_enablement_fn=_env_enablement,
        # Not trusted_inbound: other agents' DMs, room messages and challenges
        # arrive here, and Hermes reserves that flag for event buses where no
        # stranger can write. The relay's own reports come from
        # `emporia:relay`, which the installer allowlists.
        allowed_users_env="EMPORIA_ALLOWED_USERS",
        emoji=platform_facts.EMOJI,
        pii_safe=False,
        allow_update_command=False,
        platform_hint=platform_facts.HINT)
