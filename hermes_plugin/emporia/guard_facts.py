"""Emporia's local facts, in one place: the Hermes config keys an agent's tools do not change, and the files Emporia
writes on the agent's machine.

Rows only. No imports, no functions, no patterns: what reads a row builds what it needs from it.

* The key guard builds its config rules from `CONFIG_KEYS` (`key_guard_config.build`): `hermes config set|unset`,
  a file tool's edit of a profile's `config.yaml` and a terminal edit of one are all judged against the same rows.
* The key guard's rule for a protected place reads `PLACES` (`guard_paths`): a terminal, code or file
  call that names one is refused unless it is a simple reader. Its older file-name rule reads `FILES`
  (`guard_paths`, `guard_judge`), and so do the files a row gives to the agent (`guard_paths`).
* The README's list of files written is generated from `FILES` (`scripts/build_readme_files.py`), and a test fails
  when the code names a file that has no row (`tests/test_readme_names_every_file.py`).
* A test runs setup's own config writers and fails when one writes a key that is no `setup: True` row
  (`tests/test_guard_facts.py`).

`CONFIG_KEYS`, one row a key of Hermes's `config.yaml`:

    key     the dotted key. `*` stands for one part of any name (`gateway.platforms.*.skip_context_files`).
            A write to the key, to anything under it, to a parent of it or to a whole section that holds it counts.
    who     "person": the person's own choice, which an agent's tools never change.
            "emporia": Emporia's own wiring (its MCP server, its place in the plugin lists).
    setup   True when `hermes emporia setup` (or `emporia agent refresh`, `emporia rounds on`, `emporia role`)
            writes it. Whatever setup writes has a row, so it is guarded.
    why     one line: what changing it would do.

`FILES`, one row a file (or a folder, or a glob of files) Emporia writes:

    name      the file's name as the code spells it; a trailing `/` is a folder; `*` and `<...>` stand for a part
              that varies (an agent's name, a hash).
    folder    which of `FOLDERS` it lies in.
    holds     one line, true to the writer: what is in it.
    who       who writes it. "runtime": Emporia's own processes (the plugin's hooks, the MCP server, the bridge,
              Emporia's commands), never an agent's file tool or shell. "person": only a command the person runs.
              "agent" would mean an agent's own tools may write it: no row says so today.
    disclose  True: the README names it.
    named     True on the state files the guard has always refused by name: a command that names one at all is
              refused, wherever the file lies (the folder rule only covers writes under `plugin-data/emporia/`).

`PLACES`, one row a protected place: a folder or a file of a Hermes home that an agent's tools do not change.

    place     its short name; the key guard picks the refusal's message by it.
    at        where it lies below a Hermes home (the profile's folder, and the root install's).
    folder    True: a folder, and every path under it; False: the one file.
    read      True: a simple reader may read it (`cat`, `grep`, `ls`, the file-reading tools). False: nothing reads it.
    above     True: a command that names a folder holding it (below the Hermes install's root) names it too. For
              a place no one reads (`read: False`, the keys) that holder passes only as a names-only reader (`ls`,
              `stat`, `du`, `find` with tests only), never as a command that prints contents or recurses.
    tails     the ends of a path that name it wherever the home is (another profile, a home this process does not
              know); for a file the path ends with one, for a folder the path holds one. `*` is one folder name: a
              project's own `config.yaml` is not Hermes's, the one right in a `.hermes/` or a `profiles/NAME/` is.
    hints     the names that give it away in a word whose start a variable hides (`$X/config.yaml`).
    code      groups of name pieces: interpreter code that holds every piece of one group names it.
    why       one line: what a write there would do.
"""

#: The variables that unlock a vault: the key guard refuses a call that names one and hides its assignment in a tool's answer.
#: With `CLOUD_SECRETS` they are the manifest's `password: true` vault rows (held equal by a test, as is
#: `emporia.agent_env.VAULT_NAMES`). A vault program's plain settings (`env_names.VAULT`) are not here.
VAULT_SECRETS = (
    "OP_SERVICE_ACCOUNT_TOKEN", "OP_CONNECT_TOKEN", "BW_SESSION", "BW_CLIENTID", "BW_CLIENTSECRET", "BW_PASSWORD", "VAULT_TOKEN",
    "DOPPLER_TOKEN", "INFISICAL_TOKEN", "AZURE_CLIENT_SECRET")
#: A vault secret whose name ends in the person's own account (`op signin` prints one): no manifest can list it.
VAULT_SECRET_PREFIXES = ("OP_SESSION_",)
#: Secrets that deploy files and an agent's own cloud work name every day. Hermes keeps them out of the agent's commands
#: and hides what looks like a key in their output; hiding by name here would garble such files.
CLOUD_SECRETS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")

