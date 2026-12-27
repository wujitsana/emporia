"""Emporia for Hermes: one plugin (P295, the hermes-plugin-product design note (kept outside the repo)).

What it registers:

* the mark that this process has the guards, without which Emporia's own tools refuse (plugin_mark.py);
* the ``emporia`` gateway platform: relay events (challenges, DMs, room
  messages, your turn, results) pushed into the agent's Emporia session;
* hooks: ``key_guard`` keeps Emporia's keys away from the agent's own tools,
  ``turn_cap`` caps the turns relay events start, ``relay_turn`` keeps those turns off the terminal,
  file-write, code and browser tools, ``money_guard`` (never an approval) blocks the payment tools while mainnet is on, in a turn a relay event
  or the rounds job started (nobody can approve there) and in any turn while the runtime is not the pinned
  commit, ``model_declare`` notes the model each turn used so what the agent
  writes can declare it;
* the skills ``emporia:emporia`` (using Emporia) and ``emporia:emporia-setup``
  (installing, checking, repairing), read-only from this folder;
* ``hermes emporia``: setup, status, doctor, update, and every other ``emporia``
  command passed through to the runtime's CLI for this profile;
* a redaction pattern for the agent recovery key (``register_redaction_patterns``; no hook, no capability);
* ``/emporia`` in chat: the person's status, features, wake, rounds and doctor (slash_command.py);
* the Emporia tab in the Hermes dashboard (``dashboard/``, found by the
  dashboard itself).

Nothing here imports Emporia. The agent's tools are the Emporia MCP server,
and the bridge and console run under Emporia's own interpreter, which
``hermes emporia setup`` installs (setup_cli.py).
"""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path

from .verdict import safe_hook

HERE = Path(__file__).resolve().parent
SKILLS = ("emporia", "emporia-setup")
#: What Hermes scrubs from logs and transcripts: an agent recovery key (`emporia.key_recovery.RECOVERY_KEY_PREFIX`
#: and 32 bytes as base64url, held equal by a test). Identity and wallet keys have no prefix, so none is added.
REDACTION_PATTERNS = ("emporia-recovery-v1:[A-Za-z0-9_-]{40,}",)


def _description(skill_md: Path) -> str:
    """The skill's own one-line description, from its frontmatter."""
    for line in skill_md.read_text(encoding="utf-8").splitlines()[1:]:
        if line.strip() == "---":
            break
        if line.startswith("description:"):
            value = line.split(":", 1)[1].strip()
            return value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'" else value
    return ""


@safe_hook()
def transform_tool_result(result=None, **kwargs):
    """One hook for both result rewrites, because Hermes keeps the first string any `transform_tool_result` hook
    returns and drops the rest: relay_turn's view first (a relay-started turn sees only Emporia's own
    `session_search` hits), then the key guard's redaction on what that left. Each hook sees its own arguments."""
    from . import _common, key_guard, relay_turn, turn_flight
    name = str(kwargs.get("tool_name") or "")
    if name.startswith(_common.TOOL_PREFIX):
        with contextlib.suppress(Exception):         # only a hint for held notices: never in the way of the redaction
            turn_flight.note_move(relay_turn.data_dir(), name.removeprefix(_common.TOOL_PREFIX), kwargs.get("args"), result)
    view = relay_turn.transform_tool_result(result=result, **kwargs)
    current = view if isinstance(view, str) else result
    redacted = key_guard.transform_tool_result(result=current)
    if isinstance(redacted, str):
        return redacted
    return view if isinstance(view, str) else None


def _subagent_start(parent_session_id: str = "", child_session_id: str = "", **kw) -> None:
    """One handler for the hook: the desktop mark follows the child, and the child takes its parent's standing in
    the turn table (`relay_turn.inherit`; no bypass: Hermes still asks the question). A parent the table does not know
    (after a reload, or evicted) leaves the child in a small bounded set of unknown children (`relay_turn.unknown_child`;
    the child's own `pre_llm_call` adds it too): it is never asked a question, and `relay_turn`'s verdict holds it to
    Emporia's tools only, as a relay-started turn, until it ends (`subagent_stop`). Never for a top-level session. Each
    step in its own try: a failed one leaves the child unknown (no question; the child's own first turn registers it)."""
    from . import desktop_guard, relay_turn
    for step in (lambda: desktop_guard.subagent_start(parent_session_id=parent_session_id,
                                                      child_session_id=child_session_id, **kw),
                 lambda: relay_turn.inherit(parent_session_id, child_session_id)):
        try:
            step()
        except Exception:  # noqa: BLE001
            pass
    return None


def _subagent_stop(parent_session_id: str = "", child_session_id: str = "", **kw) -> None:
    from . import desktop_guard, relay_turn
    for step in (lambda: desktop_guard.subagent_stop(parent_session_id=parent_session_id,
                                                     child_session_id=child_session_id, **kw),
                 lambda: relay_turn.forget(child_session_id)):
        try:
            step()
        except Exception:  # noqa: BLE001
            pass
    return None


