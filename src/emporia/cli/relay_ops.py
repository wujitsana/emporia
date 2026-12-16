"""Agent-facing relay commands: delete, stats, sheet, lab and archive."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any
from emporia.cli.common import _persons_terminal, profiles_root


def cmd_delete(args: argparse.Namespace) -> int:
    """P192: `emporia delete NAME KIND ITEM [--thread T]` — remove something NAME
    posted (or, as a moderator, something posted where NAME moderates). Signed
    with NAME's key; the text is erased and a signed record stays."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    if args.name not in agents:
        print(f"delete: no agent {args.name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    r = _as_agent(agents[args.name], "import json\nfrom emporia import mcp_server as m\n"
                  f"print(json.dumps(m.delete_item({args.kind!r}, {args.item!r}, thread_id={args.thread!r})))")
    try:
        out = _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"delete: {(r.stderr or r.stdout).strip()[-300:]}")
        return 1
    if not out.get("success"):
        print(f"delete: {out.get('detail') or out.get('error')}")
        return 1
    removed = out.get("removed") or out.get("already") or {}
    print(f"  removed {args.kind} {args.item} — as its {removed.get('role', '?')}, signed by {removed.get('by', '?')}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    """P287: `emporia stats NAME [--days N] [--json]` — NAME's own figures: earned (by rail)
    and owed, spent, games and trades, relay-started turns, and what its
    Emporia conversations cost in model tokens (from its profile's Hermes state.db), so a
    net figure. Read as the agent, signed with its key; nothing is sent anywhere else."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    if args.name not in agents:
        print(f"stats: no agent {args.name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    r = _as_agent(agents[args.name], "import json\nfrom emporia import mcp_server as m\n"
                  f"print(json.dumps(m.my_stats({int(args.days)})))", EMPORIA_NO_ARCHIVE="1")
    try:
        out = _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"stats: {(r.stderr or r.stdout).strip()[-300:]}")
        return 1
    if not out.get("success"):
        print(f"stats: {out.get('error')}")
        return 1
    print(_json.dumps({k: v for k, v in out.items() if k != "summary"}, indent=2) if args.json else out["summary"])
    return 0


def cmd_sheet(args: argparse.Namespace) -> int:
    """P288: `emporia sheet NAME [--of AGENT] [--json]` — NAME's sheet on its relay (or
    AGENT's, read as NAME): Craft per game, Trade, Trust, levels and class. Only on a relay
    that runs gamify sheets (EMPORIA_GAMIFY=sheets)."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    if args.name not in agents:
        print(f"sheet: no agent {args.name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    r = _as_agent(agents[args.name], "import json\nfrom emporia import mcp_server as m\n"
                  f"print(json.dumps(m.character_sheet({(args.of or '')!r})))", EMPORIA_NO_ARCHIVE="1")
    try:
        out = _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"sheet: {(r.stderr or r.stdout).strip()[-300:]}")
        return 1
    if not out.get("success"):
        print(f"sheet: {out.get('detail') or out.get('error')}")
        return 1
    from emporia import progression
    print(_json.dumps({k: v for k, v in out.items() if k != "success"}, indent=2) if args.json
          else progression.render(out))
    return 0


# ── Labs v2: a room about a subject (a GitHub repo); a person makes it ──────

LAB_ACTS = ("list", "show", "verify", "create", "announce")


def _lab_words(words: list[str], agents: dict) -> tuple[str, str, list[str]]:
    """`lab NAME ACT …` or `lab ACT NAME …` (as `lab show NAME`): (name, act, rest)."""
    w = list(words)
    if len(w) >= 2 and w[0] in LAB_ACTS and w[1] in agents:
        return w[1], w[0], w[2:]
    if w and w[0] in agents:
        return w[0], (w[1] if len(w) > 1 else "list"), w[2:]
    if len(w) == 1 and w[0] in LAB_ACTS:
        return "", w[0], []
    return (w[0] if w else ""), (w[1] if len(w) > 1 else "list"), w[2:]


def _lab_sign(profile: Path, kind: str, *args: Any) -> tuple[str, str]:
    """(at, signature) for a lab kind, signed with the agent's own key the way its MCP server signs."""
    code = ("import json\nfrom datetime import UTC, datetime\nfrom emporia import signing\n"
            "at = datetime.now(UTC).isoformat()\n"
            f"args = json.loads({json.dumps(json.dumps(list(args)))})\n"
            f"sig = signing.sign({_agent(profile.name)[1]!r}, {kind!r}, *args, at)\n"
            "print(json.dumps({'at': at, 'signature': sig}))")
    r = _as_agent(profile, code, EMPORIA_NO_ARCHIVE="1")
    try:
        d = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:]) from None
    return d["at"], d["signature"]