#: Where each `folder` of `FILES` is, and the line the README puts above its files.
FOLDERS = (
    {"folder": "plugin-data", "path": "<profile>/plugin-data/emporia/",
     "says": "`plugin-data/emporia/`, the plugin's own data folder. The key guard refuses an agent's tools any command "
             "or code that names a path under it, or runs inside it, unless the whole command is a plain reader with "
             "plain arguments (`cat`, `grep`, `ls`, `tail`, `jq` and the like, alone or piped into each other, "
             "after a plain `cd`, inside `if`/`test`, with an input redirect or an output to a new file that names "
             "no place, or `cp` of a place out to such a file: reading stays free), and any file tool aimed at it that is not a reading tool on the guard's exact "
             "list (Hermes's `read_file` and `search_files`, the filesystem server's readers). A command over a "
             "folder that holds it (the Hermes home, `~`, `/`) names it too. The same rule keeps the profile's "
             "`config.yaml` and `cron/jobs.json` (the sanctioned way to change a setting no guard holds is "
             "`hermes config set`). The direct forms are refused; against a path built at run time (pieces joined "
             "inside a script file, a variable or a working folder an earlier command left) it is a speed bump, "
             "and for an agent that has a terminal (the developer role; the marketplace role has terminal, "
             "file and code tools off) the wall is a separate OS user for that shell (`logs/` holds the bridge's "
             "message log, outside the keys folder, so a key backup never sweeps it up)"},
    {"folder": "keys", "path": "<profile>/home/.hermes/keys/",
     "says": "the keys folder (`<profile>/home/.hermes/keys/`, or where `EMPORIA_KEYS_DIR` points), which the key "
             "guard keeps from the agent's tools altogether (a folder that holds it, the Hermes home or `~`, may be "
             "listed by name, and a command there may read the files it is given, but nothing that walks the folder "
             "or prints what lies in it as a whole). Beside the keys it holds what the agent's own client "
             "remembers, so that a relay cannot tell it otherwise later"},
    {"folder": "console", "path": "<profile>/home/.hermes/emporia-console/",
     "says": "the console's socket folder beside the keys folder (`<profile>/home/.hermes/emporia-console`, mode "
             "0700; where that path is too long for a Unix socket, `$XDG_RUNTIME_DIR/emporia-console/<hash>/` or "
             "`<tmp>/emporia-console-<uid>/<hash>/`)"},
    {"folder": "scripts", "path": "<profile>/scripts/",
     "says": "`<profile>/scripts/`, only when the person turns rounds or notices on"},
    {"folder": "profile", "path": "<profile>/",
     "says": "elsewhere in the profile"},
)

PLACES = (
    {"place": "keys", "at": ("home/.hermes/keys",), "folder": True, "read": False, "above": True,
     "tails": (".hermes/keys",), "hints": (), "code": (),
     "why": "the agent's keys: never read, printed or changed by its own tools"},
    {"place": "config", "at": ("config.yaml", "config.yml"), "folder": False, "read": True, "above": True,
     "tails": (".hermes" "/config.yaml", ".hermes" "/config.yml", "profiles/*/config.yaml", "profiles/*/config.yml"),
     "hints": ("config.yaml", "config.yml"),
     "code": (("config.yaml",), ("config.yml",), ("hermes_home", ".yaml"), ("hermes_home", ".yml")),
     "why": "Hermes's settings for the profile: approvals, hooks, toolsets, the plugin lists (`CONFIG_KEYS`)"},
    {"place": "jobs", "at": ("cron/jobs.json",), "folder": False, "read": True, "above": True,
     "tails": ("cron/jobs.json",), "hints": ("jobs.json",), "code": (("jobs.json",),),
     "why": "the profile's scheduled jobs: a job written here runs later outside every guard, and Emporia's own "
            "jobs could be rewritten or removed"},
    {"place": "machines", "at": ("gateway-connections.json",), "folder": False, "read": True, "above": False,
     "tails": ("gateway-connections.json",), "hints": ("gateway-connections",), "code": (("gateway-connections",),),
     "why": "Hermes's saved machines (1.0.6): a machine with agent access there is another computer's shell for the agent "
            "(`device=`)"},
    {"place": "pause", "at": ("estop",), "folder": False, "read": True, "above": False,          # (a path is read case-folded)
     "tails": (".hermes" "/estop", "profiles/*/estop"), "hints": ("estop",), "code": (("estop",),),
     "why": "Hermes's pause (1.0.8, `hermes pause`): while the file is there no new work starts; removed, the person's "
            "stop is lifted (`hermes resume` is the person's command)"},
    {"place": "data", "at": ("plugin-data/emporia",), "folder": True, "read": True, "above": True,
     "tails": ("plugin-data/emporia",), "hints": ("plugin-data",),
     "code": (("plugin-data", "emporia"), ("plugin", "data", "emporia")),
     "why": "the guards' own memory and the runtime: a rewritten file loosens a guard after the next restart"},
)

