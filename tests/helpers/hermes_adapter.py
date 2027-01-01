"""The plugin's platform under Hermes's own classes: `sdk_platform.Transport` inside Hermes's `ProcessingAdapter`, judged by
Hermes's own authorization, for a test that runs a script under Hermes's interpreter.

`harness()` is the top of such a script. It loads the plugin as the package `emporia_platform` and defines
`EmporiaAdapter(config)`: one adapter over one transport, with its link on `.link`. A notice goes in at `.link._dispatch`
and reaches `.handle_message`, which the script replaces to catch it. Who wrote it is `event.source.user_name`; the id
Hermes judges is `ADMITTED_ALIAS` for every admitted sender."""

from __future__ import annotations

import tempfile
from pathlib import Path

from tests.helpers import sdk_package

_built: list[Path] = []


def folder() -> Path:
    """The plugin folder as the release ships it."""
    if not _built:
        _built.append(sdk_package.build(Path(tempfile.mkdtemp(prefix="emporia-sdk-")) / "emporia"))
    return _built[0]


_SCRIPT = """
import asyncio, importlib.util, json, os, sys, time
from pathlib import Path
from types import SimpleNamespace
_d = Path(PLUGIN_FOLDER)
_spec = importlib.util.spec_from_file_location("emporia_platform", _d / "__init__.py", submodule_search_locations=[str(_d)])
mod = importlib.util.module_from_spec(_spec); sys.modules["emporia_platform"] = mod
_spec.loader.exec_module(mod)
from emporia_platform import sdk_entry, sdk_host, sdk_platform
from emporia_platform.relay_message import ADMITTED_ALIAS
from agent.secret_scope import current_secret_scope_home, get_secret
from hermes_constants import get_hermes_home
from gateway.authz_mixin import GatewayAuthorizationMixin
from gateway.config import Platform, PlatformConfig
from gateway.platform_registry import PlatformEntry, platform_registry
from gateway.platforms.plugin import ProcessingAdapter
os.environ[sdk_platform.ADMITTED_ENV] = ADMITTED_ALIAS


class _Gateway(GatewayAuthorizationMixin):
    config = None
    def __init__(self, a): self.a = a
    def _delivery_adapter_for(self, source): return self.a
    def _authorization_adapter(self, platform, profile): return self.a
    def _adapter_profile_for_source(self, source): return None
    def _pairing_store_for(self, source): return None


def _services():
    def secret(name, default=None):
        value = get_secret(name)
        return default if value is None else value
    return SimpleNamespace(profile_home=Path(current_secret_scope_home() or get_hermes_home()),
                           secrets=SimpleNamespace(get=secret, set=os.environ.__setitem__),
                           host_settings=SimpleNamespace(get=lambda name: None),
                           inventory=lambda: SimpleNamespace(tools=(), platforms=()))


class EmporiaAdapter(ProcessingAdapter):
    def __init__(self, config):
        services = _services()
        sdk_host.use(services, _d / "plugin.yaml")
        transport = sdk_platform.Transport(services, SimpleNamespace(extra=dict(config.extra or {})))
        super().__init__(config, Platform("emporia"), transport)
        self.link = transport.link
        self.set_authorization_check(self.passes_user)

        async def authorized(user_id, chat_type="dm", chat_id=None):
            return self._is_sender_authorized(user_id, chat_type, chat_id) is True
        transport._dispatch, transport._authorized = self.receive, authorized     # as `connect` hands them in

    def passes_user(self, user_id, chat_type="dm", chat_id=None):
        source = self.build_source(chat_id=chat_id or "c", chat_type=chat_type or "dm", user_id=user_id)
        return _Gateway(self)._is_user_authorized(source, allow_adapter_delegation=False)


platform_registry.register(PlatformEntry(
    name="emporia", label="Emporia", adapter_factory=EmporiaAdapter, check_fn=lambda: True,
    allowed_users_env=sdk_platform.ADMITTED_ENV))
"""


def harness() -> str:
    return _SCRIPT.replace("PLUGIN_FOLDER", repr(str(folder())))
