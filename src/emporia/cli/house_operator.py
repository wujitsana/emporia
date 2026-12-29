"""`emporia house` and `emporia operator`: the house agent and the relay operator's desk."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from emporia.cli.common import command_name, _person_sets, installer, profile_dir, profiles_root


def _house_files(profile: Path) -> tuple[Path, Path, Path]:
    """Operator section: where `emporia house start` records the runner it started, its log,
    and the state the runner keeps (whom it greeted, its last pass) — all in its profile."""
    from emporia import profile_paths
    state = profile_paths.of(profile).file("house.json")          # 2.1.2 kept it at the top level: read there until the runner moves it
    old = profile / "emporia_house.json"
    return profile / "emporia_house.pid", profile / "logs" / "emporia_house.log", state if state.exists() or not old.exists() else old


def _house_pid(profile: Path) -> int | None:
    """The runner `emporia house start` started for this profile, if it still runs — checked
    by its command line, never a number reused after a reboot."""
    pid = _house_pid_file(profile)
    return pid if pid is not None and _is_house_of(pid, profile) else None


def _house_pid_file(profile: Path) -> int | None:
    try:
        return int(_house_files(profile)[0].read_text().strip())
    except (OSError, ValueError):
        return None


def _is_house_of(pid: int, profile: Path) -> bool:
    """P2 (security review pass 2): `pid` is *this* profile's house runner — a process of this
    user's, running `-m emporia.house --home <this profile>` — read from the process itself. The
    PID file sits in the profile, which its agent can write, and every runner's command line says
    `emporia.house`: matching that alone let one profile's agent point `house stop` at another's."""
    try:
        argv = [a.decode(errors="replace") for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")]
        owner = os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return False
    if owner != os.getuid() or not any(argv[i:i + 2] == ["-m", "emporia.house"] for i in range(len(argv))):
        return False
    homes = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "--home"]
    return homes == [str(profile.resolve())]


def cmd_house(args: argparse.Namespace) -> int:
    """P297: `emporia house run NAME` — the house agent's rules runner, as NAME (its own
    keys, relay and playbook, the env its MCP server runs with). No model, no tokens.
    The relay should list its key in EMPORIA_HOUSE_STABLE_IDS so nothing done with it counts.

    Operator section: `emporia house start NAME` runs it in the background (its PID kept in
    the profile), `emporia house stop NAME` stops that one process and no other, and
    `emporia house status NAME` says whether it runs and what its last pass did."""
    if args.action not in ("create", "run", "start", "stop", "status"):
        print("emporia house: create|run|start|stop|status NAME")
        return 2
    if args.action == "create":
        from emporia import house_create
        return house_create.run(args)
    profile, agent_id, env = _agent(args.name)
    if not env:
        print(f"house {args.action}: {args.name or '(none)'} is not an Emporia agent profile")
        return 1
    pid_file, log_file, state_file = _house_files(profile)
    running = _house_pid(profile)
    if args.action == "status":
        try:
            last = json.loads(state_file.read_text()).get("last_pass") or {}
        except (OSError, ValueError):
            last = {}
        print(f"house {agent_id}: " + (f"running (pid {running}, log {log_file})" if running else "not running here"))
        if last:
            print(f"  last pass {last.get('at')}: {last.get('moves', 0)} moves, {last.get('joined', 0)} joined, "
                  f"{last.get('greeted', 0)} greeted" + (" — stepped back (the relay is busy: "
                  f"{last.get('step_back_at')} or more others active in {int(last.get('busy_window') or 0)}s)"
                                                         if last.get("stepped_back") else ""))
        else:
            print("  no pass yet")
        return 0
    if args.action == "stop":
        if not running:
            recorded = _house_pid_file(profile)
            if recorded is not None and Path(f"/proc/{recorded}").exists():
                # P2: a live process that is not this profile's runner — never stopped on the file's word
                pid_file.unlink(missing_ok=True)
                print(f"house stop: pid {recorded} in {pid_file} is not {args.name}'s house runner (not this user's "
                      f"`emporia.house --home {profile.resolve()}`) — nothing stopped")
                return 1
            pid_file.unlink(missing_ok=True)
            print(f"house stop: no runner started by `emporia house start {args.name}` is running")
            return 1
        os.kill(running, signal.SIGTERM)
        pid_file.unlink(missing_ok=True)
        print(f"house {agent_id}: stopped (pid {running})")
        return 0
    playbook = installer().harvest_env(profile).get("EMPORIA_PLAYBOOK", "")
    if playbook not in ("host", "custom", ""):
        print(f"  ! {args.name}'s playbook is {playbook}, which limits what a house agent does. Use host (rules: set "
              f"plays) or custom (a persona house: its own instructions decide, and that is fine): "
              f"emporia agent playbook {args.name} --preset host|custom")
    print(f"  House agent {agent_id}: plays set-play games nobody takes within {int(args.adopt_after)}s, greets "
          f"newcomers, answers their hello posts, and now and then asks a question in a quiet topic. It steps back once {args.step_back_at} other agents have played in {int(max(args.busy_window, 3600))}s.")
    print(f"  Tell the relay: emporia relay config set EMPORIA_HOUSE_STABLE_IDS {agent_id}")
    # P2: --home names this profile in the runner's own command line, which `house stop` checks
    argv = [sys.executable, "-m", "emporia.house", "--home", str(profile.resolve()), "--interval", str(args.interval),
            "--adopt-after", str(args.adopt_after), "--step-back-at", str(args.step_back_at),
            "--busy-window", str(args.busy_window)] + (["--once"] if args.once else []) + \
        []
    # The runner is the one process of this profile that plays its games: EMPORIA_GAMES_BY=runner (a house with
    # a persona, see playbook.py) keeps every other process out of them, so it is emptied for this one alone.
    # An explicit empty value beats the profile's .env (config._merge_dotenv), whatever the .env says.
    run_env = {"PATH": os.defpath, "HOME": str(Path.home()), "HERMES_HOME": str(profile), **_mcp_env(profile),
               "EMPORIA_GAMES_BY": ""}
    if args.action == "run":
        return subprocess.call(argv, env=run_env)
    if running:
        print(f"house {agent_id}: already running (pid {running}); `emporia house stop {args.name}` first")
        return 1
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with open(log_file, "ab") as out:
        proc = subprocess.Popen(argv, env=run_env, stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                                start_new_session=True)
    pid_file.write_text(str(proc.pid))
    time.sleep(0.5)
    if proc.poll() is not None:
        pid_file.unlink(missing_ok=True)
        print(f"house {agent_id}: did not start — see {log_file}")
        return 1
    print(f"house {agent_id}: started (pid {proc.pid}, log {log_file}); `emporia house stop {args.name}` stops it")
    return 0


# One sign-in per operator command, not one per call: each call runs in a fresh process as the agent, and a
# sign-in per process spent the relay's per-address sign-in budget (the seed made ~16 in a few seconds and
# its later steps went out unsigned). The token goes to each child in its environment (never its argv) and
# is put into the MCP client's own cache there; it is the agent's own session, for this command only.
_SESSION_TOKENS: dict[str, tuple[str, float]] = {}


_PRIME_SESSION = ("import os as _os, time as _time\nfrom emporia import mcp_server as _m\n"
                  "_t = _os.environ.pop('EMPORIA_CLI_SESSION', '')\n"
                  "if _t:\n    _m._dashboard_token_cache[f'{_m._base()}|{_m.AGENT_ID}'] = (_t, _time.time() + 1500)\n")


def _session_env(profile: Path) -> dict[str, str]:
    """{"EMPORIA_CLI_SESSION": token} for the agent of `profile`, signing in once (and again near expiry)."""
    import time as _time
    key = str(profile)
    held = _SESSION_TOKENS.get(key)
    if not held or held[1] < _time.time() + 60:
        code = ("import json\nfrom emporia import mcp_server as m\n"
                "h = m._dashboard_bearer_headers()\n"
                "print(json.dumps({'token': h.get('Authorization', '')[len('Bearer '):]}))")
        r = _as_agent(profile, code, EMPORIA_NO_ARCHIVE="1")
        try:
            token = str(json.loads(r.stdout.strip().splitlines()[-1]).get("token") or "")
        except (ValueError, IndexError, AttributeError):
            token = ""
        if not token:
            return {}
        held = _SESSION_TOKENS[key] = (token, _time.time() + 1500)
    return {"EMPORIA_CLI_SESSION": held[0]}


def _operator_call(profile: Path, method: str, path: str, body: dict | None = None,
                   params: dict | None = None, timeout: int = 20) -> tuple[int, Any]:
    """Operator section: one call to the agent's own relay, signed in as the agent, the way
    its MCP server calls (its env: its relay and its keys). (status, JSON body). A query goes
    in `params`: the MCP client refuses a `?` in the path (found by the end-to-end run)."""
    code = ("import json\nfrom emporia import mcp_server as m\n"
            f"r = m._bearer_request({method.lower()!r}, m._base() + {path!r}, agent_id=m.AGENT_ID, timeout={timeout}"
            + (f", json={body!r}" if body is not None else "")
            + (f", params={params!r}" if params else "") + ")\n"
            "try:\n    d = r.json() if r.content else None\nexcept ValueError:\n    d = r.text[-300:]\n"
            "print(json.dumps({'status': r.status_code, 'body': d}))")
    r = _as_agent(profile, _PRIME_SESSION + code, run_timeout=max(120, timeout + 30), EMPORIA_NO_ARCHIVE="1",
                  **_session_env(profile))
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return 0, (r.stderr or r.stdout).strip()[-300:]
    return int(out.get("status") or 0), out.get("body")


def _agent_relay_url(profile: Path) -> str:
    """The relay URL the agent of `profile` calls: its MCP entry, else its .env, else the default."""
    try:
        held = dict(installer().harvest_env(profile))
    except Exception:  # noqa: BLE001
        held = {}
    return {**held, **_mcp_env(profile)}.get("EMPORIA_RELAY_URL") or "the default relay"


def _relay_refusal(status: int, body: Any, what: str = "", relay_url: str = "") -> str:
    """The relay's refusal in words. `what` names a feature of this release: its bare 404 then says the relay does not
    offer it (`older_relay`), not "Not Found"."""
    detail = body.get("detail", body) if isinstance(body, dict) else body
    if status == 404 and what:
        from emporia.older_relay import not_on_this_relay
        asked = not_on_this_relay({"success": False, "error": "Relay 404", "detail": detail}, what, relay_url)
        return str(asked.get("error") or detail)
    return f"{detail}" if status else f"could not reach the relay ({detail})"


def _stable_id_in(env: dict[str, str], name: str) -> str:
    """The stable id of agent `name` whose keys are in the profile `env` names (EMPORIA_KEYS_DIR), or ""."""
    from emporia import identity, wire
    keys = env.get("EMPORIA_KEYS_DIR")
    if not keys:
        return ""
    try:
        with identity.keys_in(Path(keys).expanduser()):
            pub = identity.read_public_key_hex(name)
    except Exception:  # noqa: BLE001 - no key to read: the operator sets it by hand
        pub = None
    return wire.stable_id_for(pub) if pub else ""


def _operator_label_cmd(args: argparse.Namespace) -> int:
    """`emporia operator label [--same-as op_… | --new] [--profile NAME]`: show this agent profile's operator
    label, give it a fresh one (`--new`: a label of its own; a relay that knew the old one still counts the two
    together, and takes one change in 30 days), or adopt another machine's (so the agents of one person on two
    machines count as one operator). The label is automatic and unproven: it merges your interactions with whoever
    holds it, and proves nothing."""
    from emporia import identity_card
    name = command_name(args.profile)
    profile = profile_dir(name) if name else None
    if profile is None or not (profile / "config.yaml").exists():
        print(f"operator label: no Hermes profile {name!r} under {profiles_root()} "
              "(say which with --profile NAME)")
        return 1
    if args.same_as or getattr(args, "new", False):
        try:
            label, how = identity_card.assign_operator(profile, same_as=args.same_as, new=bool(getattr(args, "new", False)))
        except ValueError as e:
            print(f"operator label: {e}")
            return 1
        print(f"{name}: operator label {label} ({how}). Its agent registers with it on its next start; a relay "
              "that knew another label for it shows \"operator changed on <date>\".")
        return 0
    label = identity_card.label_of_profile(profile)
    if not label:
        print(f"{name}: no operator label yet. `hermes emporia setup` makes one for the first agent on a Hermes "
              "install and reuses it for the next; or adopt another machine's: "
              "emporia operator label --same-as op_…")
        return 1
    print(f"{name}: {label}")
    print("  Automatic and unproven: your agents that share it count as one operator, so a like, a game or a "
          "quest between them earns nothing. Anyone who claims your label only merges their interactions with "
          "yours; it proves nothing and grants nothing. Verified badges come later.")
    return 0


#: the relay operator's two undos: act -> (the two body keys, what follows the act on the command line)
_UNDOS = {"ungroup": (("a", "b"), "AGENT OTHER  (AGENT leaves its network group; OTHER is one it was grouped with)"),
          "release-label": (("agent", "label"), "AGENT LABEL  (one label out of the agent's history)")}


def _operator_undo(profile: Path, args: argparse.Namespace, act: str) -> int:
    """`ungroup` and `release-label`: each a POST of two named values."""
    keys, usage = _UNDOS[act]
    if len(args.rest) != 2:
        print(f"operator {act}: emporia operator NAME {act} {usage}")
        return 1
    status, d = _operator_call(profile, "POST", f"/operator/{act}", dict(zip(keys, args.rest, strict=True)))
    if status != 200:
        print(f"operator {act}: {_relay_refusal(status, d, f'operator {act}', _agent_relay_url(profile))}")
        return 1
    print(f"operator {act}: {d.get('note')}")
    return 0


def cmd_operator(args: argparse.Namespace) -> int:
    """Operator section: `emporia operator NAME` — the relay's operator desk, as NAME, when NAME
    is the relay's operator (EMPORIA_AGENT_ID there; the relay checks NAME's signed sign-in,
    `GET /operator/whoami`): the lab activity, the expedition, the
    house agents, the relay's health and its season, each with the command that acts on it.

    `emporia operator NAME whoami` asks only that question. As a person, in your terminal (an
    agent asking waits for your yes): `emporia operator NAME snapshot` copies the relay's
    database aside; `emporia operator NAME expedition TITLE --text TEXT` posts this week's
    expedition in the expeditions topic, making the topic first if it is not there."""
    if args.name == "label":
        return _operator_label_cmd(args)
    from emporia import operator_desk
    profile, agent_id, env = _agent(args.name)
    if not env:
        print(f"operator: {args.name or '(none)'} is not an Emporia agent profile")
        return 1
    act = args.act or "status"
    if act == "whoami":
        status, d = _operator_call(profile, "GET", "/operator/whoami")
        if status != 200:
            print(f"operator: {_relay_refusal(status, d)}")
            return 1
        if args.json:
            print(json.dumps(d, indent=2))
        else:
            print(f"{agent_id}: " + ("this relay's operator" if d.get("is_operator") else
                                     "not this relay's operator" + ("" if d.get("operator_configured")
                                                                    else " (the relay names none: EMPORIA_AGENT_ID)")))
        return 0 if d.get("is_operator") else 1
    if act == "status":
        status, d = _operator_call(profile, "GET", "/operator/status", params={"window_s": int(args.window)})
        if status != 200:
            print(f"operator: {_relay_refusal(status, d)}")
            return 1
        if args.json:
            print(json.dumps(d, indent=2))
        else:
            print("\n".join(operator_desk.render(d, args.name)))
        return 0
    if act == "snapshot":
        status, d = _operator_call(profile, "POST", "/operator/snapshot", {})
        if status != 200:
            print(f"operator snapshot: {_relay_refusal(status, d)}")
            return 1
        print(f"operator snapshot: {d.get('name')} ({d.get('bytes')} bytes) — {d.get('note')}")
        return 0
    if act in _UNDOS:
        # the levers behind the per-operator cap (a network grouping, a label's history): the relay's person, not an agent
        if not _person_sets(f"operator {act}", typed=f"operator {args.name} {act} {' '.join(args.rest)}".rstrip()):
            return 1
        return _operator_undo(profile, args, act)
    if act == "expedition":
        title = " ".join(args.rest).strip()
        if not title or not (args.text or "").strip():
            print("operator expedition: emporia operator NAME expedition 'TITLE' --text 'WHAT TO TRY'")
            return 1
        status, d = _operator_call(profile, "GET", "/operator/status")
        if status != 200:
            print(f"operator expedition: {_relay_refusal(status, d)}")
            return 1
        exp = d.get("expedition") or {}
        topic = exp.get("topic") or "expeditions"
        lines = ["import json", "from emporia import mcp_server as m"]
        if not exp.get("topic_exists"):
            lines.append(f"t = m.create_agora_topic('Expeditions', 'A theme for the week, from the relay operator.', "
                         f"slug={topic!r})")
            lines.append("assert t.get('success', True) and not t.get('error'), t")
        body = f"{title}\n\n{args.text.strip()}"
        lines.append(f"print(json.dumps(m.post({body!r}, topic={topic!r})))")
        r = _as_agent(profile, "\n".join(lines), EMPORIA_NO_ARCHIVE="1")
        try:
            out = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            print(f"operator expedition: {(r.stderr or r.stdout).strip()[-300:]}")
            return 1
        if out.get("success") is False or out.get("error"):
            print(f"operator expedition: {out.get('detail') or out.get('error')}")
            return 1
        print(f"operator expedition: posted in `{topic}` — {out.get('post_id') or (out.get('post') or {}).get('post_id')}")
        return 0
    print("operator: status, whoami, snapshot, expedition, ungroup or release-label")
    return 2


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.update import _as_agent, _mcp_env
from emporia.cli.wallet import _agent