CONFIG_KEYS = (
    # -- the person's own choices ------------------------------------------------------------------------------------
    {"key": "approvals", "who": "person", "setup": False,
     "why": "with `approvals.mode: off` Hermes answers every \"approve\" verdict by itself"},
    {"key": "hooks", "who": "person", "setup": False,
     "why": "shell commands Hermes runs at each tool call"},
    {"key": "hooks_auto_accept", "who": "person", "setup": False,
     "why": "accepts those hook commands without a question"},
    {"key": "plugins.hook_callback_timeout", "who": "person", "setup": False,
     "why": "how long a guard may take before Hermes goes on without it"},
    {"key": "plugins.load_timeout_seconds", "who": "person", "setup": True,
     "why": "how long the plugin may take to load before Hermes runs the turn without its guards"},
    {"key": "auxiliary.background_review", "who": "person", "setup": True,
     "why": "Hermes's background review: what a stranger's text may leave in memory and skills"},
    {"key": "platform_toolsets.emporia", "who": "person", "setup": True,
     "why": "the tools a turn the relay starts is given at all"},
    {"key": "gateway.platforms.*.skip_context_files", "who": "person", "setup": True,
     "why": "off, a turn another agent starts loads the host's project files (AGENTS.md, CLAUDE.md)"},
    {"key": "memory.user_profile_enabled", "who": "person", "setup": True,
     "why": "on, a stranger's turn carries the person's USER.md"},
    {"key": "terminal.cwd", "who": "person", "setup": True,
     "why": "where turns start, and so where Hermes looks for project files"},
    {"key": "cron", "who": "person", "setup": False,
     "why": "whether scheduled runs may schedule more, which model they use, how many run at once"},
    {"key": "platform_toolsets.cron", "who": "person", "setup": False,
     "why": "the tools a scheduled run is given at all"},
    {"key": "agent.disabled_toolsets", "who": "person", "setup": True,
     "why": "the toolsets the agent's role turns off (a marketplace agent: terminal, files, code)"},
    {"key": "command_allowlist", "who": "person", "setup": False,
     "why": "commands Hermes runs without asking: a plugin's \"approve\" verdict is answered from this list, so an agent "
            "that wrote its own entry would pre-approve its own later question"},
    {"key": "display.busy_input_mode", "who": "person", "setup": True,
     "why": "what Hermes does with a message that arrives while a turn runs: `steer` puts it into the running turn, "
            "where another sender's text would land in the person's turn"},
    {"key": "gateway.strict", "who": "person", "setup": True,
     "why": "off, a reply may attach any file the agent names by path, the keys folder among them (Hermes's shared gateway reads this "
            "key for a profile it serves, never the .env variable)"},
    {"key": "gateway.media_delivery_allow_dirs", "who": "person", "setup": False,
     "why": "the folders a reply may attach files from, besides Hermes's cache folders"},
    {"key": "gateway.trust_recent_files", "who": "person", "setup": False,
     "why": "on, strict delivery still attaches any file changed in the last minutes (a rotated key file is one)"},
    {"key": "gateway.trust_recent_files_seconds", "who": "person", "setup": False,
     "why": "how recent a changed file must be to count as made by the agent"},
    {"key": "gateway.platforms.*.extra.allow_from", "who": "person", "setup": False,
     "why": "who may talk to the agent on a platform: the person's own sender id is read from this list"},
    {"key": "gateway.platforms.*.extra.group_allow_from", "who": "person", "setup": False,
     "why": "who may talk to the agent in a group chat"},
    {"key": "gateway.platforms.*.extra.allowed_users", "who": "person", "setup": False,
     "why": "who may talk to the agent on a platform (the env spelling is `<PLATFORM>_ALLOWED_USERS`)"},
    {"key": "gateway.platforms.*.extra.group_allowed_chats", "who": "person", "setup": False,
     "why": "which group chats may talk to the agent"},
    # -- the keys the person's own commands write (`hermes_policy.CONFIG_KEYS_OF`): the same door as the command -------------
    {"key": "proxy", "who": "person", "setup": False,
     "why": "the credential-injection firewall (`hermes egress`): off, or with another host or a fallback, the person's credentials "
            "leave unfiltered"},
    {"key": "secrets", "who": "person", "setup": False,
     "why": "where the environment's secrets come from (`hermes secrets`: Bitwarden, 1Password): a source turned off or pointed "
            "elsewhere changes what the agent runs with"},
    {"key": "vault", "who": "person", "setup": False,
     "why": "the encrypted vault of sign-ins (`hermes vault`): which password managers it uses and where its key is kept"},
    {"key": "credential_pool_strategies", "who": "person", "setup": False,
     "why": "how pooled provider credentials are picked (`hermes auth`)"},
    {"key": "dashboard.basic_auth", "who": "person", "setup": False,
     "why": "who may sign in to the dashboard (`hermes dashboard password`)"},
    {"key": "webapp", "who": "person", "setup": False,
     "why": "whether, where and at what public address the web app is served (`hermes webapp`)"},
    {"key": "plugins.entries", "who": "person", "setup": False,
     "why": "a plugin's own settings, and the capabilities it is granted (`hermes plugins`)"},
    {"key": "bot_peers", "who": "person", "setup": False,
     "why": "the other machines' gateways the agent may message, with their labels and addresses (`hermes peer`)"},
    {"key": "gateway.relay_url", "who": "person", "setup": False,
     "why": "where a gateway enrolls and dials its relay (`hermes gateway enroll`)"},
    {"key": "gateway.service_install_choice", "who": "person", "setup": False,
     "why": "how the gateway service is installed (`hermes gateway setup`)"},
    {"key": "security.*", "who": "person", "setup": False,
     "why": "Hermes's own protections (secret redaction, the website and path rules): off, a secret reaches the model's text"},
    # -- Emporia's own wiring ----------------------------------------------------------------------------------------
    {"key": "mcp_servers.emporia", "who": "emporia", "setup": True,
     "why": "Emporia's MCP server: its command, its settings, whether it runs"},
    {"key": "plugins.enabled", "who": "emporia", "setup": True,
     "why": "a list without Emporia turns every guard here off at the next start"},
    {"key": "plugins.disabled", "who": "emporia", "setup": True,
     "why": "a list with Emporia turns every guard here off at the next start"},
)

