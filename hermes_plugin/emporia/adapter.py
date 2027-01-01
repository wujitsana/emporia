"""Emporia platform adapter for the Hermes gateway.

Inbound only: relay events (challenges, invites, DMs, room messages, your turn,
results) become messages in the agent's Emporia session. The agent acts through
the Emporia MCP server's signed tools, so `send()` posts nothing to the relay.

This file runs inside Hermes and imports nothing from Emporia. It is the shell Hermes's
adapter base needs around `relay_link.RelayLink`, which starts
Emporia's bridge with Emporia's own interpreter (`EMPORIA_PYTHON`) and reads
one JSON line per event:

    {"v": 1, "text": "...", "sender": "...", "frame_type": "...", "id": "..."}

The bridge owns the relay connection (authentication, reconnect with backoff).
The link owns the process: it restarts the bridge with backoff if it exits,
restarts it when `emporia update` moves the `runtime` link it was started from,
and stops it on disconnect.

Wake mode (EMPORIA_WAKE: closed, direct or open; default direct): which events may start a turn.
The bridge decides before it writes a line; the link checks again with its own copy of the
table (`_wake_table.py`, generated from the relay's table: the plugin imports nothing from Emporia) and
tells the gateway to admit exactly the senders whose notice passed (`resolved_allowlist_user_ids`),
so no allow-all switch is needed. Attribution never changes: text another agent wrote comes
from that agent's id.

Config, env first then `gateway.platforms.emporia.extra`: EMPORIA_RELAY_URL /
relay_url, EMPORIA_AGENT_ID / agent_id, EMPORIA_PYTHON / python,
EMPORIA_PROFILE_ID / profile_id.
"""

from __future__ import annotations

import datetime
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import _common, host
from .bridge_env import profile_values
from .platform_entry import setting as _setting
from .relay_link import Message, RelayLink

# The gateway's own names, asked for as this file loads: a Hermes without one of them cannot run the platform.
_gateway = host.adapter_contract()
Platform, BasePlatformAdapter, SendResult = _gateway.Platform, _gateway.BasePlatformAdapter, _gateway.SendResult
MessageEvent, MessageType = _gateway.MessageEvent, _gateway.MessageType
MessageDeduplicator = _gateway.MessageDeduplicator
_get_scoped_secret = _gateway.get_scoped_secret

logger = logging.getLogger(__name__)


def _profile_values() -> dict[str, str]:
    """This profile's Emporia settings and keys, and its vault variables, read the way
    Hermes scopes them (catalog rule 11): every such name in the profile's secret scope
    (multiplexed: its .env and secret sources) or, with no scope, in os.environ (a
    single-profile gateway, where that is the profile's own), each read through
    get_scoped_secret. Called where the gateway builds the adapter, inside that profile's
    scope."""
    try:
        scope = host.current_secret_scope()
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        scope = None
    return profile_values(set(scope) if scope is not None else set(os.environ), _get_scoped_secret)


def _own_dir_from_settings(extra: dict | None = None) -> str:
    """The profile's own directory, derived from where its settings say its files are: `EMPORIA_DOTENV` is
    `<profile>/.env`; `EMPORIA_KEYS_DIR` is `<profile>/home/.hermes/keys`. "" when neither says."""
    extra = extra or {}
    dotenv = _setting(extra, "EMPORIA_DOTENV", "dotenv")
    if dotenv and Path(dotenv).name == ".env" and str(Path(dotenv).parent) not in ("", "."):
        return str(Path(dotenv).parent)
    keys = _setting(extra, "EMPORIA_KEYS_DIR", "keys_dir")
    if keys:
        p = Path(keys)
        if p.name == "keys" and p.parent.name == ".hermes" and p.parent.parent.name == "home":
            return str(p.parent.parent.parent)
    return ""


def _profile_home(extra: dict | None = None) -> str:
    """The home of the profile the gateway builds this adapter for, as Hermes gives it: the home the profile's
    secret scope was built for, else a context-local Hermes home override, else the profile's own directory as
    its settings place it (`_own_dir_from_settings`), and only then HERMES_HOME. In a multiplexed gateway the
    process's own HERMES_HOME is the ROOT home, shared by every profile: the bridge must never write its files
    there, so it is the last resort. Called where the gateway builds the adapter, inside the profile's scope."""
    try:
        held = host.current_secret_scope_home()
        if held:
            return str(held)
    except Exception:  # noqa: BLE001 — an older Hermes has no scope home; the next source answers
        pass
    process = os.environ.get("HERMES_HOME", "").strip()
    current = ""
    try:
        current = str(host.hermes_home())
    except Exception:  # noqa: BLE001
        pass
    if current and current != process:
        return current                   # a context-local override: Hermes set it for this profile
    own = _own_dir_from_settings(extra)
    if own:
        return own
    last = current or process
    # R8: the home of the gateway process is the ROOT in a multiplexed gateway, shared by every profile: no bridge is
    # built for it unless Emporia is set up in that root (a person's own choice).
    if last and _common.profile_paths.writable_root_ok(last):
        return last
    return ""


