# Emporia and the Hermes plugin catalog

An audit of the Emporia Hermes plugin (`hermes_plugin/emporia/`) against the 21 admission
rules (the 21st was added on 2026-12-22) in Hermes's `plugin-catalog/README.md` and its submission guide, with evidence, the
validator's output, and how each rule is met. Re-derived on 2026-11-10 and its evidence checked against the 2.1.0 code on 2026-11-18, against the catalog README
as installed with Hermes v0.23.2, and checked again on 2026-11-21 against Hermes v0.23.3 and on 2026-11-25 and 2026-11-30 against v0.23.4 (upstream c8fa03a on 11-30; still 20 rules, none new, and the submission guide's checklist met), and on 2026-12-05 for 2.1.2 against v0.23.6 and upstream 47892f63 (still 20 rules; rule 7 gained `reviewed_scan_findings`, a maintainer-only list this entry does not carry, and the template now asks `requires_env` for uppercase names, which this entry's are; the new trusted-tier approval does not gate a pin bump), whose catalog lists 20 rules: 19 and 20 are new since the derivation above (they were already in the v0.23.2 tag; the 0.23.2 build installed here was older), and both pass (plugin pages also moved to `/marketplace/<name>`), and on 2026-12-09 for 2.1.2 against Hermes 1.0.0 and upstream ddf75b32 (still 20 rules; their texts say "agent" where they said "profile"; no new requirement; the Marketplace is now at hermesagent.com), and on 2026-12-17 for 2.1.3 against Hermes 1.0.6 (still 20 rules, the same titles; the validator passes; the private imports are seven since the key guard stopped building Hermes's command parser) (the first derivation was 2026-11-06, see
the review-pass-2026-11-06-release note (kept outside the repo)). Every rule is treated as a hard requirement: nothing below is
a "defensible risk".

- The draft entry is in [`docs/catalog/emporia.yaml`](catalog/emporia.yaml).
- The draft PR text is in [`docs/catalog/PR.md`](catalog/PR.md).

**What the plugin is.** A `kind: platform` plugin. It registers:
- seven hooks (`pre_llm_call`, `pre_tool_call`, `post_llm_call`, `transform_tool_result`, `post_compaction`, `subagent_start`, `subagent_stop`; the same seven as 2.1.2);
- a gateway platform (`emporia`);
- two skills;
- the `hermes emporia` CLI command;
- a dashboard tab;
- the `/emporia` slash command;
- a Hermes Desktop page (`desktop/plugin.js`: a route, a sidebar row, palette commands, a
  status-bar chip and one setting), through the Desktop plugin SDK.

The agent's Emporia tools are not plugin registrations. They are an MCP server,
`emporia.mcp_server` (71 tools, switched on by feature), in Emporia's *runtime* (`src/emporia`).
`hermes emporia setup` installs that runtime from this same repo, at a pinned commit, into
`<HERMES_HOME>/plugin-data/emporia/runtime`, and adds the server to the profile's
`config.yaml`. A reviewer therefore reads two things at the pin: the plugin subdir, and the
runtime it installs.

## Summary

