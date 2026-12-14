# Handoff: rel-cwd (the call's folder)

Branch rel-cwd off rel-fix1 (f5187816). One home: `_common.call_folder(workdir, task_id)`; `key_guard._decide` takes
`task_id` (from `pre_tool_call`, and through the MCP-launch recursion) and computes the folder once, so the six
`os.getcwd()` sites (key_guard 815, config 202, doc_ask 81, hermes 868/1269/786) all receive it as `workdir`.

## Hermes precedence found (tools/terminal_tool.py, file_tools.py)
1. explicit `workdir` (`_resolve_command_cwd`)
2. session record: `get_session_cwd(session_cwd_key(task_id))` = `tool_session_cwd(task_id)`; the key is the session
   key (the task id for cron, delegated-child and device-bound tasks)
3. plan cwd: `overrides.get("cwd") or get_session_cwd(task_id) or config["cwd"]` (`TERMINAL_CWD` / `terminal.cwd`)
4. container backends map or discard host paths (`_is_unusable_container_cwd`, `/workspace`); ssh is coerced
   (`coerce_ssh_remote_cwd`). Not mappable here: fail closed.
file_tools and code execution read the same `tool_session_cwd`, so the folder is applied to every tool.

## Behavior
- Hermes not in sys.modules: "" (the guard's own folder, unchanged). No `tool_session_cwd` (older Hermes): unchanged.
- local backend: folder as above, `~` expanded, made absolute; equal to getcwd gives "".
- non-local backend, or any read that raises: the profile home (relative words and globs read as possibly inside it;
  same verdict as `workdir=home`, so a plain read stays allowed and a write, rm or copy-out blocks).
- `cd -`, `popd`, bare `pushd`, `cd $OLDPWD`, bare `cd`: `_common.UNKNOWN_CD`; relative words are also read in the
  profile home and `~` (`_variants`, `_bases`, `_statement_bases`).

## Checks
Probe `/tmp/claude-10000/bld-cwd/probe.py` (OLD=rel-fix1 plugin): 12 write/rm/cp rows red at rel-fix1 (session folder =
home, raising, container, override, config, tilde); all green at head. Corpus (31803 rows) vs rel-fix1: 0 differ.
Install scan safe/71. ruff clean. Linear-time probe of UNKNOWN_CD: milliseconds at 100k chars.
int-217 "plug*" DELIBERATE rows: unchanged when no session folder is a place (no Hermes, or a work folder); with a
session folder that is the home they now block, as intended.

## Doubts
- The folder is applied to every tool including execute_code (Hermes reads tool_session_cwd there too; not verified per path).
- Container backends: relative words are read in the home even when the container never sees the host home.
- Tests were not run (no pytest by rule); the probe mirrors them.
