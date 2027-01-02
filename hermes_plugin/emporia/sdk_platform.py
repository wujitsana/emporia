"""The Emporia platform as `hermes_sdk` takes it: the declaration, and the transport that is `relay_link.RelayLink`'s host.

The transport alone decides who gets in (`admission`, in the link) and dispatches no other sender. Hermes's allowlist
sees one id for all of them, `ADMITTED_ALIAS`, in a variable of the plugin's own; the hooks put the real sender back
(`wake_scope.sender_of`). Every message is conversation only: no gateway command, no media.

Where Hermes refuses a sender it calls nothing back, so the transport asks (`authorized`) before each message, and a
refusal lets the notice go and frees its chat. A dispatch that raises does the same. A message Hermes drops later without
beginning on it is not reported by the SDK at all: its chat is freed by the link's own bound.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

from hermes_sdk import platform as sdk

from . import _common, env_names, platform_facts, wake_scope
from .bridge_env import profile_values
from .relay_link import RelayLink
from .relay_message import ADMITTED_ALIAS, notice_of

logger = logging.getLogger(__name__)

#: The allowlist Hermes reads for this platform under the SDK: the transport keeps it at the alias alone. Its name ends
#: as the key guard's person-only settings do.
ADMITTED_ENV = "EMPORIA_ADMITTED_ALLOWED_USERS"


def _profile_home(services: Any) -> str:
    """The serving profile's home; "" for a root Emporia is not set up in, which no bridge is started for."""
    home = str(services.profile_home)
    return home if _common.profile_paths.writable_root_ok(home) else ""


class Transport:
    """A `PlatformAdapter` (with the two processing calls) around one `RelayLink`, and that link's host."""

    def __init__(self, services: Any, settings: Any) -> None:
        extra = dict(settings.extra)
        read = platform_facts.setting
        self.services = services
        self._dispatch = self._authorized = self._failure = None
        self.link = RelayLink(
            self,
            relay_url=read(extra, "EMPORIA_RELAY_URL", "relay_url"),
            agent_id=read(extra, "EMPORIA_AGENT_ID", "agent_id"),
            python=read(extra, "EMPORIA_PYTHON", "python"),
            profile_id=read(extra, "EMPORIA_PROFILE_ID", "profile_id"),
            dotenv=read(extra, "EMPORIA_DOTENV", "dotenv"),
            profile_values=profile_values(set(_common.host.current_secret_scope() or ()), _common.host.get_secret),
            profile_home=_profile_home(services),
            thread_limit=read(extra, "EMPORIA_THREAD_LIMIT", "thread_limit"),
            wake=read(extra, "EMPORIA_WAKE", "wake"),
            allowed_users=read(extra, "EMPORIA_ALLOWED_USERS", "allowed_users"),
            one_per_chat=True, alias_senders=True)

    # -- the platform adapter --
    async def connect(self, dispatch, *, report_failure, is_reconnect, authorized) -> bool:
        self._dispatch, self._authorized, self._failure = dispatch, authorized, None
        # the bridge would sign in without that key; a wallet key it never uses is only said
        if unread := env_names.unlisted_links(_common.host.get_secret, env_names.SIGN_IN):
            self._dispatch = None
            await report_failure(" ".join(unread), retryable=False)
            return False
        for line in env_names.unlisted_links(_common.host.get_secret):
            logger.warning("%s", line)
        try:
            self._keep_allowlist()
        except Exception as e:  # noqa: BLE001 — a managed install may refuse the write; said, never worked around
            self._dispatch = None
            await report_failure(f"Set {ADMITTED_ENV}={ADMITTED_ALIAS} in this profile's .env: Hermes would not let "
                                 f"Emporia write it ({type(e).__name__})", retryable=False)
            return False
        connected = await self.link.connect(is_reconnect=is_reconnect)
        if not connected:
            self._dispatch = None
            if self._failure is not None:
                await report_failure(self._failure[0], retryable=self._failure[1])
        return connected

    def _keep_allowlist(self) -> None:
        if _common.setting("EMPORIA_ADMITTED_ALLOWED_USERS") != ADMITTED_ALIAS:
            self.services.secrets.set(ADMITTED_ENV, ADMITTED_ALIAS)

    async def disconnect(self) -> None:
        # Hermes has closed `dispatch` by now: what is still in the pipe stays unread at the relay.
        self._dispatch = None
        await self.link.disconnect()

    async def send(self, message: Any) -> Any:
        sent = await self.link.send(message)
        return sdk.Receipt(sent.success, message_id=sent.message_id)

    async def get_chat_info(self, chat_id: str) -> Any:
        chat = await self.link.chat_info(chat_id)
        return sdk.ChatInfo(chat.name, chat.kind)

    async def processing_started(self, chat_id: str, message_id: str | None) -> None:
        await self.link.processing_started(chat_id, str(message_id or ""))

    async def processing_finished(self, chat_id: str, message_id: str | None, outcome: str) -> None:
        await self.link.processing_finished(chat_id, str(message_id or ""), outcome)

    # -- the link's host --
    def ready(self) -> bool:
        return self._dispatch is not None

    def prepare(self, message: Any) -> Any:
        return sdk.Inbound(message.chat_id, message.sender, message.text, message_id=message.message_id,
                           chat_name=message.chat_name, allow_gateway_control=False)

    async def dispatch(self, event: Any) -> None:
        dispatch, authorized = self._dispatch, self._authorized
        if dispatch is None or not await authorized(event.user_id, "dm", event.chat_id):
            raise RuntimeError(f"Hermes does not take a message from {event.user_id} now (is {ADMITTED_ENV} set to it?)")
        # Who wrote it, for Hermes to show and for what tells people apart (a memory kept per person, a burst of messages).
        # The id it judges stays the alias. The second id is marked as Emporia's: an agent picks its own name, and a bare one
        # could be the id of a person on another platform.
        name = wake_scope.sender_of(event.chat_id, notice_of(event.message_id or "")) or None
        await dispatch(dataclasses.replace(event, user_name=name, user_id_alt=name and f"emporia:{name}"))

    def claim(self, identity: str, label: str) -> bool:
        return True                 # Hermes holds one connection per `credential`

    def release(self) -> None:
        return None

    def report_connected(self) -> None:
        return None                 # `connect` returning True says it

    def report_disconnected(self) -> None:
        return None

    def report_failure(self, code: str, reason: str, *, retryable: bool) -> None:
        self._failure = (reason, retryable)


def _credential(services: Any, settings: Any) -> str | None:
    """The relay identity a connection signs in as: Hermes lets one profile at a time connect with it."""
    extra = dict(settings.extra)
    url = platform_facts.setting(extra, "EMPORIA_RELAY_URL", "relay_url")
    agent = platform_facts.setting(extra, "EMPORIA_AGENT_ID", "agent_id")
    return f"{url}:{agent}" if url and agent else None


def declaration() -> Any:
    return sdk.Platform(
        name=platform_facts.NAME,
        label=platform_facts.LABEL,
        available=lambda: True,
        create=lambda services, settings: Transport(services, settings),
        configured=lambda services, settings: platform_facts.configured(dict(settings.extra)),
        seed=lambda services: platform_facts.seed() or {},
        credential=_credential,
        allowed_users_env=ADMITTED_ENV,
        required_env=tuple(env for env, _key in platform_facts.REQUIRED),
        install_hint=platform_facts.INSTALL_HINT,
        traits=sdk.PlatformTraits(platform_hint=platform_facts.HINT, emoji=platform_facts.EMOJI, pii_safe=False))