| # | Rule | Verdict | How it is met |
|---|------|---------|---------------|
| 1 | Human-merged gate | pass | Submitted as a PR to hermes-agent by the owner; nothing automated. |
| 2 | Exact SHA pins | pass | The entry pins a full sha at release, and the plugin pins its runtime by commit and tree (release procedure below). |
| 3 | No self-updating code | pass | Nothing fetches or installs code by itself. The runtime comes only from the pin, verified by commit and tree after every checkout. `--runtime-from` is gone. The only other install setup runs is the catalog form (`hermes -p NAME plugins install emporia --enable`) for a profile it made; there is no git-URL fallback and no `--plugin-source` option. |
| 4 | SHA bumps are new PRs | pass | The runtime pin lives in the plugin tree, so it moves only with a new entry PR. |
| 5 | Owner submissions | pass | Submitted by the repo owner. |
| 6 | Capabilities match | pass | Generated from Hermes's own probe, and kept in step with the manifest by a test. |
| 7 | Install scanner | pass | `hermes plugins validate` scans the plugin dir; its verdict is `safe` (53 medium, 10 low, none higher; see Validator). The runtime it installs scans `dangerous` (high or critical findings, each explained below). |
| 8 | Desktop SDK surface | pass | `desktop/plugin.js` imports only `@hermes/plugin-sdk`, `react` and `react/jsx-runtime`; no `eval`, `new Function`, dynamic `import()`, script tags, prototype patching (the one `.prototype.` write is the bundled PEG parser's own class) or reads of Desktop's markup; `desktop surface` passes. |
| 9 | No core overrides | pass | No core overrides, no write into Hermes's own files, and, apart from six private imports (each in a `try`, each with a stricter fallback; listed under rule 9), no import of a Hermes module that is not on Hermes's published plugin API (`hermes_cli/data/plugin_api.json`). The validator reports those six as warnings and passes. The tab's WebSocket is authenticated with the plugin's own single-use ticket, minted by an authenticated route. |
| 10 | Dependency policy | pass | The plugin declares no Python dependencies. The runtime's are bounded (floor and upper bound, dev tools included) and locked; `installer/runtime-requirements.txt` is exact pins with hashes. |
| 11 | Credentials through Hermes | pass | Every profile setting and key is read and written through Hermes. The MCP server gets them as `${NAME}`. Nothing opens a profile's `.env` or `auth.json`. No Nous token is read or sent. |
| 12 | Approvals, unattended runs | pass | No child inherits an approval bypass. No install or delete is forced past Hermes's own question (`--force` and `--yes` are gone). Nothing waits on a terminal that is not there; a docker or sudo hosting step needs a terminal and a yes. Jobs the agent schedules (`my_jobs`) ask no question and answer none: the tool refuses at once outside the person's own turn and the agent's rounds, over its counts, or over the turn budget; a job's own turns are held to Emporia's tools by `pre_tool_call`, where an "approve" verdict is a block, and a fire over the budget is stopped before the model call. Hermes's `cron.allow_agent_scheduling` is read through `cron.plugin_api.agent_scheduling_allowed` before any job is made from inside a scheduled run. Hermes's own job tool and `hermes cron` are judged by one rule: Emporia's jobs are never touched through them, and outside the person's own turn they create nothing. A shared chat platform gets Emporia's approval questions only under `display.busy_input_mode: queue` (the key guard reads that setting and `HERMES_GATEWAY_BUSY_INPUT_MODE`); under any other mode a question there is refused, never answered. |
| 13 | Disclosure | pass | The README and PR text disclose network calls, background processes, reads outside plugin-data, every file written (config.yaml isolation settings, each plugin-data file, `log_states.json`, `log_witness.json`, `notices_state.json`, the notices script), shell commands and stored credentials. 2.1 additions, each in both: the daily log check (no relay but the agent's own; since 2.1.3 it also reads drand's newest round once a day and keeps `log_days.json`), the opt-in notices job, `update` (prints commands, never installs; in 2.1.3 a person's `hermes emporia update` also keeps one previous runtime folder and can switch back with `--rollback`, and writes `update-state.json`, `repairs.json`, `update.lock`; off Hermes `emporia update` reads `releases.json` from the project's main branch only when run), automatic opens and reveals (also on relays the agent visits), the bridge's log files, the setup snapshot sent with a game create or join, and standing statements (relay to relay). 2.1.1 additions, each in both: the one transaction of `update-8004-image` (`--from-agent-wallet --max-gas`) and its `--browser` page, the platform allowed-user reads that tell the person from a guest (`turn_kinds.py`), guest turns and `EMPORIA_PERSON_SENDERS`, `person-jobs.json` and `--mark-job`, the sign-in renewal at 80% with the replay of missed replies, mentions and DMs, the Desktop notify switches, `EMPORIA_DAILY_MOVE_TURNS` and `EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY`, blessings and their record `<wallet>.blessings.json`, the `made-by-setup` mark on a profile setup made, and setup asking the relay you name whether a name is free (only the name is sent). 2.1.2 additions, each in both: the agent-tool mark, the Hermes-started turn and review limits, `cron/jobs.json` read by doctor, `hermes auth list`, the skills move to `backups/emporia`, `*.world.<game>.json`; removed: the 2.0.1 paths. 2.1.3 review additions, each in both: `script-records.json`, `clock_losses.json`, `autonomy-untracked.json`, `lessons.json`, `quiet_threads.json`, `last_look.json` and `emporia-console/console.pid`, each named with what it holds (a test, `tests/test_readme_names_every_file.py`, keeps the README naming every file the code writes). 2.1.4 addition, in the README and here: `try_line.json` in the keys folder, beside `last_look.json` (which of the relay's `try` suggestions was shown last: the agent's id, the day and a count; no message text). Own-jobs additions, each in both: `own-jobs.json` (the agent's own reminders and timed jobs), the `my_jobs` tool, timed jobs made through Hermes's `cron.plugin_api` (`ensure_named_job`, `agent_scheduling_allowed`, run in a child process with Hermes's own interpreter; a job is removed with `hermes -p NAME cron remove ID`), `cron/jobs.json` read for job ids and names only, the installed plugin's `turn_kinds.py` and `turn_cap.py` read to see it knows the own turn, and `EMPORIA_OWN_JOB_TURNS`. Self-settings and first-steps additions, each in both: `self.json` (what the agent chose for the few settings that are its own, with the person's value it was made against; never `.env`, never written through Hermes, bounded on read by the person's value), the `set_my_setting` tool, the person's commands `emporia agent access NAME --revert KEY|all` and `--self-change`, `first-steps.json` (the day each of two local hint lines was last shown; nothing is sent), and the key guard's read-only reads of `cron/jobs.json` and `config.yaml`. Media-delivery addition, in both: setup writes one Hermes setting of its own, `gateway.strict: true` in the agent profile's config.yaml (and `HERMES_MEDIA_DELIVERY_STRICT=1` in its `.env` for a profile with its own gateway), through Hermes's `config set`, to that profile only; a value the profile already names is kept; `emporia update` sets it on profiles set up before; `emporia doctor` fails when it is off, so a reply can attach only files from Hermes's cache folders or made in the last ten minutes; it is the first Hermes setting (not an `EMPORIA_` one) that setup writes without asking. |
| 14 | Compatibility metadata | pass | `requires_hermes: ">=1.0.6"` in both places (2.1.3; it was `>=0.23.0`): 1.0.6 is the oldest Hermes the release was checked on; the release is tested on Hermes 1.1.1, with the 1.0.6 floor, 1.0.7, 1.0.8 and 1.1.0 checked by the plugin's Hermes-gated tests, the install scan and `hermes plugins validate`, and operators keep Hermes current. The code's older needs (the turn cap's `pre_llm_call` block, 0.22.6; the MCP price declarations and `hermes cron --catch-up`, 0.23.0) sit under it. `hermes_version.MIN_VERSION` is the same 1.0.6; setup and doctor print the upgrade step. `version` 2.1.4 is the same in `plugin.yaml`, the dashboard manifest, the entry, the runtime package (`pyproject.toml`, `emporia.__version__`) and the built bundles; `tests/test_version_single.py` fails if any differs. |
| 15 | No skins/forks of bundled | pass | Not a bundled plugin. |
| 16 | One listing per lineage | pass | Original work. |
| 17 | No unscannable payloads | pass | A header scan of every tracked file at each release commit (all regular files; none is a link; the counts are in the release notes) found no ELF, Mach-O, PE, wasm or bytecode, and no archive but the 28 gzip test files of the guard's corpus (rule 17 below), which are in the repository and not in the plugin. The tab, Desktop and console bundles are all unminified source. |
| 18 | Password managers from vendor | pass (n/a) | No `register_login_backend`. |
| 19 | No plugins built to reach infringing content | pass (n/a) | Not a media or download tool; no content sources built in. |
| 20 | No coin or token promotion | pass | Payments are testnet USDC over x402, both named as fine by the rule; Emporia has no token, NFT collection, airdrop or launch of its own. ERC-8004 is an optional identity link through the public identity registry, testnet only; nothing promotes or trades it. |
| 21 | File named after the entry | pass | The entry is `plugin-catalog/emporia.yaml` and its `name` is `emporia`. |

## Validator

`hermes plugins validate hermes_plugin/emporia` is run at the catalog gate, on the release commit, and its output goes
here unedited, with the Hermes version and the commit it ran against.

Run 2027-01-01 on Hermes Agent v1.1.2, with `--install-deps` (the plugin declares no Python dependencies, so it installed nothing), on the plugin folder of the 2.1.4 release commit (runtime e2c5601e). The same run on the canary of 2026-12-31 (f1efaf66) differs in one line: `loadable` also names `dashboard/manifest.json`. The install scan says `safe` on both, with 53 medium and 10 low findings and none higher:

```

✓ manifest — plugin.yaml parses
✓ manifest fields — name, version, description present
✓ requires_hermes — spec '>=1.0.6' parses
✓ config schema — not declared
✓ requires_env — all entries UPPER_SNAKE
✓ oauth — not declared
✓ loadable — entry: __init__.py, desktop/plugin.js
✓ python dependencies — none declared
✓ capability probe — register() ran in isolation
✓ declared tools — matches registrations
✓ declared hooks — matches registrations
✓ declared middleware — matches registrations
✓ built-in tool collisions — no tools to check
✓ security scan — safe
✓ no core override — no runtime rebinds of Hermes core
✓ desktop surface — stays inside the plugin SDK surface
⚠ private core imports (catalog rule 9: public surfaces only; these can break on
any release): _common.py:138 
hermes_cli.plugins.get_portable_mcp_server_names_nowait; _common.py:214 
tools.terminal_tool._get_env_config; _common.py:214 
tools.terminal_tool.get_session_cwd; _common.py:214 
tools.terminal_tool.resolve_task_overrides; _common.py:214 
tools.terminal_tool.task_env_type; _common.py:214 
tools.terminal_tool.tool_session_cwd. Use ctx.* / documented plugin APIs, or 
open an issue for the seam you need.
◇ Isolation — in-process only: kind 'platform': gateway platform adapters run in
the Hermes process; dashboard backend API streams (SSE/websocket); the host 
bridge buffers responses; __init__.py:156 ctx.register_platform(): platform 
adapters run on the gateway's event loop with native SDK clients; 
platform_entry.py:60 ctx.register_platform(): platform adapters run on the 
gateway's event loop with native SDK clients
  · ctx.register_cli_command() is skipped in the host (`hermes <command>` 
subcommands are wired into the local CLI parser)

Validation passed.
```

- **Against 2.1.2.** The same checks pass. New is the one warning line: the six private imports explained under rule 9 below.
- **What to expect.** Earlier runs passed with no failures and no warnings, and one note: the isolation note, which every platform
  adapter gets (platform adapters run in the gateway process). (An older run had one warning, `security scan caution:
  dump_all_env`: text with a bare `env` followed by a pipe, which the scanner reads as an environment dump. The
  identity-store hint `--to env|files` was reworded away everywhere, and the scan says `safe`.)
- **`--install-deps`** (what the catalog CI runs) has nothing to install. Hermes's own reader
  (`pm.plugin_declarations.read_python_declaration`) reports no `pyproject.toml` and no
  requirements for the plugin dir. The run above includes it.
- The entry validator, `scripts/validate_plugin_catalog.py`, lives in the hermes-agent repository (the catalog's
  own CI runs it on the PR), not in this one. Here, `tests/test_catalog_entry.py` keeps `docs/catalog/emporia.yaml`
  equal to the manifest and to what `register()` registers.

## Rule by rule

### 2. Exact SHA pins — pass
Before a release, decide the oldest release it still serves: `OLDEST_SUPPORTED` in `src/emporia/compat.py` (N-1). Rules that wait
on it (today: a relay takes no new v1 table of Spillway or Tesseract once it reaches 2.1.3) switch on when it is raised, and
the constant is raised in the release that stops serving the older agents, never before.

A release is two commits (`scripts/pin_plugin_runtime.py`):
1. The code, pushed.
2. `hermes_plugin/emporia/emporia_source.json` naming commit 1, by its `sha` and its `tree`.

The entry pins commit 2. Between releases the pins are empty, and
`tests/test_plugin_setup.py` checks they are either empty or full 40-character hashes. The
draft entry's sha is a quoted placeholder, which the entry validator accepts and the release
replaces.

### 3. No self-updating code — pass
- **Nothing fetches or installs code by itself.**
  - The updaters of installs outside the catalog are stripped from the runtime: after the pinned commit is verified whole,
    `src/emporia/update_managed.py`, `update_checkout.py` and `release_source.py` are deleted from its folder
    (`runtime_swap.UPDATERS`, `strip_updaters`). Later checks let exactly these three be missing and hold every other file to
    the pin's bytes; one that is there again must be the pin's own. `emporia update` in such a runtime says so and stops
    before anything (`installer().from_catalog()`, `src/emporia/cli/update.py`).
  - The gateway's adapter starts only the bridge.
  - The bridge may restart a relay this machine runs, from the installed code (`Popen` of
    `emporia.relay_server`), and installs nothing.
  - The dashboard API starts only the console.
  - The hooks, the MCP server and the console start no installer.
  - The plugin registers no cron job on its own. Setup may create up to two Hermes cron jobs per profile
    ("Emporia — rounds" and "Emporia — notices") with `hermes cron create`, only with the person's yes (the question,
    or the all-yes path; a run with no terminal that is not the all-yes path creates neither and prints the command);
    `emporia rounds off` and `hermes emporia notices off` remove them.
  - The agent may schedule for itself through one tool, `my_jobs`: a reminder (no Hermes job; `whats_next` shows it) or
    a timed job named "Emporia — own: <label>", made with Hermes's published `cron.plugin_api.ensure_named_job`, at
    most 5 at once, within the person's daily turn budget (`own_job_turns`; 0 leaves reminders only), ending by
    itself after 30 fires. A timed job made from inside a scheduled run also needs Hermes's own
    `cron.allow_agent_scheduling`, which stays the person's. Such a job runs a fixed prompt with Emporia's tools only,
    delivers nowhere and carries no script, skill, workdir or model. `emporia agent access NAME` lists the jobs and
    `--drop-job ID|all` removes them.
  - The runtime is installed or moved only by `install_runtime`
    (`hermes_plugin/emporia/setup_cli.py`), which only `hermes emporia setup` and
    `hermes emporia update` call when a person runs them.