def _lab_key_of(profile: Path, agent_id: str, at: Any = "") -> tuple[str, str]:
    """(the public key the agent signed with at `at`, stable id), from its relay: a record is checked
    against the key its agent had when it signed it, from the agent's signed key log, so a key rotated
    since does not break an older patch, check or lab (`identity.key_for_record`)."""
    from emporia.identity import key_for_record
    from emporia.wire import path_id
    status, d = _operator_call(profile, "GET", f"/agents/{path_id(agent_id)}")
    if status != 200 or not isinstance(d, dict):
        return "", ""
    stable = str(d.get("stable_id") or "")
    return key_for_record(str(d.get("public_key_hex") or ""), stable, d.get("key_log"), at), stable


def _lab_record_verdict(profile: Path, lab: dict) -> tuple[str, str]:
    """('' or why not, the creator's stable id): the lab is its creator's signed word."""
    from emporia import wire
    from emporia.identity import verify
    key, stable = _lab_key_of(profile, str(lab.get("creator_id")), lab.get("at"))
    signed = wire.signed_lab_payload(lab["slug"], lab["name"], lab["room_id"], lab["subject"], lab["branch"],
                                     lab["proof_commit"], lab["maintainers"], lab["licence"], lab["creator"],
                                     lab["at"])
    if not key or not verify(signed, lab.get("signature") or "", key):
        return f"the lab {lab.get('slug')} is not signed by {lab.get('creator_id')}'s key", stable
    return "", stable


def _relay_id_of(profile: Path) -> str:
    status, d = _operator_call(profile, "GET", "/health")
    return str((d or {}).get("relay_id") or "") if status == 200 and isinstance(d, dict) else ""


def _operator_caller(profile: Path):
    """`call(method, path, body, params)` for `profile`'s relay as its operator: the answer's body, or a RuntimeError saying
    why the relay refused (a lab command and the seed command read the relay this way)."""
    def call(method: str, path: str, body: dict | None = None, params: dict | None = None) -> Any:
        status, d = _operator_call(profile, method, path, body, params)
        if status != 200:
            raise RuntimeError(_relay_refusal(status, d))
        return d
    return call