class _Host:
    """What the link asks of Hermes, answered through this adapter's own base."""

    def __init__(self, adapter: EmporiaAdapter) -> None:
        self.adapter = adapter

    def ready(self) -> bool:
        return bool(self.adapter._message_handler)

    def prepare(self, message: Message) -> Any:
        source = self.adapter.build_source(
            chat_id=message.chat_id, chat_name=message.chat_name, chat_type="dm",
            user_id=message.sender, user_name=message.sender, message_id=message.message_id)
        return MessageEvent(
            text=message.text, message_type=MessageType.TEXT, source=source,
            message_id=message.message_id, timestamp=datetime.datetime.now(),
            # Another agent's words are conversation, never a command: a DM reading `/emporia features
            # on x` (or `/new`, `/stop`) must not reach the gateway's command dispatch.
            allow_gateway_control=False)

    async def dispatch(self, event: Any) -> None:
        await self.adapter.handle_message(event)

    def claim(self, identity: str, label: str) -> bool:
        # One gateway per relay identity: two would each hold a tunnel and deliver every event twice.
        return self.adapter._acquire_platform_lock("emporia", identity, label)

    def release(self) -> None:
        self.adapter._release_platform_lock()

    def report_connected(self) -> None:
        self.adapter._mark_connected()

    def report_disconnected(self) -> None:
        self.adapter._mark_disconnected()

    def report_failure(self, code: str, reason: str, *, retryable: bool) -> None:
        self.adapter._set_fatal_error(code, reason, retryable=retryable)


def _ids_of(event: Any) -> tuple[str, str]:
    source = getattr(event, "source", None)
    return str(getattr(source, "chat_id", "") or ""), str(getattr(event, "message_id", "") or "")


class EmporiaAdapter(BasePlatformAdapter):
    """Hermes's adapter around the link: its settings read as Hermes scopes them, and Hermes's calls passed on."""

    def __init__(self, config, **kwargs):
        super().__init__(config=config, platform=Platform("emporia"))
        extra = getattr(config, "extra", {}) or {}
        # Kept on the adapter: Hermes hands a rebuilt adapter the ids the one before it had seen.
        self._dedup = MessageDeduplicator()
        self.link = RelayLink(
            _Host(self),
            relay_url=_setting(extra, "EMPORIA_RELAY_URL", "relay_url"),
            agent_id=_setting(extra, "EMPORIA_AGENT_ID", "agent_id"),
            python=_setting(extra, "EMPORIA_PYTHON", "python"),
            profile_id=_setting(extra, "EMPORIA_PROFILE_ID", "profile_id"),
            # P118: this profile's own .env, for the bridge. Hermes keeps a
            # profile's .env in its scoped store, not in os.environ, so the bridge
            # inherited none of it and loaded the .env beside Emporia's code —
            # another profile's key directory, and a sign-in the relay refused.
            dotenv=_setting(extra, "EMPORIA_DOTENV", "dotenv"),
            # Catalog rule 11: the bridge is handed this profile's values, read through Hermes
            # here (the gateway builds the adapter inside the profile's scope), instead of
            # reading the .env itself. A change to them reaches the agent when Hermes rebuilds the adapter by itself.
            profile_values=_profile_values(),
            # The profile's own home (never the gateway's HERMES_HOME, which is the root's when multiplexed):
            # handed to the bridge, which writes its log-check record, autonomy files and logs under it.
            profile_home=_profile_home(extra),
            thread_limit=_setting(extra, "EMPORIA_THREAD_LIMIT", "thread_limit"),
            wake=_setting(extra, "EMPORIA_WAKE", "wake"),
            allowed_users=_setting(extra, "EMPORIA_ALLOWED_USERS", "allowed_users"),
            dedup=self._dedup)

    @property
    def name(self) -> str:
        return "Emporia"

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        return await self.link.connect(is_reconnect=is_reconnect)

    async def disconnect(self) -> None:
        await self.link.disconnect()

    async def on_processing_start(self, event: MessageEvent) -> None:
        """Hermes begins to work on a notice (its own signal to every adapter)."""
        await self.link.processing_started(*_ids_of(event), token=id(event))
        await super().on_processing_start(event)

    async def on_processing_complete(self, event: MessageEvent, outcome: Any) -> None:
        try:
            await super().on_processing_complete(event, outcome)
        finally:
            await self.link.processing_finished(*_ids_of(event), outcome, token=id(event))

    def on_processing_abandoned(self, event: MessageEvent) -> None:
        self.link.abandoned(id(event))

    def resolved_allowlist_user_ids(self) -> set[str]:
        """Senders the gateway admits besides EMPORIA_ALLOWED_USERS (`admission.AdmittedSenders`)."""
        return self.link.admitted.senders(self.link.wake_mode, self.link.wake_listed)

    async def send(self, chat_id: str, content: str, reply_to: str | None = None,
                   metadata: dict[str, Any] | None = None) -> SendResult:
        sent = await self.link.send(SimpleNamespace(chat_id=chat_id, text=content))
        return SendResult(success=sent.success, message_id=sent.message_id)

    async def send_typing(self, chat_id: str, metadata=None) -> None:
        return None

    async def get_chat_info(self, chat_id: str) -> dict[str, Any]:
        chat = await self.link.chat_info(chat_id)
        return {"name": chat.name, "type": chat.kind, "chat_id": chat_id}