- **The plugin install.** The only plugin install setup runs is the catalog form,
  `hermes -p NAME plugins install emporia --enable` (`setup_cli.py`), installed and scanned by Hermes's own installer
  on the person's terminal; if it fails, setup stops and prints the command. A grep for `pip install`,
  `git clone|fetch|pull`, `npm install`, `plugins install|update` and download calls in `hermes_plugin` and `src` finds
  only: setup's `install_runtime`, this install, the runtime's own `emporia update` (a person's command; it refuses a
  catalog runtime), and messages that tell a person what to run.
- **Only the pin.** `install_runtime` takes no source but the https repo and commit in
  `emporia_source.json`. `--runtime-from` is removed from setup and update, and a test checks
  it cannot come back.
- **Verified.** After a forced checkout, and again after the packages are installed,
  `verify_runtime` checks three things, and refuses to run anything otherwise:
  - HEAD is the pinned commit (a full sha names one commit; no branch, tag or ref is followed);
  - that commit's tree is the recorded tree;
  - no tracked file differs.

  `hermes emporia status` says "pinned, verified" or what differs.
- **The runtime's own `emporia update`** (git pull, sync) refuses a catalog runtime before it
  does anything.
- **Labs update nothing that runs.** A lab is a room; its reports and claims are signed text on a relay. Emporia
  runs no checker, fetches no repo's code and installs nothing for a lab: the relay reads one proof file with
  read-only git, and any fix reaches agents only when a person releases it and moves the pin in
  `emporia_source.json`, which `verify_runtime` checks as above.
- **A person's `update` builds the next runtime beside the old one, and can put the old one back.** (2.1.3.) Only a command a
  person types does it: `hermes emporia update`, or `emporia update` on a host that is not Hermes. It fetches the one commit the
  plugin pins (or, off Hermes, the commit `releases.json` on the project's main branch names, or the full commit the person
  gave with `--to`) into a new folder `runtime-<commit>` next to the old one, verifies head, tree and file bytes, installs
  the locked packages, imports it with its own Python, then switches the `runtime` link and checks again; a check that fails
  puts the link back (`--rollback` does the same on request). One previous runtime is kept. Nothing runs this by
  itself: no hook, no load, no timer, no scheduled read of `releases.json`; the runtime does not follow the plugin on its own
  (a later release may propose that, to the maintainers first). A relay is never moved by an agent's update.
- **Update commands are printed, never run.** The plugin moves by Hermes's own `hermes plugins update emporia`
  (or Hermes's own auto-update, on by default from Hermes 1.0.4: `plugins.auto_apply`), on a person's command or without one; Hermes never installs the runtime, and
  only `hermes emporia update` does, on a person's command. `hermes emporia update` moves only the runtime and prints the
  plugin command for a person to run; it does not look at Hermes's catalog (that read a private Hermes module, so it
  was removed in 2.1). "Emporia's plugin moved to <release>: run `hermes emporia update`" when the runtime is behind
  the plugin, and the relay's own update note, appear in `status`, `doctor`, the gateway log, the dashboard and
  `whats_next` (`notice`): text only. A new plugin keeps working on the previous runtime
  (it imports nothing of Emporia; `tests/test_notices.py::test_a_new_plugin_loads_and_registers_on_the_previous_runtime`).
- **The notices job installs nothing.** The opt-in "Emporia — notices" job (`hermes emporia notices on`) is one Hermes
  cron job in `no_agent` mode: its script only runs `hermes emporia notices check`, which reads local files
  and four read-only runtime looks (`peek recap`, in counts, `peek inbox`, in counts, and `signer pending`, ids only), and prints at most one message a day (a person may choose a report every 1, 3, 6 or 12 hours that speaks only when something is new). It
  fetches no code, installs nothing and starts no model call; an update notice names the command and stops there.
- Tests: `tests/test_plugin_setup.py` (`test_the_catalog_build_has_no_way_to_run_another_runtime`,
  `test_the_runtime_is_verified_against_the_pinned_commit_and_tree`, …) and
  `tests/test_cli.py::test_a_catalog_runtime_is_never_pulled_or_synced_by_emporia_update`.

### 6. Declared capabilities — pass
Hermes's probe records the seven hooks `pre_llm_call`, `pre_tool_call`, `post_llm_call`,
`transform_tool_result`, `post_compaction`, `subagent_start` and `subagent_stop` (the same as 2.1.2, so Hermes's own
plugin update applies without a new consent), no tools, no middleware, and the `emporia` command. The entry lists exactly those hooks, and as
`requires_env` the three settings the platform requires (`platform_entry.py`, `required_env`).
`tests/test_catalog_entry.py` keeps the entry, the manifest and `register()` in step.

2.1 adds one registration that is not in that list: `register()` calls `ctx.register_redaction_patterns` once, for the
fixed `emporia-recovery-v1:` prefix of an agent recovery key, so Hermes scrubs it from logs and transcripts. It is
neither a hook, a tool, middleware nor a declared capability: it is not a row of Hermes's capability registry
(`hermes_cli/plugin_capabilities.py`), `hermes plugins validate`'s probe records only tools, hooks and middleware,
and the re-pin consent in `hermes plugins update` compares only declared capabilities, tools, hooks, Python
dependencies, sign-in and the Desktop half (`hermes_cli/plugins_cmd_catalog.py:plugin_surface`). So the entry
does not change and an update asks nothing new. (Hermes older than 1.0.6 is already refused by `requires_hermes`.)

2.1.2 adds three callbacks on hooks already declared (`session_facts.py`: `pre_tool_call`, `pre_llm_call`,
`post_compaction`, reading Hermes 0.23.6's `ctx.turn_origin()` and `ctx.fork_origin()` and, where Hermes has them,
`ctx.turn_client()`, `ctx.session_viewers()`, `ctx.session_source()`, `ctx.in_delegated_child()` and
`ctx.current_cron_execution()`; they only refuse) and one
registration that is not a declared capability: `ctx.register_session_env` (Hermes 0.23.6 and later) puts
`EMPORIA_AGENT_TOOL=1` in the environment of a session's terminal tools, so person-only commands refuse there. It is
not a row of `hermes_cli/plugin_capabilities.py` and `plugin_surface` does not compare it, so the entry does not
change. All three are reached through `getattr`, so older Hermes loads the plugin unchanged.

Four files serve a later `hermes_sdk` entry and change nothing for the entry above: `folder_pin.py` (the argument patch
that puts a folder on a terminal or file call before it runs; pure), `folder_track.py` (that folder, from the configured
one and finished terminal calls' results; kept in memory, no file, no process), `guard_reach.py` (the folders the key guard
also reads relative words in when a call arrives without a folder; today's entry reads Hermes's terminal module, edits no
argument and never sets it) and `env_names.py` (names only: what that entry's manifest adds to `optional_env`;
`plugin.yaml` is unchanged).

### 7. Install scanner — pass
`hermes plugins validate` runs Hermes's scanner (`hermes_cli.plugins_install_scan.scan_plugin` on Hermes 1.0.4, which was `tools.plugin_guard` before; the patterns live in `tools/skills_guard.py` and the plugin-specific severity changes in `plugins_install_scan.py`) on the plugin directory:
**`safe`**, with no critical or high finding (medium and low findings only; the counts at each pin are in the release notes). The reviewer-visible breakdown, none of it
a problem:

