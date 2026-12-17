"""The rows of Emporia's own CLI the key guard judges (the content of key_guard._PERSON_ONLY, _SENSITIVE, _RELAY_CONTROLS,
ACCESS_ACTS, _TEMPLATE_CMD and _RELAY_MODULES, moved here unchanged and now data only).

A row is (command, actions, level, rule_id): the command word, the words that make it that kind of command, who answers
(block: only the person; ask: the person's yes), and the rule id whose message the answer carries. scripts/record_emporia_tree.py
reads these rows against the recorded command tree of the runtime's parser (emporia_tree.json) and writes where each action word
stands (path, option, operand, value, self or bag); guard_rules.EMPORIA_ROWS is that table, one row per action.

hermes plugins disable emporia (turning the plugin off) is a row of the Hermes side (guard_rules.hermes_rules), not of Emporia's CLI.

No imports, no functions: a row is read by whatever needs it.
"""

PERSON_ONLY = (
    ("wallet", ("backup", "mainnet", "release")),
    ("wake", ("closed", "direct", "open")), ("rounds", ("on", "off", "pause", "resume")),
    ("features", ("on", "off")),
    ("notices", ("on", "off")),
    ("template", ("lab_reviewer", "lab-reviewer", "player", "scribe", "host", "spectator", "plain", "save")),
    ("keys", ("drill",)),
    ("home", ("here", "nomad", "visit")),
    ("wallet", ("accept", "address")), ("visits", ("policy", "allow", "forget")),
    ("dms", ("on", "unblock", "topics", "any")),
    ("agent", ("init", "connect")), ("operator", ("ungroup", "release-label")),
    ("guard", ("turn",)),
    ("agent", ("mark-job", "unmark-job", "clear-lessons", "revert", "self-change", "drop-job", "unattended-spend-cents")),
    ("setup", ("rounds", "template", "playbook", "wake")),
    ("relay", ("host", "rotate", "remove", "suspend", "unsuspend", "seed", "restore")),
    ("agent", ("delete", "rotate", "recovery", "recover", "about", "settings", "link-8004", "unlink-8004", "register-8004",
               "set-8004-wallet", "update-8004-image")),
    ("lab", ("create", "announce")),
    ("guardians", ("key", "set", "propose", "sign", "apply")),
    ("signer", ("serve", "start", "stop", "host", "add", "remove", "policy", "pending", "approve", "deny", "alerts", "backend",
                "backup", "restore")),
)

SENSITIVE = (
    ("setup", ("agent", "relay", "dashboard", "hermes", "setup")),
    ("update", ("emporia", "hermes", "update")),
    ("role", ("marketplace", "developer", "both")),
    ("identity", ("store", "link")),
    ("wallet", ("create", "import", "store", "register", "limits")),
    ("relay", ("use", "move", "backup", "link", "unlink", "access", "members", "config", "upgrade", "update", "owner-key", "preflight",
               "stop", "restart", "start")),
    ("games", ("on", "off", "migrate", "prune")),
    ("visits", ("deny",)),
    ("dms", ("off",)),
    ("operator", ("label",)),
    ("agent", ("leave", "refresh", "playbook", "x-claim", "x-link", "inbox-clear", "repairs")),
    ("quickstart", ("quickstart",)),
    ("house", ("create",)),
    ("setup", ("log",)),
)

RELAY_CONTROL = (("house", ("run", "start", "stop")), ("operator", ("snapshot", "expedition")))

#: Any operand but these after the command: template NAME (only template and template list are an agent's) and
#: relay modules in every form but list.
ANY_BUT = (("template", ("list",), "block", "emporia.person_only"), ("modules", ("list",), "ask", "emporia.sensitive"))

#: agent access ... --m|--u|--c (an option that starts with one of these, after the word access): person-only.
ACCESS_PREFIXES = ("--m", "--u", "--c")