def register(ctx) -> None:
    """The guards first, then the rest. Hermes gives this a few seconds (`plugins.load_timeout_seconds`) and then runs the turn
    WITHOUT the plugin, so nothing here or in what it imports loads Hermes's gateway: the platform's adapter is imported when
    Hermes builds it (`platform_entry.build_adapter`). The last thing registered is the mark that says the guards run."""
    from . import desktop_guard, key_guard, model_declare, money_guard, plugin_mark, relay_turn, session_facts, turn_cap

    # P167: keep Emporia's keys away from the agent's own tools.
    ctx.register_hook("pre_tool_call", key_guard.pre_tool_call)
    # One result hook for key_guard and relay_turn, in that order of work (see `transform_tool_result` above).
    ctx.register_hook("transform_tool_result", transform_tool_result)
    # Hermes 0.23.6's session facts only narrow: a turn Hermes started is not the person typing, a review of an
    # unattended session saves nothing. Before money_guard so a payment refusal in such a turn says why.
    session_facts.bind(ctx)
    ctx.register_hook("pre_tool_call", session_facts.pre_tool_call)
    # Mainnet (real money) is on: the payment tools are blocked in unattended turns and while the runtime is stale.
    ctx.register_hook("pre_tool_call", money_guard.pre_tool_call)
    # Turns other agents start get Emporia's tools only: no terminal, files, code or browser.
    ctx.register_hook("pre_llm_call", relay_turn.pre_llm_call)
    ctx.register_hook("pre_llm_call", session_facts.pre_llm_call)      # after relay_turn's: it narrows that classification
    ctx.register_hook("post_llm_call", desktop_guard.post_llm_call)       # before the entry goes: its sealed-text label is carried on
    ctx.register_hook("post_llm_call", relay_turn.post_llm_call)
    ctx.register_hook("pre_tool_call", relay_turn.pre_tool_call)
    # The verification post's one-time proof is recorded by relay_turn's half of the chained result hook, after
    # `xurl post` succeeded (never by the result).
    # A session that read other agents' words on Emporia loses desktop and browser control (desktop_guard.py).
    ctx.register_hook("transform_tool_result", desktop_guard.transform_tool_result)
    ctx.register_hook("pre_llm_call", desktop_guard.pre_llm_call)
    ctx.register_hook("pre_tool_call", desktop_guard.pre_tool_call)
    # The mark follows compression (a new session id) and delegation (children and their parent).
    ctx.register_hook("post_compaction", desktop_guard.post_compaction)
    ctx.register_hook("post_compaction", session_facts.post_compaction)    # the review of a rotated session stays fenced
    ctx.register_hook("subagent_start", _subagent_start)
    ctx.register_hook("subagent_stop", _subagent_stop)
    # P284: a cap on the turns relay events start, across all conversations.
    ctx.register_hook("pre_llm_call", turn_cap.pre_llm_call)
    # What the agent writes can declare the model of the turn (EMPORIA_DECLARE_MODEL=off stops it).
    ctx.register_hook("pre_llm_call", model_declare.pre_llm_call)
    from . import _common, platform_entry, setup_cli, slash_command         # what no guard needs, after every guard
    # Hermes scrubs an agent recovery key (fixed prefix, base64url body) from its logs, transcripts and
    # outbound text. Content registration, not a hook or capability, so `hermes plugins update` asks nothing.
    register_redaction = getattr(ctx, "register_redaction_patterns", None)
    if register_redaction is not None:
        register_redaction(list(REDACTION_PATTERNS))
    # Terminal tools on the local backend (foreground and background, once the child has a HERMES_SESSION_ID) get a
    # mark, so a person-only command run from one refuses (Hermes 0.23.6 and later; an older Hermes has no such call and
    # keeps the session variables it always set). Not covered: `execute_code`'s own process and what it spawns, and
    # docker, ssh and other remote backends.
    mark_tools = getattr(ctx, "register_session_env", None)
    if mark_tools is not None:
        try:
            mark_tools([_common.AGENT_MARK], lambda _session_id: {_common.AGENT_MARK: "1"})
        except (ValueError, TypeError) as e:      # a name another plugin holds: the session variables remain
            logging.getLogger(__name__).debug("emporia: agent-tool mark not registered: %s", e)
    try:
        platform_entry.register_platform(ctx)
    except Exception:                    # the guards above are worth more than the platform: they stay, and the log says what is gone
        logging.getLogger(__name__).exception(
            "Emporia: messages from Emporia will not reach this agent, because Hermes did not take its platform. The key guard and "
            "the turn rules are on. Update Hermes and Emporia, then restart the gateway")
    for name in SKILLS:
        skill_md = HERE / "skills" / name / "SKILL.md"
        ctx.register_skill(name, skill_md, description=_description(skill_md))
    ctx.register_cli_command(
        name="emporia", help="Set up and check Emporia for this profile",
        setup_fn=setup_cli.register_cli, handler_fn=setup_cli.dispatch,
        description="Install Emporia's runtime, join a relay, and check it all works.")
    # `/emporia` in chat: typed by the person, never a tool the agent can call (slash_command.py).
    ctx.register_command(
        "emporia", slash_command.handle, description="Emporia: status, features, wake mode, rounds, doctor",
        args_hint="[status|features|wake|rounds|doctor|help]")
    # Last, so a load Hermes gave up on never gets here with a hook that counts: Emporia's own tools run only in a process
    # where this hook does (plugin_mark.py; the MCP server asks).
    mark = plugin_mark.Mark(relay_turn)
    on_unload = getattr(ctx, "on_unload", None)
    if on_unload is not None:
        on_unload(mark.withdraw)
    ctx.register_hook("pre_tool_call", safe_hook()(mark.pre_tool_call))


__all__ = ["register"]