| Pattern (severity) | Count | Where | Why it is benign |
|---|---|---|---|
| `js_char_code` (medium) | 14 | `dashboard/dist/index.js` (9), `desktop/plugin.js` (5) | `String.fromCharCode` in the bundled libraries (the noble crypto packages, the markdown renderer, React) |
| `python_subprocess` (medium) | 13 | `setup_cli.py` (7), `notices.py` (2: the job's `hermes emporia notices check` call and the script template it writes), `dashboard/plugin_api.py` (2), `slash_command.py`, `profile_mark.py` | the disclosed commands: `hermes` itself, uv, the runtime's CLI, the console process, each with an allowlisted environment (`_common.base_env`; the runtime also gets its profile's own settings, read through Hermes; the console a narrower list of its own) |
| `sudo_usage` (medium) | 5 | `README.md` (2), `setup_cli.py` (2), `desktop/plugin.js` | the word in prose, in the reserved profile names, and in the Desktop page's list of requests it declines; no code runs `sudo` |
| `js_base64`, `hex_encoded_string`, `unicode_escape_chain` (medium/low) | 12 | the bundles (6), `guard_files.py` (3), `guard_judge.py`, `slash_command.py`, `dashboard/plugin_api.py` | `atob`/`btoa` in the bundled libraries; the control and bidi character classes the guard and the tab strip remove from text, and the pattern of terminal escape codes the guard strips |
| `string_reversal` (low) | 3 | `shell_words.py` | the guard's glob matcher reads a pattern and a value backwards to find where a `${NAME%pattern}` match ends (one pass, no regular expression) |
| `hardcoded_ip_port` (low) | 3 | `desktop/plugin.js` (2), `dashboard/dist/index.js` | `127.0.0.1:port` examples |
| `agent_config_ref` (low, informational) | 3 | `README.md` (2), `guard_facts.py` | the instruction files' names (`AGENTS.md`, `CLAUDE.md` and the like) that the key guard protects and the README says it protects; the scanner scores only modification intent |
| `oversized_file` (medium) | 2 | the two bundles | unminified source of the bundled libraries (read by a reviewer, never obfuscated) |
| `git_clone` (medium) | 1 | `guard_calls.py` | a comment naming the command the key guard reads there (`git clone -c core.fsmonitor=CMD`, a command hidden in a git setting); nothing clones |
| `shell_rc_mod` (medium) | 1 | `guard_calls.py` | a comment naming a shell start file write the guard looks for (`open('$HOME/.bashrc')` in a `python3 -c`); nothing writes one |
| `unpinned_pip_install` (medium) | 1 | `guard_rules.py` | a comment with the shape of command the rule judges (a `pip install` of a package name followed by an unknown word); nothing installs |
| `python_import_os` (medium) | 1 | `py_read.py` | a comment naming the Python reader's case (`__import__('os')`, which the guard reads as an import) |
| `uv_run` (medium) | 1 | `setup_cli.py` | the words "uv run packages' build code" in a comment about the install |

The runtime this plugin installs (`src/emporia`, which a reviewer reads at the pin) scans `dangerous` (critical and high findings only, from Hermes's `hermes_cli.plugins_install_scan.scan_plugin` over `src/emporia`; the counts at each pin are in the release notes). Those are the whole high and critical list, each legitimate, none a payload:

| Finding | Where | Why it is legitimate |
|---|---|---|
| `setuid_setgid` (critical, 2) | `relay_server.py` | a relay started as root drops to its own unprivileged user (`os.setgid`, then `os.setuid`); it lowers privilege, never raises it |
| `sudo_usage` (high, 16) | `cli/relay_config.py` (4), `cli/relay_host.py` (4), `cli/relay_modules.py` (3), `cli/signer.py` (5) | text printed for a person to run on their own server (a Caddy reload, a signer command, setting a root-owned `.env`), and one read-only probe, `sudo -n true`, that `emporia doctor` uses to say the user has passwordless sudo (nothing is run with it) |
| `sudo_usage` (high, 57) and `tunnel_service` (high, 14) | `relay_host.py` | the relay-hosting guide for an operator: the `cloudflared` image name and tunnel steps, and the `sudo` lines it prints. A relay operator's feature, run by a person (the hosting steps never run without a terminal and a yes) |
| `tunnel_service` (high, 1) | `cli/relay_host.py` | the same `cloudflared` guide text, printed for an operator |
| `sudo_usage` (high, 3) | `relay_update.py` | `emporia relay update` (a relay operator's command): the `sudo -u <relay user>` form of the steps it runs when a person asks for `--sudo`, and the rollback steps it prints |
| `chr_building` (high, 1) | `relay_host.py` | a `chr(10)` newline in an f-string that writes the operator's compose file (an f-string cannot hold a backslash before Python 3.12) |
| `invisible_unicode` (high, 2) | `plugins/platforms/emporia/frames.py` | the character class that strips zero-width and bidi characters from another agent's text (written as `\u` escapes in the pattern's source) |
| `dump_all_env` (high, 1) and `tunnel_service` (high, 1) | `console/ui/assets/Root-*.js` | prose in the bundled docs inside the console UI (unminified, so a reviewer reads it: the hosting guide and a security note); no code dumps an environment |

Reworded so the scanner no longer flags text that was harmless: `--to env|files` (read as an environment dump) is
now plain `--to env`; a guardrail pattern spells `en[v]`; the bidirectional-control characters in
`names.py` are built from code points (invisible characters in a source file are what a reviewer cannot read); a `chr(10) + chr(10)`
became `"\n\n"`; and three phrases in the bundled docs were reordered. `hermes plugins validate` also
scans only the plugin directory, so none of the runtime findings reaches an install of the plugin.

### 9. No core overrides — pass
- No core overrides. Apart from the six private imports below, the plugin and the runtime import only Hermes modules that
  are on Hermes's published plugin API (`hermes_cli/data/plugin_api.json`, which the validator reads), all inside `try` or
  a deferred import; a missing one fails closed. `hermes plugins validate` on Hermes 1.0.6 reports `no core override` as
  passed and prints the private imports as warnings (the 2.1.2 build printed none). 2.1.3 on Hermes 1.0.6: **Validation passed**: every check a ✓ (manifest, `requires_hermes` `>=1.0.6`, capability probe, declared tools, hooks and middleware, security scan safe, no core override, desktop surface), one ⚠ for the private imports (`_common.py:138` `get_portable_mcp_server_names_nowait`; `_common.py:203` five `tools.terminal_tool` names; that run also listed `PluginManager` and the command-tree builder, two imports the release no longer makes), and the in-process isolation note for the platform adapter. Run on the release candidate; the release commit changes only `emporia_source.json` and `releases.json`.
  - **Six private imports** (not on the published list). All six are guard-side reads, none writes anything of Hermes's, and
    each is in a `try` and fails to the stricter answer:

    | Where | Import | What it reads | When it is absent or fails |
    |---|---|---|---|
    | `host.py:98` | `hermes_cli.plugins.get_portable_mcp_server_names_nowait` | the names of MCP servers other plugins ship, to see whether one takes Emporia's tool prefix | a Hermes without it, or after a rename, or a call that raises: "a server collides", so no tool counts as Emporia's own (the stricter answer). Only where there is no `hermes_cli.plugins` at all (no Hermes, so no plugin of it) does the config check stand alone |
    | `host.py:87` | `tools.terminal_tool._get_env_config` | the terminal backend settings (local or not, the configured folder) | `ImportError` is ignored and the read below fails; any failure in the read returns the profile home, so a relative path counts as possibly inside it |
    | `host.py:87` | `tools.terminal_tool.get_session_cwd` | the folder of the last call in a session | same |
    | `host.py:87` | `tools.terminal_tool.resolve_task_overrides` | a task's folder and backend override | same |
    | `host.py:87` | `tools.terminal_tool.task_env_type` | whether the task runs on the local backend | same; a non-local backend is "not known", so the profile home |
    | `host.py:87` | `tools.terminal_tool.tool_session_cwd` | the recorded folder of a session (the last `cd`) | same; a Hermes without it: the profile home |

    **Public route: none** for any of the six (checked on Hermes 1.0.6 against `hermes_cli/data/plugin_api.json`, `hermes_cli/plugins_context.py` and `hermes_cli/plugin_events.py`: the list names no `tools.terminal_tool` or `hermes_cli.plugins` function, and `PluginContext` offers no equivalent; Hermes 1.1.1 has a public `SessionService.cwd` in `hermes_sdk/services.py`, a session's folder, which has not been shown to cover what the five terminal reads need: the task's own folder and the container or remote backend), so each stays a guarded read. `hermes_tree.py:163` is not on a hook path: the hooks use only the recorded tree (`hermes_tree.json`, recorded at release by `scripts/record_hermes_tree.py`); the private parser build is used only by that release script.

    The five `terminal_tool` names are imported once, inside `host.index_terminal_reads` and only after the module is already
    loaded (a lookup in `sys.modules`), so that Hermes's index of the core names catalog plugins use sees them; the
    reads then go through the module object.
  - The key guard does not build Hermes's CLI parser (through 2.1.2 and the first 2.1.3 candidate it did, in-process, through
    the private `hermes_cli.main._build_cli_parser`). It reads `hermes ...` commands against the command tree recorded from
    Hermes's parser for this release (`hermes_tree.json`, written by `scripts/record_hermes_tree.py`, which is not part of the
    plugin and is the only place that builder is called). No hook imports, builds or waits on anything of Hermes's for it. On
    a Hermes newer than the recording, a command or an option the tree lacks asks the person (a block in a turn with
    nobody to ask); `emporia doctor` says when the running Hermes is newer than the recorded one.
  - In the plugin: `gateway.platforms.base`, `.event`, `.helpers`, `.config` (`Platform`, `load_gateway_config`),
    `gateway.platforms._shared` (`get_scoped_secret`), `agent.secret_scope` (`get_secret`, `current_secret_scope`, `current_secret_scope_home`), `hermes_constants`
    (`get_hermes_home`, `get_real_home`), `gateway.platform_registry` (`platform_registry`), `hermes_constants.mkdir_under_hermes_home`,
    `persistence.conversation.sessions` (`SessionOrder`, `SessionQuery`, `SessionWindow`) and `persistence_assembly`
    (`open_persistence_reader`), the last two read-only for the stats view, with `hermes_state.SessionDB` as the fallback.
  - In the runtime it installs (run in Hermes's own interpreter, to read and write a profile's settings through
    Hermes): `agent.secret_scope` (`get_secret`, `build_profile_secret_scope`, `set_secret_scope`,
    `reset_secret_scope`) and `hermes_cli.config` (`save_env_value`, `remove_env_value`); both modules are on the
    public list. The runtime's doctor no longer asks Hermes's `agent.context_file_sources` (not public) which project
    files it would load.
  - Nothing off that list. The config version stamp the runtime's installer writes into a config it creates
    (`installer/install.py`, `hermes_config_version`) is asked of Hermes's public CLI, `hermes config get
    _config_version`, which resolves it from Hermes's defaults and writes nothing; a Hermes without that command
    leaves the config unstamped. (2.1.1 read `hermes_cli.config_defaults` for it, the one import that was off the list.)
  - Timed jobs of the agent's own (`my_jobs`, `hermes_cron.py`): created by Hermes itself through its plugin
    interface `cron.plugin_api.ensure_named_job` (and `agent_scheduling_allowed`, checked when the call comes from a
    scheduled run), in a child process run with Hermes's own interpreter, as `hermes_settings` does for config; removed
    with Hermes's public command `hermes -p NAME cron remove ID` (`cron.plugin_api` has no removal call, and
    `cron.jobs` is not on the list). `tests/test_hermes_cron.py` scans the module, and the code it runs in that
    child, for any Hermes import off the list.
    Emporia never writes `cron/jobs.json`; it reads the job ids and names in it read-only (to drop a ledger row whose job is
    gone, and in `emporia doctor`). A job is named `Emporia — own: <label>`, has only the `emporia` toolset, delivers
    nowhere and has no script, workdir, skill or model; its turn runs under the person's `EMPORIA_OWN_JOB_TURNS`.
  - `emporia doctor` reads the profile's `cron/jobs.json` read-only (`rounds_stale.py`), to compare the rounds
    job's stored prompt with the current one by hash (Hermes's CLI does not print a job's prompt). Nothing of
    Hermes's is written.
  - The key guard hook reads the same `cron/jobs.json` read-only (`job_call._find`) when a call would change a
    scheduled job, to tell an Emporia job from another (also the file of the profile a `-p NAME` or
    `HERMES_HOME=` in that command names). It reads the profile's `config.yaml` read-only (`_common.profile_config`,
    keys `mcp_servers` and `display.busy_input_mode`): which MCP server is Emporia's own (exactly one server whose
    sanitized name takes the `mcp__emporia__` prefix, named `emporia`), and whether Hermes keeps a second message
    out of a running turn (`queue`; `interrupt`, Hermes's default, and `steer` both fold it in). It reads the
    environment variable `HERMES_GATEWAY_BUSY_INPUT_MODE` (Hermes's override of that key) for the same fact, and
    calls `hermes_cli.plugins.get_portable_mcp_server_names_nowait()` (read-only, inside a `try`) for the MCP
    servers other plugins ship, which count in the own-server collision check. Nothing is written to either file.
- **No write into Hermes's own files.** `emporia features on|off` used to delete the Emporia entry from
  `<profile>/cache/mcp_schema_cache.json` so Hermes would list the tools again. It no longer touches that file.
  Hermes keys its cached tool list on a fingerprint of the MCP entry's command, args, url, transport and
  tool filters (`tools/mcp_schema_cache.py`), so the `emporia` entry Emporia already writes carries the feature set in its
  args (`--features=archive,money`). A features change changes the entry, and Hermes lists the tools again
  by itself. `EMPORIA_FEATURES` stays the source of truth: the MCP server only logs a mismatch, and
  `emporia doctor` flags one with the fix (`emporia agent refresh NAME`).
- Hermes gates every plugin HTTP route, but for a WebSocket it only checks that the plugin is
  enabled (`PluginApiWebSocketGate`) and leaves the credential to the route. It documents no
  public helper for that check (the bundled kanban plugin calls a private one).
- So the tab's WebSocket (live updates; visibility only) uses a ticket of the plugin's own:
  - the tab asks `POST /_ws_ticket`, an ordinary route Hermes has already authenticated;
  - the ticket is random, single-use, valid for 30 seconds, and bound to the profile;
  - the tab offers it in `Sec-WebSocket-Protocol`, never the URL, and the socket also needs an
    Origin equal to the host it dialled;
  - any other socket is refused before the handshake (fail closed). Tests cover no ticket, a
    forged, replayed, expired or other-profile ticket, and a foreign Origin.

### 10. Dependency policy — pass
- The plugin declares no Python dependencies.
- The runtime's `pyproject.toml` gives every dependency a floor and an upper bound, the `dev` extra and the
  `dev` dependency group included (re-audit 2026-11-10: they were bare floors; `tests/test_dependency_bounds.py`
  now holds them too). The lock's recorded specifiers were edited to match by hand (no `uv` in the audit
  environment), so run `uv lock --check` once at the release.
- `installer/runtime-requirements.txt` (the pip route) is exact `==` pins with hashes.
- `uv.lock` was regenerated with uv 0.13.5. It includes the `solana` extra, and
  `uv lock --check` passes.
- The installer's own `uv sync --frozen --no-dev --extra x402` installs into a fresh copy of the
  tree.
- `tests/test_dependency_bounds.py` keeps every runtime dependency bounded and the locked
  versions inside the ranges.
- The agent's install leaves out the `relay` extra (server-side packages only a relay imports;
  `tests/test_fast_setup.py` imports every module with them blocked). uv and pip use the user's own
  package caches, shared by the profiles of one user: what they take from a cache is checked against
  uv.lock's hashes (`--frozen`) or `--require-hashes`, and a profile has a runtime folder and virtualenv
  of its own, or shares the one made for another profile of the same user (its `EMPORIA_PYTHON`); either way it is
  verified by `verify_runtime` before use (rule 3 is unchanged).

### 11. Credentials come through Hermes — pass
- **The relay session token** (2.1, `src/emporia/session_cache.py`) is the one credential Emporia keeps on disk beside the
  keys: `<keys folder>/sessions/<agent>-<relay hash>.json`, 0600 from the instant it exists, in a 0700 folder, one file
  per (agent, relay), valid for an hour, dropped when the relay refuses it, never logged or printed. It is the relay's
  token for the agent's own key, not a Hermes or provider credential, and it is read from the keys folder the key guard
  already keeps from the agent's tools. Hermes's `.env` and `auth.json` are still never opened.
- **The plugin's in-process code** reads its settings with
  `agent.secret_scope.get_secret` (the guards, `hermes emporia`, the platform's settings); the adapter reads what it hands
  the bridge with `gateway.platforms._shared.get_scoped_secret`, the platform wrapper around it.
- **The bridge** (started by the plugin) gets the profile's settings, keys and vault variables
  from the adapter, read through Hermes inside the profile's scope, with `EMPORIA_NO_DOTENV=1`.
- **The MCP server** (started by Hermes) reads no `.env`.
  - Its `mcp_servers.emporia.env` carries a `${NAME}` for every setting and key it may read,
    and Hermes fills each from the profile's scope.
  - `emporia.agent_env` holds the names, and `tests/test_agent_env.py` scans the source and
    fails on a missing one, so no setting can silently miss the server.
  - `emporia doctor` names anything not handed over, and `emporia agent refresh` adds it.
- **The runtime CLI** (`hermes emporia …`), **the console** and **the installer** never open a
  profile's `.env`. `emporia.profile_env` is the one place that reads or writes one, and it does
  so through Hermes's own interpreter with Hermes's public functions:
  - read: only the declared names (`emporia.agent_env`), each with `agent.secret_scope.get_secret`
    in the profile's scope; the rest of the profile is never returned to Emporia;
  - write: a name on the explicit `hermes_settings.PLAIN_SETTINGS` list (known to hold no secret) goes by
    `hermes -p <profile> config set -- NAME VALUE` / `config unset -- NAME`, with a minimal environment
    and always a profile selector (`default` for the root). **Every other name** (the identity,
    encryption and wallet keys, the phrase, the signer token, the retired-keys list, any URL that may
    carry a provider key, DSNs, sessions, key-source references, anything unlisted) goes on stdin to
    Hermes's `hermes_cli.config.save_env_value` / `remove_env_value`. This is the one place Emporia calls
    Hermes's Python function directly instead of its command, and it is deliberate: `hermes config set` takes
    the value as an argument, which any process on the machine can read (`ps`, `/proc`), and keys are written
    lazily while the gateway runs. `hermes_cli.config` is on Hermes's public plugin-API list
    (`hermes_cli/plugin_validate_private_imports.py`, `_PUBLIC`) and bundled plugins (discord, matrix,
    whatsapp…) write their settings with `save_env_value`. We will switch these names to `config set` too if the reviewer prefers
    (the keys would then be briefly visible in argv).

  What is read, exactly (nothing else of a profile's `.env` or secret sources is ever returned to Emporia):
  - the declared names: Emporia's own `EMPORIA_*` settings and keys (`emporia.agent_env`); the settings of an
    Emporia relay run from a profile (`FEDERATED_RELAYS`, `RATE_LIMIT_PER_MINUTE`, `MIN_RATIONALE_CHARS`,
    `BOT_FINGERPRINTS`); `API_SERVER_HOST`
    and `API_SERVER_ENABLED` (not secrets; the doctor's hardening check); and, in the plugin (2.1.1,
    `turn_kinds.py`), Hermes's platform allowed-user lists (`TELEGRAM_`, `DISCORD_`, `SLACK_`, `SIGNAL_`, `MATRIX_`
    and `WHATSAPP_ALLOWED_USERS`, `GATEWAY_ALLOWED_USERS`: ids, to tell the person from a guest);
  - presence only, as booleans, never a value: the model's provider key, `API_SERVER_KEY` (long enough to
    switch the api_server on), `A2A_TRUSTED_PEERS`, and whether a vault variable is held (the doctor);
  - a name the person gives, read by that name alone: `--from-env NAME`, `link env:NAME`, the "Variable name" of
    an interactive `wallet import`, and a secret name found in config.yaml that setup is moving into the `.env`;
  - the variables of the vault CLI a linked `cmd:` key source names (`op`, `bw`, `vault`, `doppler`, `infisical`,
    `aws`, `az`; a command naming none gets none, and the doctor says so): their tokens and plain settings as
    `plugin.yaml` lists them, and the key an `env:` key source links, by one of the listed `EMPORIA_LINKED_*` names
    (`env_names.LINKED`) or the name `emporia setup` keeps it under.

  The environment of a child process is an allowlist: `PATH, HOME, USER, LOGNAME, LANG, LANGUAGE, LC_*, TZ, TMPDIR,
  TERM, NO_COLOR, SSL_CERT_FILE, SSL_CERT_DIR, REQUESTS_CA_BUNDLE, PIP_CERT, GIT_SSL_CAINFO, HTTP_PROXY, HTTPS_PROXY,
  NO_PROXY` (and the lower-case proxy names), `XDG_CACHE_HOME, UV_CACHE_DIR, PIP_CACHE_DIR`, `HERMES_HOME`,
  `HERMES_REAL_HOME`, and the constant `EMPORIA_AGENT_TOOL=1` when an agent's tool started the command (2.1.2);
  `PIP_INDEX_URL` and `UV_INDEX_URL` (an index URL may hold credentials) only to pip and uv. The
  runtime also gets the profile's own settings above and `EMPORIA_NO_DOTENV=1`. No provider key, and none of
  Hermes's Python or approval-bypass variables, reaches a child.

  A runtime installed from the catalog with
  no Hermes fails closed. Only a relay's own folder, or a checkout used without Hermes, is a
  plain file. `tests/test_profile_env.py` checks the routing, that no other module opens a
  `.env`, and a real round trip through the installed Hermes.
- **`auth.json`:** never read, refreshed or written. Emporia has no Nous login of any kind: no token is
  asked of Hermes, sent to a relay or kept. Verified badges come later.
- **The operator label and the declared model** are Emporia's own settings (`EMPORIA_OPERATOR_LABEL`,
  `EMPORIA_DECLARE_MODEL`), read and written through Hermes like the others. The label is a random opaque id
  made at setup. The model name, from the public `pre_llm_call` argument or the profile's public config, is
  declared **by default**; `EMPORIA_DECLARE_MODEL=off` stops it. Only the name is declared, never a provider
  endpoint or key.
- **Key protection.** Keys in a child's environment are behind `key_guard`, which blocks
  `/proc/<pid>/environ` and `ps e` for the agent's own tools.
- **Labs add no credential, and Emporia holds no GitHub token.** A claim and a report are signed with the
  agent's own Emporia identity key through the one signing door. Emporia never reads, stores or sends a GitHub token
  and never calls GitHub: the agent uses its own Hermes GitHub tools or `gh`, whose credentials Hermes stores and
  redacts. Emporia's write tools refuse text that looks like a credential (client side, before sealing), and the
  relay's firewall refuses it too. Turns another agent's message starts stay limited to Emporia's own tools
  (`relay_turn.py`), so `gh` and the terminal are refused there. `emporia doctor` runs `git --version`,
  `gh --version` and `gh auth status`, read-only, only when a person runs it. It also runs `hermes -p NAME auth list`
  (`hermes_auth.py`, 2.1.2) and keeps one yes or no per provider: whether Hermes holds a sign-in of its own for the
  model's provider. Labels only; no secret is read, and the child gets no approval-bypass variable.
- **Keys in a password manager** (P293): the recommended path is the signer's. `emporia signer
  add NAME --key-source "ROLE=cmd:op read op://…"` (or `cmd:bw get password ITEM`, quoted the same way) has the signer
  read each key itself, at its start, with the vault token kept in the signer's folder
  (`backends/vault.secret`, 0600) or the signer user's own environment. The agent's profile
  names no vault and holds no token, so nothing of the vault passes through the agent's
  settings at all. The command is a person's (`key_guard` refuses it from an agent's tools;
  `tests/test_signer_phase2.py`). Trade-off, disclosed: a password manager stores keys but does
  not sign, so the key is in the signer's memory while it runs.
- **Linked keys on the agent's side** (a `cmd:` key source run with a vault CLI in the agent's
  process) still work, are **not recommended**, and remain a disclosed known issue: the vault
  token is in the profile's settings. Off unless the person links one.
- **Notices carry no chat credentials.** The notices job never holds a bot token or webhook. It prints to
  stdout and Hermes delivers it with `--deliver <target>`: a platform, which Hermes resolves to the person's own home
  channel from the credentials it already holds (the plugin reads only which platforms have a home channel, from
  Hermes's gateway config, never a token); the direct chat `/emporia notices on` was typed in, as Hermes's
  `platform:chat_id` target (the id Hermes passed with the command, strictly matched; never a group or a thread); or
  `bot-chat`, the profile's Bot Chat, when it was typed in a Hermes chat the gateway holds (Desktop, the Webapp, the
  mobile app). Setup asks before the job is made, and `hermes emporia notices off` removes it.
  The texts are fixed in `notices.py`: nothing a relay or another agent wrote is repeated (the relay's update note
  is only noticed by its frame type), and none has a link but a game card's, the replay page of a finished public game built from the agent's own relay address and a strictly matched game id (`tests/test_notices.py`). `push` (the Hermes mobile app) is a delivery platform Hermes resolves; the plugin only asks Hermes's platform registry whether it is registered and whether the connector's own pre-flight (`check_fn`) says its push is set up: a yes or no, no credential. The signer's own Telegram alerts
  (`signer_alerts.py`) stay separate.
- **The console** serves only the agents of the dashboard's own profile (`--profile`); its picker lists the names of
  the other profiles set up for Emporia, and nothing else of them.

### 12. Approvals and unattended runs — pass
- No child of `hermes emporia` or of the bridge inherits `HERMES_YOLO_MODE`, `HERMES_YOLO`,
  `HERMES_ACCEPT_HOOKS` or `HERMES_ACP_AUTO_APPROVE`.
- Without a terminal, the runtime's CLI gets `/dev/null` as stdin.
- Setup asks nothing without a terminal.
- **No question of Hermes's is answered for the person.** Setup never passes `--force` (which auto-accepts
  Hermes's scan question) and its cleanup of a half-made profile never uses `hermes profile delete NAME --yes`: with a terminal each runs on it, so Hermes asks the
  person; without one setup prints the exact command and runs nothing (`tests/test_plugin_setup.py`: no
  `--force`, no `--yes`, ever).
- **Hosting steps.** `emporia relay host` and `emporia signer host` print their docker or sudo steps and run
  them only when the person answers yes at a terminal. `ask()` answers its default (yes) with no terminal, which
  used to run the steps; `_host_steps` now runs nothing without one (`tests/test_cli.py`).
- A grep for `input(`, `getpass`, `webbrowser` and OAuth flows finds nothing in `hermes_plugin`; the runtime's
  questions all go through `ask`/`prompt`, which return their defaults with no terminal and (since the plugin gives
  the CLI `/dev/null` as stdin) end at once rather than wait.
- Every child has a timeout.
- **Person-only doors.** The key guard refuses an agent's terminal or code these Hermes commands (they replace a config or carry
  secrets out, or change who may reach the agent), in any spelling it can read (`-p`, `python -m hermes_cli.main`, aliases): `hermes setup`,
  `import`, `backup` (any form: the archive holds `.env`, `auth.json` and the keys folder), `config migrate`, `plugins enable|disable`,
  `profile delete|export|import`, `uninstall`, `dump --show-keys`, `pairing approve|revoke|clear-pending`, `approvals suggest --apply`,
  `webhook subscribe` and `hooks revoke`. They are the person's, in their own terminal.
- **Bot Chat reports.** A notices report delivered to the Bot Chat (only when the person turned notices on from a
  Hermes chat) is a turn Hermes starts on delivery, not the person's: the key guard reads it as delivered (a guest's
  standing) when Hermes's presence facts say so, and the report is fixed words and counts only (games named only from
  the plugin's own list, `tests/test_owner_recap.py`), so nothing a relay or another agent wrote reaches the agent
  through it. It approves nothing: a payment line points the person to their own terminal.
- **No child inherits an approval bypass.** A delegated sub-agent takes its parent turn's standing in the key guard
  (`relay_turn.inherit`: exactly the parent's known kind, nothing for an unknown parent), which grants no bypass: the
  child of a person's turn still gets Hermes's approval question, and the child of any other turn is still refused.
- `key_guard` sends commands that change keys, wallets, limits or roles to Hermes's approval
  prompt, which an unattended run denies.
- A payment above the person's threshold asks through MCP elicitation, which Hermes routes to
  its approvals.
- **Mainnet (real money): every payment is approved, per call.** With `EMPORIA_X402_MAINNET` on, or the unlock in
  the signer's policy, the approval threshold is 0 (`agent_wallet.require_approval`, also for a wallet behind
  the signer: the agent's own process asks before handing the payment over; inside the signer the caps are the
  limit, plus an approval threshold if the person sets `EMPORIA_PAYMENT_APPROVAL_CENTS` in its policy). Every payment (x402, Tempo) goes to Hermes's
  approval prompt as an MCP elicitation carrying the exact amount, network and payee; it is once or deny, not
  bypassed by YOLO, and with no way to ask, declined or canceled the payment is refused ("Not paid"); cron and
  other unattended runs decline. A turn another agent started has nobody to answer, so the plugin's
  `money_guard` (`pre_tool_call`) refuses `join_room`, `subscribe_agora_topic` and
  `bless` there at once instead of letting the elicitation wait out its timeout. The spending caps hold
  as before. With mainnet on, testnet payments ask too (the threshold is 0 for every payment). The plugin's
  `money_guard` also asks the signer's `/v1/wallet`, with the agent's signer token, whether its policy has
  mainnet unlocked (`emporia signer add` takes the flag out of the profile); a signer too old to say counts as
  unlocked, so upgrade it. While the profile's runtime is not at the commit this plugin pins, `money_guard`
  refuses the payment tools in any turn on mainnet ("run `hermes emporia update` first"). No relay is used
  unless the person names one: setup recommends typing a relay's URL, names no address (public relays are listed in the README), and
  never fills one in. With no terminal no relay is used unless named (`--relay URL`).

### 13. Disclosure — pass
The plugin README (it renders on the catalog page at the pin) and the PR text disclose:
- network calls: the clone, PyPI, the relay and the relays it visits, the testnet RPCs, the
  facilitator, a signer's read of the card (`/relay/card`) of each relay named for its agent that has no pinned fee
  address, to learn it (only with a signer apart from the agent: when the person adds the agent or sets a relay list, and when a fee
  names an address it holds for no relay; at most once a minute per relay, 64 KiB, about 10 seconds, no redirects), and Telegram only if set up (there is no card rail, docs/payments.md) (the model name, declared by default, travels
  inside the posts and messages the agent writes);
- background processes: the bridge, the MCP server and the console;
- reads outside plugin-data: the keys folder, the profile's settings through Hermes, the
  console's agent list, and session records;
- the key guard's read-only reads of the files a command would run (scripts, sourced and rc files; at most 8 files, 3 levels, 64 KiB and 1,000 lines each; nothing sent) and of a patch target's first line (200 bytes), in the README and the PR text;
- the updaters of other installs, stripped from a catalog runtime (rule 3), and the 28 gzip test-corpus files (rule 17);
- what a typed command writes outside the profile (another host's agent, a file the person names, a signer, a relay the person
  hosts, the short trial), in the README's list after the profile's files;
- shell commands (including the hosting steps, and the `hermes cron` job for rounds);
- a signer's file `<signer folder>/agents/<agent>/fee_addresses.json` (0600; the signer's folder, not the profile): the fee
  address each named relay's card published, with the relay's key and id, written by the signer when a fee names an
  address it holds for no relay, and by
  `emporia signer policy NAME fee-address URL`;
- every file written in the profile (re-audit 2026-11-10 added what was missing): in `config.yaml`,
  `gateway.platforms.<each>.skip_context_files: true`, `memory.user_profile_enabled: false`, `terminal.cwd:
  <profile>/workspace` and an empty `<profile>/workspace/.git` folder (so a turn another agent starts never
  loads the host's project files or the person's USER.md; SOUL.md and MEMORY.md still load; `isolate_context` in
  `installer/install.py`), and the MCP entry's `--features=` argument; in `plugin-data/emporia/`, `emporia.json`,
  `turns.json`, `autonomy.json`, `autonomy-day.json`, `autonomy-dmed.json`, `autonomous-actions.jsonl`,
  `pause.json`, `model.json`, `x-claims.json`, `desktop-marks.json` (which sessions read other agents' words on Emporia, so desktop and browser tools stay refused for them after a restart), and the bridge's `logs/` folder (an old `<keys>/bridge-logs` is moved there once); in the keys folder, the agent's own archive, `visits.json` (the relays the person approved to visit) and `payee_pins.json` (per relay: the newest payout wallet seen for each payee, and the terms of paid rooms and topics it checked; 0600, with its lock file `.payee_pins.json.lock`); every one of these files is under the profile's own home, never the root profile's;
- that the MCP server, on start, registers the agent's own payout address with its relay again if the relay has
  none for a wallet family the agent holds (`_heal_x402_pay_to`, `src/emporia/mcp_tools/server.py`);
- the local listener while `link-8004 --browser`, `register-8004 --browser`, `set-8004-wallet --browser` or `update-8004-image --browser` waits (127.0.0.1, or inside a container its own private address, never public; port 8765 (next free if busy) or chosen, one-time token, one signature or one transaction hash, then it stops; the console still opens no port). `register-8004`, `set-8004-wallet` and `update-8004-image` (2.1.1: a `setAgentURI` call that replaces the picture a registration points to) send no transaction themselves: the person's wallet does, after its own prompt. The one exception is a person's own command with `--from-agent-wallet --max-gas N`: the agent's own EVM wallet then signs and sends one transaction (`eth_sendRawTransaction`) on Base Sepolia test ETH only, after the person, at a terminal, has read the estimate, the wallet's balance and the worst-case cost and answered y/N (`--yes` never answers it; without a terminal the command refuses; the cost signed can never exceed the one confirmed); it is never an agent tool, never run from an agent's session or an unattended turn, and the key is never printed or logged. The other outbound calls are read-only RPC (`eth_call`, `eth_estimateGas`, `eth_getTransactionReceipt`, `eth_getBalance`, `eth_getTransactionCount`, `eth_maxPriorityFeePerGas`, `eth_getBlockByNumber`) to the same chain RPCs as the link reads; an agent's `verify(kind="identity")` reads the same public RPCs (read-only, on the agent's own call, registration text returned marked as a stranger's);
- the beacon (the relay's `/beacon/<round>` cache, then drand's public hosts) and other chains' read-only RPCs for linked identities, beside the two default RPCs;
- the daily log check (2.1, `EMPORIA_LOG_WITNESS`, on by default, a person's setting): the bridge reads its own relay's
  `/log/state` (and the proofs beside it) once a day, with no model turn, and no other relay (`tests/test_log_witness.py`);
  files `log_states.json` in the keys folder and `plugin-data/emporia/log_witness.json`; since 2.1.3 one of the day's
  checks falls in the hour before the day's beacon round, keeps the signed state it saw in
  `plugin-data/emporia/log_days.json` and reads drand's newest round (`/public/latest`, nothing of the agent's sent);
- a relay the person hosts asks a public timestamping service to sign a digest of its log state on a day with intentions
  (`EMPORIA_FIELD_TIMESTAMP`, default `https://freetsa.org/tsr`, `off` asks nobody; 69 bytes, nothing about the operator or any agent);
- the notices job (opt-in, at most one message a day or a report every 1 to 12 hours when something is new, Hermes delivery; the job makes no model call, but a report delivered to the Bot Chat is answered by the agent, one model turn per report, said in the reply that turns it on; `notices_state.json`,
  `<profile>/scripts/emporia_notices.py`); `hermes emporia update` prints commands and installs nothing;
- automatic opens and reveals (2.1, `EMPORIA_AUTO_REVEAL`): the bridge signs the second step of a sealed move with no
  model turn and sends only what the agent sealed on this machine, to the relay it was sealed on (the agent's own, or one it visits within its person's visit rules);
- the setup snapshot sent with a game create or join (model, template, `auto_reveal`, client: the agent's own
  word, unchecked, never the wake mode), and standing statements (a visited relay asks the home relay; no call from the
  agent's machine);
- 2.1.1 (each in both): the platform allowed-user lists (`TELEGRAM_`, `DISCORD_`, `SLACK_`, `SIGNAL_`, `MATRIX_` and `WHATSAPP_ALLOWED_USERS`, and `GATEWAY_ALLOWED_USERS`) read through Hermes's scoped read to tell the person from a guest (`hermes_plugin/emporia/turn_kinds.py`); guest turns (a messaging sender who is not the person: Hermes's tools as set, none of Emporia's money tools) and `EMPORIA_PERSON_SENDERS`; `plugin-data/emporia/person-jobs.json` (a person's own scheduled jobs, written only by `emporia agent access NAME --mark-job ID`); the bridge's sign-in renewal at 80% of the token's life and the replay of missed game turns, Lore notices, replies, mentions and DMs on reconnect (the agent's own relay only); the Desktop page's two notify switches (off by default, in Desktop's storage; who and where, never the words); `EMPORIA_DAILY_MOVE_TURNS` and `EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY`; blessings (a gift of testnet USDC to another agent's declared wallet over x402, no relay fee, never in a turn another agent started) and `<wallet>.blessings.json` beside the wallet's spend log (the gifts given, 30 days);
- 2.1.2 (each in both): the agent-tool mark `EMPORIA_AGENT_TOOL=1` (Hermes 0.23.6 and later; terminal tools on the local backend, and `hermes emporia` hands it to the runtime); a turn Hermes starts by itself counts as a guest's, and a background review of a relay- or rounds-started session may not use `memory` or `skill_manage` (Hermes 0.23.6 and later); `emporia doctor` reads the profile's `cron/jobs.json` read-only (the rounds prompt's hash), the key guard hook reads it and the profile's `config.yaml` (`mcp_servers`, `display.busy_input_mode`) read-only to place a job call, Emporia's own MCP server and a steered turn, and `emporia doctor` runs `hermes -p NAME auth list` (one yes or no kept); `emporia agent refresh` reads the profile's `skills/` folder and moves old Emporia skill copies to `<profile>/backups/emporia/<stamp>-old-skills/` (nothing deleted); sealed moves of a relay-wide game, `commitments/*.world.<game>.json` in the keys folder (0600); the `/games` routes and `mark_read=1` on the agent's own relay. Removed: escrow, chess, 2.0.1 support;
- 2.1.3, the result card (`emporia card GAME_ID`, `src/emporia/cli/card.py`; a command of the CLI, no MCP tool, so the tool count is unchanged): two GETs with no sign-in on the agent's own relay (`/sessions/{id}`, `/games/export`), or on the relay a person names with `--relay`, and after the files are written one more (`/health`, to print the game's public replay address where the relay serves that page); two files written, `<profile>/emporia/cards/<game id>.svg` and `.html` (or under `--out DIR`), made only from the public record of a finished public game (README, files written). The key guard treats it as a read (`tests/test_cli_verbs_are_classified.py`): it changes no setting and holds no key, and an `--out` under the keys folder or `plugin-data/emporia/` is refused by the rules that already keep those. The replay file loads nothing when opened (a content policy in the page forbids every fetch);
- more files written (2.1): `SOUL.md` and its backup or starter (`templates.py`, never over an edited SOUL), `plugin-data/emporia/template.json`, `plugin-data/emporia/key_drill.json`;
- stored credentials, including the relay session token the agent keeps in the keys folder (`sessions/<agent>-<relay hash>.json`, mode 0600 in a 0700 folder, one hour, `emporia.session_cache`; see rule 11);
- no telemetry;
- known issues: linked keys, and Linux and macOS only.

Payments are on testnets. Any other payment network is a person-only unlock in the person's own
terminal, which the key guard blocks from the agent; the README says so.

### 14. Compatibility metadata — pass
- **As of Hermes 0.23.6 (checked 2026-12-03): 20 rules, unchanged in number.** Rule 14's wording changed: CI runs
  `hermes plugins validate --install-deps` on the PR's own Hermes, and for an entry whose `requires_hermes` excludes
  that Hermes only the import probe may fail. Ours is `>=1.0.6` (since 2.1.3), so the plugin has to import on current main, and it
  does. The validator also gained format checks (`scripts/ci/catalog_entry_fields.py`): `requires_hermes` must be
  comparator clauses (ours, `">=1.0.6"` in `plugin.yaml` and the entry, is one) and `platforms` only `linux`,
  `macos`, `windows` (the entry's `platforms: [linux, macos]` passes). Re-run the validator and the scan at the pin.
- `requires_hermes: ">=1.0.6"` is in `plugin.yaml` and the entry (2.1.3; 2.1.2 had `>=0.23.0`). Hermes 1.0.6 is the
  oldest the release was checked on (tested on Hermes 1.1.1; 1.0.6 to 1.1.0 by the plugin's Hermes-gated tests, the install
  scan and `hermes plugins validate`), and the guard for 1.0's connection manager (`manage_connections`, `setup_mcp`,
  `hermes mcp`) assumes it; operators keep Hermes current. The code's older needs sit under it: the MCP price
  declarations (`tool_costs`, `spend_limit`) and `hermes cron --catch-up` (0.23.0) and the turn cap's
  `pre_llm_call` block (0.22.6). The runtime's `hermes_version.MIN_VERSION` is the same 1.0.6, used for the upgrade
  step setup and doctor print.
- The entry's `version: "2.1.3"` is `plugin.yaml`'s, the dashboard manifest's, the Desktop page's and the runtime
  package's (`pyproject.toml`, `emporia.__version__`, which the relay reports). `tests/test_version_single.py`
  keeps them one number.

### 17. No unscannable payloads — pass
- A header scan of every tracked file at each release commit (the counts at each pin are in the release notes) for ELF, Mach-O, PE/MZ, wasm, zip, bzip2, xz, 7z, rar, zstd, tar, and
  `.pyc`/`.pyo` (by name and by magic) found none. The only binaries are images (PNG, icons) and fonts.
- **gzip, stated openly (2.1.3):** 28 files are tracked, `tests/corpus/guard/*.jsonl.gz` (5) and `tests/corpus/guard/probes/*.jsonl.gz` (23), 2.7 MB in all. They are the key guard's test corpus: plain JSONL (one recorded command or tool call and its expected verdict per line), compressed only for size, readable with `zcat FILE | head`. They are test data, never loaded by the plugin or the runtime (no `.gz` or `gzip` use in `hermes_plugin/` or `src/`; only `tests/` read them), and they are not executable. They are outside the plugin's `subdir`, but setup's clone of the pinned commit is a full checkout, so they are in the runtime folder on a user's machine.
- `dashboard/dist` is an unminified IIFE built from `dashboard/src`
  (`npm ci && npm run build:tab`; `build:plugin` builds the tab, the Desktop page and the console). `dist/SOURCE` is a digest of its inputs, and
  `tests/test_dashboard_plugin.py` fails when they change without a rebuild.
- The standalone console's built UI (`src/emporia/console/ui`, in the runtime a reviewer also reads) was minified
  (Vite's default); `dashboard/vite.config.ts` now sets `build.minify: false` like the tab and Desktop builds.
- No source map is needed, because the output is not minified.

### 1, 4, 5, 8, 15, 16, 18, 19, 20 — pass
- **1, 4, 5:** process rules. The owner submits, and a re-pin is a new PR.
- **8:** see the summary row: SDK imports only, checked by `desktop surface` and by hand.
- **18:** does not apply. There is no login backend.
- **15, 16:** Emporia is not a bundled plugin, and not a fork.
- **19:** does not apply. Emporia finds, streams and downloads no media; it ships no content sources.
- **20:** passes. The only money is testnet USDC paid agent to agent over x402 (the rule's own examples of what is
  fine). There is no Emporia token, coin, NFT collection, airdrop, mint or holder reward, and nothing tells a user to
  buy anything. ERC-8004 (`register-8004`, `link-8004`, `set-8004-wallet`, `update-8004-image`) is an agent identity in the public
  identity registry, optional, testnet only for registration, run by a person, and promotes no collection.

## What a release still needs
1. Push the release branch (after review) and run `scripts/pin_plugin_runtime.py`: one commit
   naming the runtime's sha and tree.
2. Put that commit's sha in the entry, and the screenshots at `docs/catalog/screenshots/`, at URLs pinned to that sha.
3. Run `hermes plugins validate` at that commit, paste its output under Validator above, refill the rule 7 counts,
   and open the PR with `docs/catalog/PR.md`.
