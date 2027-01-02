"""The plugin's entry: `plugin`, which declares its hooks, platform, skills and commands to `hermes_sdk`.

Differences that shape it: the terminal's folder is pinned on each call by an argument edit and followed from finished
calls (`folder_track`), the guards judge the final arguments, and the two result rewrites are two transforms that
chain. The decision hooks run in the order declared, the mark last. The terminal command (`hermes emporia ...`) is
declared by `sdk_cli`.

The guards (setup and every hook) are declared at the top level: what raises there ends the load, so no mark is made and
Emporia's tools refuse. Everything else is declared one piece at a time (`_piece`), so a `hermes_sdk` that no longer
takes a piece's shape costs that piece only. What Hermes refuses later, while it binds the declaration, cannot be caught
here: it ends the whole load, hooks included.
"""

from __future__ import annotations

import contextlib
import functools
import logging
from types import SimpleNamespace

import hermes_sdk
from hermes_sdk import hooks

from . import sdk_host

sdk_host.install()                        # before any module below takes a Hermes read from `_common`

from . import (_common, desktop_guard, hook_bodies, key_guard, model_declare, money_guard, plugin_mark, relay_turn,
               relay_link, sdk_hooks, session_facts, turn_cap, turn_kinds, wake_scope)
from .folder_track import SdkFolders
from .relay_message import ADMITTED_ALIAS
from .verdict import block, safe_hook

logger = logging.getLogger(__name__)
PLATFORM = "emporia"
HELD_BY_WAKE = ("Emporia held this turn: what started it may no longer wake the agent under EMPORIA_WAKE, or that cannot be "
                "checked. Its person can see the setting with `emporia wake`.")


class _Calls(session_facts.SdkFacts):
    """The facts and the folder of the call a hook is running for."""

    folders: SdkFolders

    @contextlib.contextmanager
    def during(self, ctx):
        with super().during(ctx), self.folders.during(ctx, ctx.session.session_id):
            yield


CALLS = _Calls()
plugin = hermes_sdk.Plugin()
_mark: list[plugin_mark.Mark] = []


@plugin.setup
def setup(ctx):
    sdk_host.use(ctx.services, hook_bodies.HERE / "plugin.yaml")
    CALLS.folders = _common.FOLDERS = SdkFolders(ctx.services.host_settings.get)
    session_facts.use(CALLS)
    _mark[:] = [plugin_mark.Mark(relay_turn)]
    return _mark[0].withdraw


def _refused(chat: str, text: str) -> None:
    """Tell the link a turn of this relay chat was refused, so its notice can start one when it comes again."""
    with contextlib.suppress(Exception):         # the refusal stands whatever becomes of the record
        if link := relay_link.link_for(_common.home()):
            link.held(chat, text)


def _sender(chat: str) -> str:
    """Who wrote what the turn of this relay chat stands for: the message being worked on, else the link's kept record (a
    turn replayed after a restart). "" when neither says, and for a turn Hermes started itself, which stands for no kept
    message."""
    if name := wake_scope.sender_of(chat):
        return name
    if session_facts.turn_origin():
        return ""
    with contextlib.suppress(Exception):         # unknown is a stranger
        if link := relay_link.link_for(_common.home()):
            return link.handed.sender_of(chat)
    return ""


def _real_sender(body):
    """`body` with Hermes's one id for every admitted sender replaced by who wrote the message of this chat; "" when that
    is not known, an unnamed stranger. The alias is never read as the person. A relay turn that `body` refuses (any
    answer, or none for what it raised) is told to the link."""
    def hook(**kwargs):
        platform = str(kwargs.get("platform") or "").lower()
        origin = CALLS.session().origin
        here = origin is not None and origin.platform == PLATFORM
        if platform == PLATFORM or kwargs.get("sender_id") == ADMITTED_ALIAS or here and not platform:
            chat = origin.chat_id if here else ""
            kwargs.update(platform=PLATFORM, sender_id=_sender(chat) if chat else "")
        refused = True
        try:
            answer = body(**kwargs)
            refused = answer is not None
            return answer
        finally:
            if refused and here:
                _refused(origin.chat_id, turn_kinds.text_of(kwargs.get("user_message")))
    return hook


def _while_it_still_wakes(body):
    """`body`, not reached by a relay turn the wake setting of this moment would not start: Hermes knows only the one
    admitted id, so a notice waiting in its queue is not asked about there again. Composed, since Hermes runs every hook
    of a turn: a held turn is neither counted nor taken as read."""
    def held(kwargs):
        """The block, and the turn's entry off the live list: no later hook says that it ended."""
        relay_turn.post_llm_call(session_id=kwargs.get("session_id") or "", task_id=kwargs.get("task_id") or "")
        return block(HELD_BY_WAKE)

    @functools.wraps(body)
    def hook(**kwargs):
        if str(kwargs.get("platform") or "").lower() == PLATFORM:
            try:
                origin = CALLS.session().origin
                chat = origin.chat_id if origin is not None and origin.platform == PLATFORM else ""
                link = relay_link.link_for(_common.home())
                if link is None or not link.may_run(chat):
                    return held(kwargs)
            except Exception:  # noqa: BLE001 — what cannot be checked does not run
                return held(kwargs)
        return body(**kwargs)
    return hook


def _mark_stands(tool_name: str = "", **_ignored):
    return _mark[0].pre_tool_call(tool_name=tool_name)


