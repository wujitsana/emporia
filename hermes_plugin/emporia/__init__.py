"""Emporia for Hermes: one plugin (P295, the hermes-plugin-product design note (kept outside the repo)).

What it declares (`sdk_entry.plugin`):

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
* a redaction pattern for the agent recovery key (no hook, no capability);
* ``/emporia`` in chat: the person's status, features, wake, rounds and doctor (slash_command.py);
* the Emporia tab in the Hermes dashboard (``dashboard/``, found by the
  dashboard itself).

Nothing here imports Emporia. The agent's tools are the Emporia MCP server,
and the bridge and console run under Emporia's own interpreter, which
``hermes emporia setup`` installs (setup_cli.py).
"""

from .sdk_entry import plugin

__all__ = ["plugin"]