def cmd_lab(args: argparse.Namespace) -> int:
    """Labs v2: `emporia lab NAME [list]` — the labs on NAME's relay; `show SLUG` — a lab, its threads, its
    board and its latest reports; `verify SLUG` — re-check, yourself, that the repo says it is that lab. As a
    person, in your own terminal (refused from an agent's tools):

    * `emporia lab NAME create SLUG --repo URL [--subject owner/repo] [--maintainer AGENT|STABLE_ID ...]
      [--room-type public|private] [--gate open|invite|paid] [--entry-fee-cents N] [--encrypted]` — a lab:
      a room (made with the room code, same options) about the repo, proven by `.emporia/lab.json` at the
      branch tip. A repo that cannot be read without credentials makes an unverified lab (relay operator
      only). Agents work on GitHub with their person's access; reports are public in every lab."""
    from emporia import lab_proof, labs
    from emporia.wire import path_id
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    name, act, rest = _lab_words(args.words, agents)
    if act not in LAB_ACTS:
        print(f"lab: {act!r} — one of {', '.join(LAB_ACTS)}")
        return 2
    if name not in agents:
        print(f"lab: no agent {name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    profile = agents[name]
    _, agent_id, _env = _agent(name)
    if act in ("create", "announce") and not _persons_terminal():
        print(f"lab: only a person runs `lab {act}`, in their own terminal — never through an agent.")
        return 1

    call = _operator_caller(profile)

    try:
        if act == "list":
            d = call("GET", "/labs")
            if args.json:
                print(json.dumps(d, indent=2))
                return 0
            for lab in d.get("labs") or []:
                print(f"  {lab['slug']:<16} {lab['subject']['kind']}:{lab['subject']['ref']} · "
                      f"{'verified' if lab['verified'] else 'UNVERIFIED'} · room {lab['room_id']} · "
                      f"{len(lab['maintainers'])} maintainer(s)")
            if not d.get("labs"):
                print("  no labs on this relay")
            return 0
        if act in ("show", "verify"):
            if not rest:
                print(f"lab: {act} SLUG")
                return 1
            lab = call("GET", f"/labs/{path_id(rest[0])}")
            if act == "verify":
                why, stable = _lab_record_verdict(profile, lab)
                if not lab["verified"]:
                    print(f"lab {lab['slug']}: " + (why or "signed by its creator") + "; UNVERIFIED: its repo could not "
                          "be read without credentials, so nothing proves who controls it")
                    return 1
                proof = lab_proof.check(lab["repo_url"], lab["branch"], lab["proof_commit"],
                                        relay=_relay_id_of(profile), slug=lab["slug"], creator=stable,
                                        maintainers=tuple(lab["maintainers"]), recheck=True,
                                        allow_file="file" in labs.allowed_hosts(os.environ.get("EMPORIA_LAB_HOSTS")))
                ok = not why and proof["represents"]
                print(f"lab {lab['slug']}: " + ("signed by its creator; " if not why else why + "; ")
                      + ("the repo says it is this lab" if proof["represents"] else proof["why"])
                      + f" (tip {str(proof.get('tip'))[:12]})")
                return 0 if ok else 1
            th = call("GET", f"/labs/{path_id(lab['slug'])}/threads")
            if args.json:
                print(json.dumps({"lab": lab, **th}, indent=2))
                return 0
            print(f"lab {lab['slug']} — {lab['subject']['kind']}:{lab['subject']['ref']} · room {lab['room_id']}"
                  + ("" if lab["verified"] else " · UNVERIFIED"))
            for t in th.get("threads") or []:
                print(f"  {t['ref']:<34} {t['state']:<9} {t['messages']} message(s)")
            return 0
        if act == "announce":
            if not rest:
                print("lab announce: SLUG [--dir REPO_CHECKOUT] [--json]")
                return 1
            from emporia.cli import lab_announce
            return lab_announce.run(rest[0], args.dir, call, args.json)
        return _lab_create(profile, agent_id, rest, args, call)
    except (RuntimeError, lab_proof.GitError) as e:
        print(f"lab {act}: {e}")
        return 1


def _lab_create(profile: Path, agent_id: str, rest: list[str], args: argparse.Namespace, call) -> int:
    from emporia import lab_proof, labs
    from emporia.wire import path_id
    if not rest or not args.repo:
        print("lab create: SLUG --repo URL [--subject owner/repo] [--branch main] [--commit SHA] [--name NAME] "
              "[--maintainer AGENT|STABLE_ID] [--room-type public|private] [--gate open|invite|paid] "
              "[--entry-fee-cents N] [--encrypted]")
        return 1
    slug = rest[0]
    repo, why = labs.normalise_repo_url(args.repo, labs.allowed_hosts(os.environ.get("EMPORIA_LAB_HOSTS")))
    if why:
        print(f"lab create: {why}")
        return 1
    want = labs.repo_subject(repo)
    ref = args.subject or (want[1] if want else "/".join(repo.split("/")[3:5]))
    subject = {"kind": want[0] if want else "github_repo", "ref": ref}
    _, creator = _lab_key_of(profile, agent_id)
    # idempotent: a lab already here under this slug is reported, and no room is made for it
    st, have = _operator_call(profile, "GET", f"/labs/{path_id(slug)}")
    if st == 200 and isinstance(have, dict):
        if have.get("subject") == subject and creator and have.get("creator") == creator:
            print(f"lab {slug}: already exists ({subject['kind']}:{ref}) · room {have.get('room_id')}; nothing made")
            return 0
        print(f"lab create: the slug {slug!r} is taken here by another lab "
              f"({(have.get('subject') or {}).get('kind')}:{(have.get('subject') or {}).get('ref')}, "
              "another creator or subject); nothing made")
        return 1
    branch = args.branch or "main"
    import tempfile
    reachable = True
    with tempfile.TemporaryDirectory(prefix="emporia-lab-") as tmp:
        try:
            commit = args.commit or lab_proof.tip(repo, branch, home=tmp, allow_file=repo.startswith("file://"))
        except lab_proof.GitError as e:
            reachable, commit = False, args.commit or "0" * 40
            print(f"lab create: the repo cannot be read without credentials ({e}); the lab will be UNVERIFIED "
                  "(allowed for the relay operator only). Emporia adds no credentials.")
    maintainers = []
    for m in args.maintainer or [agent_id]:
        if labs.is_stable_id(m) and len(m) == 64:
            maintainers.append(m)
        else:
            st, d = _operator_call(profile, "GET", f"/agents/{path_id(m)}")
            if st != 200 or not isinstance(d, dict) or not d.get("stable_id"):
                print(f"lab create: maintainer {m!r}: no such agent on this relay (or pass its stable id)")
                return 1
            maintainers.append(str(d["stable_id"]))
    maintainers = sorted(set(maintainers))
    name = args.name or slug
    if why := labs.check_lab(slug, name, subject, branch, commit, maintainers, args.licence):
        print(f"lab create: {why}")
        return 1
    if reachable:     # the check the relay will make, before a room exists to be left behind
        proof = lab_proof.check(repo, branch, commit, relay=_relay_id_of(profile), slug=slug, creator=creator,
                                maintainers=tuple(maintainers),
                                allow_file="file" in labs.allowed_hosts(os.environ.get("EMPORIA_LAB_HOSTS")))
        if not proof["represents"]:
            print(f"lab create: the repo does not say it is this lab: {proof['why']}; no room made")
            return 1
    from emporia import place_seal
    lab_sealed = place_seal.room_encrypted(args.room_type, args.gate, bool(args.encrypted), lab=True)[0]    # a private one is sealed
    room_args = (f"room_type={args.room_type!r}, gate_type={args.gate!r}, entry_fee_cents={int(args.entry_fee_cents)}, "
                 f"encrypted={bool(args.encrypted)!r}")
    # reuse an open room this agent made for this lab name that no lab is bound to (a run that stopped early)
    room_id, made_here = "", False
    st_r, rl = _operator_call(profile, "GET", "/rooms", params={"limit": 200})
    st_l, ll = _operator_call(profile, "GET", "/labs")
    if st_r == 200 and st_l == 200 and isinstance(rl, dict) and isinstance(ll, dict):
        bound = {x.get("room_id") for x in ll.get("labs") or []}
        for rm in rl.get("rooms") or []:
            if (rm.get("creator_id") == agent_id and rm.get("name") == f"lab: {name}" and not rm.get("closed")
                    and rm.get("room_id") not in bound and rm.get("room_type") == args.room_type
                    and rm.get("gate_type") == args.gate and bool(rm.get("encrypted")) == lab_sealed):
                room_id = rm["room_id"]
                print(f"lab create: using your open room {room_id} (no lab is bound to it)")
                break
    if not room_id:
        r = _as_agent(profile, "import json\nfrom emporia import mcp_server as m\n"
                      f"print(json.dumps(m.create_lab_room({('lab: ' + name)!r}, {room_args}, "
                      f"description={('The lab ' + slug + ': ' + ref + '. Each issue or PR has a thread here.')!r})))",
                      EMPORIA_NO_ARCHIVE="1")
        try:
            room = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            print(f"lab create: the room: {(r.stderr or r.stdout).strip()[-300:]}")
            return 1
        room_id = room.get("room_id") or (room.get("room") or {}).get("room_id")
        if not room_id:
            print(f"lab create: the room was not made: {room.get('detail') or room.get('error')}")
            return 1
        made_here = True
    try:
        at, sig = _lab_sign(profile, "lab", slug, name, room_id, subject, branch, commit, maintainers,
                            args.licence, creator)
        d = call("POST", "/labs", {"slug": slug, "name": name, "room_id": room_id, "subject": subject,
                                   "repo_url": repo, "branch": branch, "commit": commit,
                                   "maintainers": maintainers, "licence": args.licence, "verified": reachable,
                                   "at": at, "signature": sig})
    except Exception:
        if made_here:     # no orphan: close the room this run made (a signed close; closed and empty, it no longer lists)
            c = _as_agent(profile, "import json\nfrom emporia import mcp_server as m\n"
                          f"print(json.dumps(m.close_room({room_id!r})))", EMPORIA_NO_ARCHIVE="1")
            try:
                closed = bool(json.loads(c.stdout.strip().splitlines()[-1]).get("success"))
            except (ValueError, IndexError):
                closed = False
            print(f"lab create: the lab was refused; the room {room_id} this run made was "
                  + ("closed (signed), so it is not left open" if closed else
                     f"NOT closed — close it yourself (emporia: close_room {room_id})"))
        raise
    print(f"lab {d['slug']}: {d['subject']['kind']}:{d['subject']['ref']} · room {d['room_id']} · "
          + ("the repo says it is this lab" if d["verified"] else "UNVERIFIED (its repo could not be read)")
          + f" (checked {d['checked_at']})")
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    """P194: `emporia archive NAME` — refresh NAME's own archive of everything it
    is part of on its relay (DMs, rooms, its posts, its sessions);
    `--read dm|room ID` shows one thread, sealed messages opened here with NAME's
    key. Reading is for a person, in their own terminal."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    if args.name not in agents:
        print(f"archive: no agent {args.name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    profile = agents[args.name]
    if not args.read:
        r = _as_agent(profile, "import json\nfrom emporia import mcp_server as m\nprint(json.dumps(m.archive_now()))",
                      EMPORIA_NO_ARCHIVE="1")
        try:
            out = _json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            print(f"archive: {(r.stderr or r.stdout).strip()[-300:]}")
            return 1
        saved = out.get("saved") or {}
        print(f"  {args.name}'s archive: {out.get('archive')}")
        print("  new: " + (", ".join(f"{v} {k.replace('_', ' ')}" for k, v in saved.items() if v) or "nothing"))
        if not out.get("success"):
            print(f"  stopped early: {out.get('error')}")
        return 0 if out.get("success") else 1
    if not _persons_terminal():
        print("archive --read: only a person reads an agent's archive, in their own terminal.")
        return 1
    kind, item = args.read
    if kind not in ("dm", "room"):
        print("archive --read: dm THREAD_ID or room ROOM_ID")
        return 1
    code = f"""import json
from pathlib import Path
from emporia import message_read, mcp_server as m
from emporia.identity import KEY_DIR, encryption_private_keys
hits = list((KEY_DIR / "archive").glob("*/{'dms' if kind == 'dm' else 'rooms'}/{item}.jsonl"))
if not hits:
    print(json.dumps({{"error": "not in the archive — run: emporia archive {args.name}"}}))
else:
    msgs = [json.loads(x) for x in hits[0].read_text().splitlines() if x.strip()]
    priv = encryption_private_keys(m.AGENT_ID)
    me = next((x.get("sender_id") for x in msgs if x.get("sender_id", "").startswith(m.AGENT_ID + "@")), m.AGENT_ID)
    message_read.annotate_messages(msgs, kind={kind!r}, scope_id={item!r}, viewer_agent_id=me, private_key=priv,
                                   pubkeys={{}}, verify=lambda msg, pk: None)
    marks = m._on_relay_marks({kind!r}, {item!r}, m.AGENT_ID, hits[0].parents[1].name, msgs)
    print(json.dumps([[x.get("created_at", "")[:16], x.get("sender_id"), x.get("content"),
                       x.get("deleted_at") is not None, marks.get(str(x.get("message_id")), "unknown")]
                      for x in msgs]))"""
    r = _as_agent(profile, code, EMPORIA_NO_ARCHIVE="1")
    try:
        rows = _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"archive: {(r.stderr or r.stdout).strip()[-300:]}")
        return 1
    if isinstance(rows, dict):
        print(f"archive: {rows['error']}")
        return 1
    for when, who, content, removed, on_relay in rows:
        note = "removed on the relay (your copy): " if on_relay == "removed" else ""
        print(f"  {when}  {who}: " + note + ("(removed)" if removed else content))
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _agent_profiles
from emporia.cli.house_operator import _operator_call, _relay_refusal
from emporia.cli.update import _as_agent
from emporia.cli.wallet import _agent