_EVENTS = {"pre_tool_call": hooks.tool.before_call, "transform_tool_result": hooks.tool.transform_result,
           "pre_llm_call": hooks.turn.before_start, "post_llm_call": hooks.turn.reply_ready,
           "post_compaction": hooks.session.compacted, "subagent_start": hooks.subagent.started,
           "subagent_stop": hooks.subagent.stopped}


def _on(hook: str, body) -> None:
    if hook == "pre_llm_call":
        body = _real_sender(body)
    plugin.on(_EVENTS[hook])(sdk_hooks.wrap(hook, body, hooks, CALLS))


def follow_folder(ctx, event):
    """Where the call ended, read from its result; the result stays as it is."""
    with CALLS.during(ctx):
        CALLS.folders.observe(event.tool_name, dict(event.args or {}), event.result, event.task_id or "")


plugin.on(hooks.tool.transform_result)(follow_folder)                # first: the answer as the tool gave it
# The order matters. The desktop guard reads a tool's answer as the tool gave it, so its transform comes first; the
# relay's view and the key guard's redaction then chain.
_on("pre_tool_call", key_guard.pre_tool_call)
_on("transform_tool_result", desktop_guard.transform_tool_result)
_on("transform_tool_result", hook_bodies.relay_result)
_on("transform_tool_result", key_guard.transform_tool_result)
_on("pre_tool_call", session_facts.pre_tool_call)
_on("pre_tool_call", money_guard.pre_tool_call)
_on("pre_llm_call", relay_turn.pre_llm_call)
_on("pre_llm_call", session_facts.pre_llm_call)
_on("post_llm_call", desktop_guard.post_llm_call)
_on("post_llm_call", relay_turn.post_llm_call)
_on("pre_tool_call", relay_turn.pre_tool_call)
_on("pre_llm_call", desktop_guard.pre_llm_call)
_on("pre_tool_call", desktop_guard.pre_tool_call)
_on("post_compaction", desktop_guard.post_compaction)
_on("post_compaction", session_facts.post_compaction)
_on("subagent_start", hook_bodies.subagent_start)
_on("subagent_stop", hook_bodies.subagent_stop)
_on("pre_llm_call", _while_it_still_wakes(turn_cap.pre_llm_call))
_on("pre_llm_call", model_declare.pre_llm_call)


def pin_folder(ctx, event):
    """The tracked folder on a terminal or file call, before the guards judge it. What raises here refuses the call."""
    with CALLS.during(ctx):
        call = sdk_hooks.kwargs_of("pre_tool_call", event)
        patch = CALLS.folders.pin(call["tool_name"], call["args"], call.get("task_id", ""))
    return hooks.ModifyArgs(patch) if patch else None


def move_folder(ctx, event):
    CALLS.folders.move(event.old_session_id or "", event.session_id or "")


plugin.on(hooks.tool.edit_args)(pin_folder)
plugin.on(hooks.session.compacted)(move_folder)
_on("pre_tool_call", safe_hook()(_mark_stands))          # last: a load given up on never gets this far



def _piece(name: str, declare) -> None:
    """Declare one piece that is no guard. What fails is logged and left out; the guards above stay."""
    try:
        declare()
    except Exception:      # whatever a changed Hermes raises, it costs this piece only
        logger.warning("Emporia loads without %s: this Hermes did not take the declaration. The key guard and the turn "
                       "rules are on. Update Hermes and Emporia, then restart the gateway", name, exc_info=True)


def _platform() -> None:
    from . import sdk_platform
    plugin.platform(sdk_platform.declaration())


def _skills() -> None:
    for name in hook_bodies.SKILLS:
        path = f"skills/{name}/SKILL.md"
        plugin.skill(name, path, description=hook_bodies.description(hook_bodies.HERE / path))


def _redaction() -> None:
    plugin.redaction_patterns(list(hook_bodies.REDACTION_PATTERNS))


def _agent_mark() -> None:
    plugin.session_env([_common.AGENT_MARK], lambda _session_id: {_common.AGENT_MARK: "1"})


def _source(ctx):
    """The sender of a slash command as `slash_command.handle` reads one: None on the person's own surfaces, else who the
    session's chat says typed it; a messaging surface with no chat, and no surface at all, name nobody."""
    origin = ctx.session.origin
    platform = str(ctx.platform or "").lower()
    if origin is not None and str(origin.platform).lower() not in turn_kinds.LOCAL_PLATFORMS:
        return SimpleNamespace(platform=SimpleNamespace(value=origin.platform), user_id=origin.user_id,
                               chat_id=origin.chat_id, chat_type=origin.chat_type,
                               thread_id=getattr(origin, "thread_id", None))
    if platform in turn_kinds.LOCAL_PLATFORMS:
        return None
    return SimpleNamespace(platform=SimpleNamespace(value=platform), user_id="", chat_id="", chat_type="", thread_id=None)


def _slash_command() -> None:
    from . import slash_command

    @plugin.command("emporia", "Emporia: status, features, wake mode, rounds, doctor",
                    args_hint="[status|features|wake|rounds|doctor|help]")
    def emporia_command(ctx, raw_args):
        source = _source(ctx)
        platform = source.platform.value if source is not None else str(ctx.platform or "")
        return slash_command.handle(raw_args, platform=platform, source=source)


def _terminal_command() -> None:
    from . import sdk_cli
    sdk_cli.declare(plugin)


_piece("its platform (messages from Emporia do not reach this agent)", _platform)
_piece("its skills", _skills)
_piece("its log redaction of recovery keys", _redaction)
_piece("the mark on the agent's own tool processes", _agent_mark)
_piece("the /emporia chat command", _slash_command)
_piece("the `hermes emporia` terminal command", _terminal_command)