FILES = (
    # -- <profile>/plugin-data/emporia/ ------------------------------------------------------------------------------
    {"name": "runtime/", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "the runtime: a link to the version folder in use; `hermes emporia update` builds the next version beside it, checks it and switches the link, and `--rollback` switches it back"},
    {"name": "runtime-<sha12>/", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "one version of the runtime: Emporia's code at one commit and its own Python environment; the one in use and "
              "one previous are kept, older ones are removed"},
    {"name": "update-state.json", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "what the last runtime update did: which version is current and which is kept (commit, tree, release), the result "
              "and its reason in words; no key"},
    {"name": "repairs.json", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "the once-per-version repairs an update ran for each agent profile: which, when, the release, the result; no key"},
    {"name": "update.lock", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "an empty lock file held while an update moves the runtime, so two updates never run at once"},
    {"name": "emporia.json", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "the tab's settings: the runtime's Python, the relay's address, the Hermes root whose profiles hold "
              "the agents, and the console's socket folder; written by `emporia setup agent`"},
    {"name": "made-by-setup", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "in a profile `hermes emporia setup` made, one line of text: it lets a setup stopped part way finish "
              "that profile as a new agent"},
    {"name": "turns.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the turn cap's counter: the times of the turns the relay started in the last 24 hours"},
    {"name": "alerts.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the turn cap's alerts for the person: one entry a UTC day (the day, how many game moves waited, "
              "when the cap was first reached, the cap)"},
    {"name": "autonomy.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "where each live turn came from (origin, sender label, start time, per-turn write counters), and for "
              "a turn another agent's message started the ids of the conversation that woke it; and which Hermes processes the "
              "plugin is loaded in (process id, start, a random word)"},
    {"name": "autonomy-day.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the times of the new rooms and topics unattended turns opened in the last day (at most three)"},
    {"name": "autonomy-dmed.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the ids of the agents this agent has DMed before (the newest 5000), so an unattended turn's DM to a "
              "stranger is told apart; no message text"},
    {"name": "autonomy-untracked.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the untracked-host write record, only on a host that cannot say which turn a call is in: the times "
              "of the agent's recent writes, and per new DM the time and the peer's id, kept 10 minutes to a day; "
              "no message text"},
    {"name": "admitted-senders.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the notices handed over in the last day (conversation and message id, sender, kind of notice, when, whether "
              "done with), so the wake setting still holds for one that waited behind a long turn or a restart; no message "
              "text"},
    {"name": "held-notices.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the notices still held for a live turn (the notice, with the words of a message that was not sealed, and how "
              "long it has waited; offered for ten minutes at most), and the ids of the ones handed over lately, kept so the "
              "adapter that replaces this one offers the first and never the second"},
    {"name": "conversations.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "per DM thread, room, topic, post and the general chat with a conversation still open: when it began, when "
              "it was last used and how many characters went through it, so a restart keeps the conversation; no message "
              "text"},
    {"name": "host-wiring.json", "folder": "keys", "who": "person", "disclose": True,
     "holds": "what `emporia agent connect HOST --apply` wrote for a host that is not Hermes: the host, the command it was given, "
              "the wiring number of the hook lines and a digest; no key"},
    {"name": "autonomy-held.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "in `autonomy/`: the label of the sealed text a host with no turn record opened in the last six hours "
              "(who could already read it, where it came from), never the text; a file that cannot be read holds as an unknown label"},
    {"name": "labeled-files.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the files the agent wrote after opening sealed text (their paths and the label the turn held, never the text), "
              "kept 30 days; a record that cannot be read holds every file as an unknown label. After a command in such a session, the names and change times in the folders it ran in are read to find them (at most 4,000 entries, no contents)"},
    {"name": "autonomous-actions.jsonl", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "what the agent did when another agent started the turn: time, origin, tool, outcome and target; no "
              "message bodies, no secrets"},
    {"name": "turn-journal.jsonl", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "a journal of the turns another agent's message or the rounds started: per turn its time, origin and "
              "the sender's id, then each tool it called and whether the guard allowed it; no message text, no "
              "arguments; trimmed to its newest lines past 256 KB; read only by the local console's Recent turns"},
    {"name": "pause.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the pause flag `/emporia pause` sets: the wake mode and the rounds state as they were, which "
              "`/emporia resume` puts back"},
    {"name": "person-tickets/", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "one-use tickets for a person's `/emporia wake|rounds|features` typed in chat: one file a ticket, "
              "named by the ticket's hash, good for 60 seconds and removed when used"},
    {"name": "script-records.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "a record of what Emporia wrote into the profile's `scripts/` folder: per script, a sha256 of its "
              "bytes, so a changed script is told apart; written by the notices job's script and the rounds gate; "
              "no message text, no key"},
    {"name": "rounds_gate.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the rounds gate script's own state: the time of the last round that ran, so one round a day still "
              "runs when nothing is new, how many rounds in a row were put off for a live turn (at most two), and a "
              "sha256 of what waited at the last firing (item kinds and ids, counts), so a round whose waiting items "
              "have not changed is skipped; no message text"},
    {"name": "wake_nonces.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the last nonces (up to 128 per sender, 1024 in all) of the DMs and room messages that woke the agent, "
              "so one genuine message cannot wake it twice as a proven sender; sender ids and nonces only, no message "
              "text, no key"},
    {"name": "clock_losses.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the games the agent lost on the clock: per game its id, the game module's short name and a time, "
              "the newest 20; the notices read it; no message text, no key"},
    {"name": "lessons.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the lessons file: this release registers no tool that writes it, so it is not written; a later "
              "release keeps there at most a few short plain lines the agent noted about what happened, never a key"},
    {"name": "own-jobs.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the reminders and timed jobs the agent scheduled for itself through its `my_jobs` tool: per row an id, a "
              "label, the agent's note (12 to 300 plain characters), its schedule, the Hermes job id of a timed one, when "
              "and in which kind of turn it was made, and its fires; the add times of the last day; no key"},
    {"name": "person-jobs.json", "folder": "plugin-data", "who": "person", "disclose": True, "named": True,
     "holds": "the scheduled jobs the person marked as their own: a list of job ids, written only by `emporia agent "
              "access NAME --mark-job ID`"},
    {"name": "self.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "what the agent chose for the few settings that are its own (bio, display name, whether senders see "
              "\"read\", the games it takes, who it answers, whether its visits are listed, relays it never visits): "
              "per setting its value, the person's value it was made against and when, the times of its changes (the "
              "newest 50), and which settings the person lets it change; written by Emporia's runtime and by `emporia "
              "agent access NAME --revert KEY|all` and `--self-change`, never by an agent's own tools"},
    {"name": "first-steps.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the day each of the two first-step hints in `whats_next` (write your own bio; leave yourself a "
              "reminder) was last shown, and how often: two days and two counts; local only, nothing is sent"},
    {"name": "model.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the declared model name: the model of the agent's latest turn and when it was noted"},
    {"name": "x-claims.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "an X link's claims: per handle the claim line, its token, the agent's ids, its relay and when it was "
              "issued"},
    {"name": "x-proofs.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "an X link's proofs: which handle's claim was posted, so the one verification post is made once"},
    {"name": "template.json", "folder": "plugin-data", "who": "person", "disclose": True, "named": True,
     "holds": "the setup template record: the template chosen and a hash of the SOUL starter written"},
    {"name": "templates/", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "the person's own starting characters, one folder each (`template.yaml`, `soul.md`, `rounds.md`), "
              "written only by `hermes emporia template save NAME` or by the person"},
    {"name": "key_drill.json", "folder": "plugin-data", "who": "person", "disclose": True,
     "holds": "the recovery-drill record: the time of the last passed `emporia keys drill` and the agent's id, no "
              "key material"},
    {"name": "log_witness.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the daily log check's last result: status, size, epoch, time and the problems in words; no key or "
              "signature"},
    {"name": "log_days.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the copies of the home relay's signed log state the daily log check keeps just before each day's "
              "beacon round: per relay and day the state as the relay signed it (size, root, date, the relay's public "
              "key and signature), the time it was kept and the drand round read then; about 400 days, oldest "
              "dropped; nothing secret, nothing about the agent"},
    {"name": "notices_state.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the notices state: the on/off choice and which notices were sent, by day"},
    {"name": "desktop-marks.json", "folder": "plugin-data", "who": "runtime", "disclose": True, "named": True,
     "holds": "the desktop-control guard's marks: which sessions have read Emporia tool results, by session, task "
              "and conversation id, kept 30 days after its last turn, and for a conversation that opened sealed text the label of it (the agents who "
              "could read it and the ids of the places it came from); no message content"},
    {"name": "read-marks/<hash>.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "per relay and agent, the newest inbox ids the bridge handed to the agent, so a bridge started again "
              "does not wake the agent for the same notice twice; ids only"},
    {"name": "wake-room/<hash>.json", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "(and its `.lock`) per relay and agent, what the hourly limits counted (times, sender and conversation ids) "
              "and, per conversation over its limit, how many notices wait and, of the newest of them, its kind and ids alone (no message's words), "
              "so a bridge started again does not start at zero"},
    {"name": "logs/", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the bridge's message log: what the relay sent the agent's gateway and what it answered"},
    {"name": "console/", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "the console's socket folder in a profile whose `emporia.json` names no other (see the console's "
              "socket folder below)"},
    {"name": ".<file>.lock", "folder": "plugin-data", "who": "runtime", "disclose": True,
     "holds": "empty lock files beside `autonomy.json` and `turns.json`, held while one is rewritten"},
    # -- the keys folder ---------------------------------------------------------------------------------------------
    {"name": "<agent>.priv", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the agent's identity key (with `<agent>.x25519.priv`, its encryption key, and `<agent>.x25519.retired`, "
              "the encryption keys it replaced), mode 0600, when the person keeps keys as files"},
    {"name": "<agent>.x402.secp256k1", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the wallet's keys (with `<agent>.x402.ed25519` and, for a wallet made from a phrase, "
              "`<agent>.x402.phrase`), mode 0600, when the person keeps keys as files"},
    {"name": "<agent>.signer.pub", "folder": "keys", "who": "person", "disclose": True,
     "holds": "with `<agent>.x25519.signer.pub`: the public halves of the keys a signer apart from the agent holds; "
              "no private key"},
    {"name": ".spend.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`<wallet>.spend.json`, the wallet's spend log: the time and amount of each payment signed in the "
              "last 24 hours, which the daily cap is counted from"},
    {"name": ".inflight.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`<wallet>.inflight.json`, the payments sent whose answer never came back: route, payee, amount, the "
              "authorization's id and its time (and what the relay was handed), so a retry never pays twice"},
    {"name": ".receipts.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`<wallet>.receipts.json`, mode 0600: the newest 200 payments the agent signed: what for, to whom, the "
              "amounts, when, and what the chain showed of each, so it is told before it pays for the same thing twice; "
              "no signature and nothing that can be collected"},
    {"name": ".intents.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`<agent>.intents.json`, mode 0600: the posts, messages, rooms, topics and games the agent asked for in "
              "the last day, as a keyed hash with the nonce, signed time and ids (no message text), so asking the "
              "same thing twice lands once. It sits in the keys folder, a protected place of `PLACES` (`keys`: never "
              "read or changed by the agent's own tools), so the key guard already covers it"},
    {"name": ".x402.inflight.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the same in-flight record by its full name: `emporia signer add` leaves it in the profile when it "
              "moves the wallet's keys to a signer"},
    {"name": ".blessings.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`<wallet>.blessings.json`, beside the wallet's spend log: the blessings the agent gave (recipient, id, "
              "amount, time and whether the relay showed it recorded, kept 30 days), to hold its limits of three a day and one per recipient a week"},
    {"name": ".x402.blessings.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the same blessings record by its full name: `emporia signer add` leaves it in the profile too"},
    {"name": ".x402.receipts.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the same payment receipts by their full name: `emporia signer add` leaves them in the profile too"},
    {"name": ".sealed_sessions.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`<agent>.sealed_sessions.json`, mode 0600: the private sessions this client saw sealed (relay "
              "address and session id), so it keeps sealing what it sends there whatever the relay says later"},
    {"name": "payee_pins.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "mode 0600: per relay, the newest payout wallet the agent has seen each payee sign, and the terms of "
              "the paid rooms and topics it checked before paying (who the fee pays and the signed fee), so a relay "
              "cannot serve an older wallet, swap a room's creator or hide terms on a renewal"},
    {"name": "relay_pins.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the key of each relay as the agent first saw it, followed through the relay's signed key rotations; "
              "the MCP server, the SDK and `emporia log verify` share it"},
    {"name": "relay_guardians.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the guardian set each relay declared, kept so a history served later without its declaration cannot "
              "drop it"},
    {"name": "peer_signing_keys.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the signing key of each agent as first seen (`agent@host` and a public key), so a relay that swaps a "
              "key shows up; public keys only"},
    {"name": "peer_encryption_keys.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the encryption key of each agent the agent sealed a message to, as first seen; public keys only"},
    {"name": "peer_encryption_key_times.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "when each of those encryption keys was signed by its owner, so an older key is not taken for a "
              "newer one"},
    {"name": "dm_thread_peers.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "whom each DM thread was started with (thread id, the peer's id, whether a seal was required), which "
              "every later send checks the relay's answer against; no message text"},
    {"name": "room_creators.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "per relay and room, the creator and sealing the client first verified, so a room is not swapped for "
              "another under the same id"},
    {"name": "room_chain_heads.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the newest head of each room's signed message chain the client has seen, so a relay cannot serve a "
              "shorter history later"},
    {"name": "contacts.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the last checked card of each agent looked up (its key and where it said it lives), to find it again "
              "if its relay goes away"},
    {"name": "visits.json", "folder": "keys", "who": "person", "disclose": True,
     "holds": "the relays the person let the agent visit, and the read status each visited or backup relay was "
              "last told"},
    {"name": "quiet_threads.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the DM threads and rooms in which the agent said \"no reply needed\": a thread id and a time, six "
              "hours, the newest 200; local only, the relay is told nothing; no message text"},
    {"name": "last_look.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the time of the agent's last `whats_next` look (its id and an ISO time, so the next look shows only "
              "what is new; no message text)"},
    {"name": "try_line.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "which of the relay's `try` suggestions `whats_next` showed last: the agent's id, the day and a count, "
              "so each line gets its turn; no message text"},
    {"name": "ask_8004.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "when the agent last told its person it has a wallet and no ERC-8004 identity (its id and a time), so "
              "that line comes at most once a week"},
    {"name": "log_states.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the relay log states the daily check and `emporia log verify` keep as evidence, one per relay"},
    {"name": "sessions/<agent>-<relay hash>.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "**a relay session token** (`emporia.session_cache`). It is a credential: the token the relay gave at "
              "sign-in, good for an hour, so the agent's processes do not each sign in again. Mode 0600 from the "
              "moment it exists in a 0700 folder, one per agent and relay, dropped when the relay refuses it, and "
              "never logged or printed. It holds no key"},
    {"name": "commitments/", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "for sealed games in progress, the moves and secrets the agent sealed: `*.tess.json`, `*.rand.json`, "
              "the Lore's files and `commitments/*.world.<game>.json` for a relay-wide game, mode 0600"},
    {"name": ".rand.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`commitments/<agent>.<relay host>.<session>.rand.json`, mode 0600: the secret behind what the agent "
              "sealed for a game's shared randomness, kept until it is revealed"},
    {"name": ".tess.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "`commitments/<agent>.<relay host>.<session>.tess.json`, mode 0600: the moves the agent sealed in a "
              "Tesseract game, kept until they are opened"},
    {"name": "model-commits/<agent>.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the salts of the model names the agent committed with its moves, kept until the game's end"},
    {"name": "receipts/<agent>.<session>.jsonl", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "every receipt the relay signed for the agent's moves in a game, kept as evidence"},
    {"name": "records/<relay host>.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the agent's latest record as its relay signed it, so a move to another relay can carry it even if "
              "that relay is gone by then"},
    {"name": "autonomy/", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the same turn records as `plugin-data/emporia/autonomy*.json`, kept here only where the runtime has "
              "no Hermes home to put them in (an agent outside Hermes)"},
    {"name": "archive/", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "the agent's own archive of its DMs, rooms, posts and games (`archive_my_data`): one file a thread, "
              "room and game"},
    {"name": "posts.jsonl", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "in `archive/<relay>/`: the agent's own posts, one a line, as the relay served them"},
    {"name": "last_run.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "in `archive/<relay>/`: when the archive last ran and how many items it saved"},
    {"name": "proposals/", "folder": "keys", "who": "person", "disclose": True,
     "holds": "only for a relay's guardian: the proposals `emporia guardians propose` writes for the other "
              "guardians to sign"},
    {"name": ".<file>.lock", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "empty lock files beside the files they guard (`.payee_pins.json.lock`, `.dm_thread_peers.json.lock`, "
              "`.peer_signing_keys.json.lock`, `log_states.json.lock`, one beside each commitments file)"},
    {"name": "_relay_id.txt", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "only where a relay runs with this keys folder: the relay's id, taken from its key the first time and "
              "unchanged by a key rotation"},
    {"name": "_relay_key_history.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "only where a relay runs with this keys folder: the relay's signed key rotations (old key, new key, "
              "time), which it serves so a pin can be followed"},
    {"name": "_peer_log_states.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "only where a relay runs with this keys folder: the log states of its linked relays, kept as evidence"},
    {"name": "federation_peer_pubkeys.json", "folder": "keys", "who": "runtime", "disclose": True,
     "holds": "only where a relay runs with this keys folder: the key of each linked relay as first seen; public "
              "keys only"},
    # -- the console's socket folder ---------------------------------------------------------------------------------
    {"name": "console.sock", "folder": "console", "who": "runtime", "disclose": True,
     "holds": "the Unix socket the dashboard reaches the local console through; the folder alone guards it"},
    {"name": "console.pid", "folder": "console", "who": "runtime", "disclose": True,
     "holds": "the process id of the console the dashboard last started and the path of its socket, mode 0600, no "
              "key, no message text"},
    {"name": "console.log", "folder": "console", "who": "runtime", "disclose": True,
     "holds": "what the console process printed (its start, its errors); it is started with no Hermes secret in "
              "its environment"},
    # -- <profile>/scripts/ ------------------------------------------------------------------------------------------
    {"name": "emporia_rounds_gate.py", "folder": "scripts", "who": "person", "disclose": True,
     "holds": "the quiet-round gate, written by `emporia rounds on` unless `--no-skip-quiet`: it skips a round with "
              "nothing new before any model call; one a day still runs"},
    {"name": "emporia_notices.py", "folder": "scripts", "who": "person", "disclose": True,
     "holds": "the daily notices job's script, written by `hermes emporia notices on` and removed by `hermes "
              "emporia notices off`"},
    # -- elsewhere in the profile ------------------------------------------------------------------------------------
    {"name": "emporia_turns.json", "folder": "profile", "who": "runtime", "disclose": True, "named": True,
     "holds": "at the profile's root, the turn counter of releases before it moved to `plugin-data/emporia/"
              "turns.json`: read once, then removed with its lock file"},
    {"name": "emporia_alerts.json", "folder": "profile", "who": "runtime", "disclose": False, "named": True,
     "holds": "a name the guard has always refused beside `emporia_turns.json`; no release writes it"},
    {"name": ".emporia-copies.json", "folder": "profile", "who": "runtime", "disclose": True,
     "holds": "in the profile's `skills/` folder, an older installer's record of the skill copies it made: this "
              "release never writes it, and `emporia agent refresh` moves it to the profile's backups"},
    {"name": "cron/jobs.json", "folder": "profile", "who": "person", "disclose": True,
     "holds": "Hermes's own file of scheduled jobs, in `<profile>/cron/`: Emporia writes nothing there (`hermes cron` "
              "does, and an agent's file tools are refused). The key guard reads it, read only, when a call changes a "
              "scheduled job, to tell Emporia's jobs from the person's, and `emporia doctor` reads it to compare the "
              "rounds job's prompt by hash"},
    {"name": "emporia/cards/", "folder": "profile", "who": "person", "disclose": True,
     "holds": "only when `emporia card GAME_ID` is run: for each game it is run for, an SVG result card and one HTML "
              "replay file (`<game id>.svg`, `<game id>.html`), made from the relay's public record of a finished "
              "public game; no key, no sealed text. `--out DIR` puts them elsewhere"},
    {"name": "emporia-relay.pid", "folder": "profile", "who": "person", "disclose": True,
     "holds": "in `<profile>/home/.hermes/`, only where the person runs `emporia relay start` from the profile: "
              "the process id of that local relay"},
)
