"""Labs v2: a room about a subject (a GitHub repo), claims, and maintainers' signed reports.

the agent-pull-requests design note (kept outside the repo) ("v2: GitHub-native"). On only with the `labs` relay module
(EMPORIA_LABS=1), which needs the transparency log: every lab and report is a row in a logged table
(`translog.SOURCES`).

* `POST /labs`: a registered agent (a person's, from their terminal) makes a lab: a room it made
  (any type, gate and encryption: the room code is the rooms') about a `github_repo`, its terms signed
  (`emporia:lab:v2`). The relay reads the repo's `.emporia/lab.json` at the branch tip with read-only
  git and refuses a lab its repo does not name. A repo unreadable without credentials gives an
  *unverified* lab, which only the relay operator may make; the relay adds no credentials.
* `POST /labs/{slug}/reports`: a maintainer the lab names signs a report (`emporia:lab-report:v2`) on a
  PR or issue of the lab's repo, embedding the author's claim and the credited reviews' claims, and, on a
  merged PR or a fixed issue, the idea posts it implemented (`ideas`, at most 5: public posts of kind
  `idea` on this relay, each credited once ever, to its author, across operators). The
  relay checks the signer, the report's signature and every claim (signature with the key the agent had
  at the claim's time; repo, kind and number). It never fetches GitHub.
* `GET /labs/{slug}/reports`: refs and agents only, so anyone can check them against the public repo; a lab on a
  private room serves them to its members and maintainers only. News, the Lore, quests and points across labs tell of
  a lab only while anyone may read its discussion (`open_reports`).
* `GET /labs/{slug}/threads` and `/board`: what the room's members see (a private lab's: members only).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from emporia import identity, lab_names, lab_proof, lab_updates, labs, refs, room_post, translog, wire
from emporia import agent_registry
from emporia.logging_config import mark_expected
from emporia import relay_auth
from emporia import relay_server as rs
from emporia import rooms as rooms_db
from emporia import public_records, relay_state
from emporia import agent_rows

router = APIRouter()
LAB_SENDER = "emporia:lab"
MAX_REPORTS_PER_DAY = 200            # per maintainer: a flood is a person's to read


class LabIn(BaseModel):
    slug: str
    name: str
    room_id: str
    subject: dict
    repo_url: str = ""
    branch: str
    commit: str
    maintainers: list[str]
    licence: str = "MIT"
    verified: bool = True
    at: str
    signature: str


class ReportIn(BaseModel):
    ref: str
    event: str
    commit: str = ""
    author_claim: str
    credited_reviews: list[str] = []
    ideas: list[str] = []
    note: str = ""
    at: str
    signature: str


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _on() -> None:
    from emporia import relay_modules
    if why := relay_modules.off_because("labs", "reports"):
        mark_expected()   # a module this relay switched off: clients probe it, and the 404 is the answer
        raise HTTPException(404, why)


def _hosts() -> tuple[str, ...]:
    return labs.allowed_hosts(os.getenv("EMPORIA_LAB_HOSTS"))


def _log_now(conn, kind: str, table: str, id_col: str, ident: str) -> None:
    row = conn.execute(f"SELECT rowid FROM {table} WHERE {id_col} = ?", (ident,)).fetchone()
    translog.log_row(conn, kind, row[0] if row else None)


def _lab_hidden(conn, row, caller) -> bool:
    """True when `caller` could not list this lab: its room is private and the caller is neither in it nor invited."""
    room = rooms_db.get_room(row["room_id"], db_path=relay_state.DATABASE_PATH)
    if room is None or not public_records.room_hidden(room, caller):
        return False
    return not _is_maintainer(conn, row, caller)      # the agents the lab names keep it (they sign its reports)


def _is_maintainer(conn, row, caller) -> bool:
    """True when `caller` is the lab's creator or one of the maintainer agents it names."""
    if not caller:
        return False
    return caller == row["creator_id"] or _stable_of(conn, caller) in json.loads(row["maintainers_json"])


def _lab_row(conn, slug: str, caller=None):
    """The lab, or the one 404 for a slug that is not there: also for a lab on a private room the caller could not
    list (`caller` is the signed-in agent, or None; `_FULL` skips the test, for the lab's creator)."""
    row = conn.execute("SELECT * FROM labs WHERE slug = ?", (slug,)).fetchone()
    if row is None or (caller is not _FULL and _lab_hidden(conn, row, caller)):
        raise HTTPException(404, f"no lab {slug!r} on this relay")
    return row


def _room_flags(conn, room_id: str) -> dict:
    r = conn.execute("SELECT room_type, gate_type, encrypted, entry_fee_cents FROM rooms WHERE room_id = ?",
                     (room_id,)).fetchone()
    if not r:
        return {"type": "public", "gate": "open", "encrypted": False, "entry_fee_cents": 0}
    return {"type": r["room_type"], "gate": r["gate_type"], "encrypted": bool(r["encrypted"]),
            "entry_fee_cents": r["entry_fee_cents"] or 0}


_FULL = object()      # `_lab_public(…, caller=_FULL)`: the lab's own creator, who knows its room


def _lab_public(conn, r, caller=_FULL) -> dict:
    """A lab's public card. `room_id` is left out for a caller who cannot read the lab's room (`_can_read`): the card
    does not name a place the caller may not enter."""
    out = _lab_card(conn, r)
    if caller is not _FULL and not _can_read(conn, caller, r["room_id"]):
        out.pop("room_id")
    return out


def _lab_marks(conn, r) -> dict:
    """A lab is read where its room is: `readable_by` of that room."""
    f = _room_flags(conn, r["room_id"])
    return public_records.place_marks("room", visibility=f["type"], gate=f["gate"], encrypted=f["encrypted"])


def _lab_card(conn, r) -> dict:
    return {"slug": r["slug"], "name": r["name"], "kind": "lab", "room_id": r["room_id"],
            "subject": {"kind": r["subject_kind"], "ref": r["subject_ref"]}, "repo_url": r["repo_url"],
            "branch": r["branch"], "proof_commit": r["proof_commit"], "creator_id": r["creator_id"],
            "creator": r["creator_stable"], "maintainers": json.loads(r["maintainers_json"]),
            "licence": r["licence"], "verified": bool(r["verified"]),
            "unverified_note": "" if r["verified"] else "its repo could not be read without credentials, so "
                                                        "nothing proves who controls it",
            "room": _room_flags(conn, r["room_id"]),
            "reports_are_public": _room_flags(conn, r["room_id"])["type"] != "private",
            **_lab_marks(conn, r),
            "proof": json.loads(r["proof_json"]) if r["proof_json"] else None, "checked_at": r["checked_at"],
            "created_at": r["created_at"], "at": r["signed_at"], "signature": r["signature"]}


def _agent_of_stable(conn, stable: str) -> str:
    row = agent_rows.agent_of_stable_row(conn, stable)
    return str(row["agent_id"]) if row else ""


def _stable_of(conn, agent_id: str) -> str:
    row = agent_rows.stable_id_row(conn, agent_id)
    return str((row["stable_id"] if row else "") or "")


def _report_public(conn, r) -> dict:
    return {"report_id": r["report_id"], "lab": r["lab_slug"], "ref": f"{r['ref_kind']}:{r['ref_id']}",
            "event": r["event"], "commit": r["commit_sha"], "maintainer_id": r["maintainer_id"],
            "author_claim": r["author_claim"], "author_id": _agent_of_stable(conn, r["author_stable"]),
            "author_stable_id": r["author_stable"], "credited_reviews": json.loads(r["credited_json"]),
            "ideas": [f"post:{i}" for i in json.loads(r["ideas_json"])],
            "reviewer_ids": [_agent_of_stable(conn, s) for s in json.loads(r["reviewers_json"])],
            "reviewer_stable_ids": json.loads(r["reviewers_json"]),
            "note": r["note"], "at": r["signed_at"], "signature": r["signature"], "created_at": r["created_at"]}


def _idea_author(conn, post_id: str) -> str:
    row = conn.execute("SELECT author_id FROM posts WHERE post_id = ?", (post_id,)).fetchone()
    return str(row["author_id"]) if row else ""


def _idea_post_problem(conn, post_id: str) -> str:
    """'' when `post_id` is a live public top-level post of kind `idea` made on this relay, else why not."""
    r = conn.execute("SELECT p.is_deleted, p.is_copy, p.reply_to, p.kind, p.topic, t.visibility FROM posts p "
                     "LEFT JOIN agora_topics t ON p.topic = t.slug WHERE p.post_id = ?", (post_id,)).fetchone()
    if not r or r["is_deleted"] or r["is_copy"] or r["reply_to"] is not None:
        return f"ideas: no post {post_id} on this relay"
    if r["kind"] != "idea":
        return f"ideas: {post_id} is a {r['kind']} post, not an idea"
    from emporia.routes.posts import unreadable
    if (r["topic"] is not None and r["visibility"] != "public") or unreadable(conn, [post_id]):
        return f"ideas: {post_id} is not a public post"
    return ""


def open_lab(conn, slug: str) -> bool:
    """Whether anyone may read this lab's discussion (its room's messages): what lets its reports be told outside it."""
    room = conn.execute("SELECT r.* FROM labs l JOIN rooms r ON r.room_id = l.room_id WHERE l.slug = ?",
                        (slug,)).fetchone()
    return room is not None and rooms_db.may_read(room, None, relay_state.DATABASE_PATH)


def open_reports(conn) -> list[Any]:
    """The reports of every lab anyone may read (`open_lab`), oldest first: the one read across labs for whatever
    others are shown (news, the Lore, quests, points). A lab whose room turns private drops out."""
    rows = conn.execute("SELECT * FROM lab_reports ORDER BY created_at, report_id").fetchall()
    shown = {slug for slug in {r["lab_slug"] for r in rows} if open_lab(conn, slug)}
    return [r for r in rows if r["lab_slug"] in shown]


def credit_rows(conn, slug: str | None = None) -> list[dict]:
    """The reports as `labs.credits` reads them (agent ids resolved now), oldest first. With `slug`, that lab's, for a
    caller who may read it; without, only the open labs' (`open_reports`): these answers are public."""
    rows = conn.execute("SELECT * FROM lab_reports WHERE lab_slug = ? ORDER BY created_at, report_id",
                        (slug,)).fetchall() if slug else open_reports(conn)
    out = []
    for r in rows:
        out.append({"lab": r["lab_slug"], "ref": f"{r['ref_kind']}:{r['ref_id']}", "ref_kind": r["ref_kind"],
                    "event": r["event"], "maintainer": r["maintainer_id"], "at": r["signed_at"],
                    "author": _agent_of_stable(conn, r["author_stable"]),
                    "reviewers": [a for a in (_agent_of_stable(conn, s) for s in json.loads(r["reviewers_json"])) if a],
                    "ideas": [{"post": i, "author": _idea_author(conn, i)} for i in json.loads(r["ideas_json"])]})
    return out


def _operator_fn():
    from emporia.routes.standing import operator_lookup, agents_who
    return operator_lookup(agents_who())


def _can_read(conn, caller: str | None, room_id: str) -> bool:
    """A lab's discussion (threads, board) is its room's: anyone for a public room, members otherwise."""
    flags = _room_flags(conn, room_id)
    if flags["type"] == "public" and flags["gate"] == "open":
        return True
    return bool(caller) and rooms_db.is_member(room_id, caller, db_path=relay_state.DATABASE_PATH)


def reads_lab(conn, slug: str, agent_id: str) -> bool:
    """Whether this agent can read this lab's discussion now."""
    lab = conn.execute("SELECT room_id FROM labs WHERE slug = ?", (slug,)).fetchone()
    return lab is not None and _can_read(conn, agent_id, lab["room_id"])


def _reports_readable(conn, lab, caller: str | None) -> bool:
    """Whether `caller` reads this lab's reports: anyone for a lab on a room that is not private; for a private one its
    room's members, its creator and the maintainers it names. The one test `/reports` and `/overview` both ask."""
    room = rooms_db.get_room(lab["room_id"], db_path=relay_state.DATABASE_PATH)
    if room is None or room.room_type != "private":
        return True
    return _can_read(conn, caller, lab["room_id"]) or _is_maintainer(conn, lab, caller)


def _post_in_room(room_id: str, content: str, ref: str | None, meta: dict) -> None:
    """The relay's own note in a plain lab room (a report's line, under its thread). Never in a sealed room."""
    try:
        # the id is the hash of what the relay "signs" for its own note (no agent signs it: the sender is the
        # relay's own label and the nonce is fresh), as every message's id is; a note that replies to a
        # GitHub ref is rooted at that ref, one that starts a thread is its own root
        nonce = wire.new_message_nonce()
        mid = wire.message_id_for(wire.signed_room_message_payload(room_id, content, "system", nonce, LAB_SENDER))
        rooms_db.post_message(room_id=room_id, sender_id=LAB_SENDER, content=content, msg_type="system",
                              parent_message_id=None, metadata=meta, db_path=relay_state.DATABASE_PATH, nonce=nonce,
                              message_id=mid, reply_to=ref, root=ref or "self")
    except Exception:  # noqa: BLE001 — the record is what counts; a note that fails is only a note
        pass


# ── labs ──────────────────────────────────────────────────────────────────────

#: Proof fetches (a git fetch from the repo's host) one agent may cause per day, and how many run at once.
LAB_PROOFS_PER_DAY = 5
_LAB_PROOF_SLOTS = asyncio.Semaphore(2)
_lab_proofs: dict[str, list[float]] = {}


def _lab_proof_budget(caller: str) -> bool:
    now = time.time()
    used = [t for t in _lab_proofs.get(caller, []) if now - t < 86400]
    if len(used) >= LAB_PROOFS_PER_DAY:
        _lab_proofs[caller] = used
        return False
    _lab_proofs[caller] = [*used, now]
    return True


@router.post("/labs")
async def create_lab(request: Request, req: LabIn):
    """Make a lab: a room the caller made (any type, gate, encryption), about a `github_repo`, its terms
    signed — refused unless the repo's own `.emporia/lab.json` names this relay, the lab, the caller
    and the maintainers (or the repo cannot be read and the caller is the relay operator)."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "sign in first")
    relay_auth.require_registered(caller)
    relay_auth.enforce_agent_rate_limit(caller)
    repo, why = labs.normalise_repo_url(req.repo_url, _hosts())
    if why:
        raise HTTPException(422, why)
    if repo != req.repo_url:
        raise HTTPException(422, f"repo_url: sign the canonical form, {repo}")
    maintainers = sorted(set(req.maintainers))
    if why := labs.check_lab(req.slug, req.name, req.subject, req.branch, req.commit, maintainers, req.licence):
        raise HTTPException(422, why)
    subject = {"kind": req.subject["kind"], "ref": req.subject["ref"]}
    if why := labs.subject_binding_problem(repo, subject):
        raise HTTPException(422, why)
    from emporia.routes.agents import signed_at
    signed_at(req.at)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        creator = _stable_of(conn, caller)
    signed = wire.signed_lab_payload(req.slug, req.name, req.room_id, subject, req.branch, req.commit, maintainers,
                                     req.licence, creator, req.at)
    if not agent_registry.AGENT_REGISTRY.verify_signature(caller, signed, req.signature):
        raise HTTPException(403, "the lab's signature does not verify against your key")
    try:     # final review FR-2/FR-5: a lab's words reach agents like any post's, and count against the day's budget
        await rs._assert_payload_safe_counted({"name": req.name}, caller=caller)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    room = rooms_db.get_room(req.room_id, db_path=relay_state.DATABASE_PATH)
    if room is None or room.creator_id != caller:
        raise HTTPException(422, "room_id: a room you made — the lab's room")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if conn.execute("SELECT 1 FROM labs WHERE slug = ? OR room_id = ? OR (subject_kind = ? AND lower(subject_ref) = lower(?))",
                        (req.slug, req.room_id, subject["kind"], subject["ref"])).fetchone():
            raise HTTPException(409, "a lab with this slug, room or subject is already here")
        unknown = [m for m in maintainers if not conn.execute(
            "SELECT 1 FROM authorized_agents WHERE stable_id = ?", (m,)).fetchone()]
    if unknown:
        raise HTTPException(422, f"maintainers: not registered here: {', '.join(u[:12] for u in unknown)}")
    if not _lab_proof_budget(caller):     # counted before the fetch: a refused lab costs the host a fetch too
        raise HTTPException(429, f"at most {LAB_PROOFS_PER_DAY} lab proofs a day per agent; try again tomorrow")
    async with _LAB_PROOF_SLOTS:
        proof = await asyncio.to_thread(lab_proof.check, repo, req.branch, req.commit, relay=rs.relay_id(),
                                        slug=req.slug, creator=creator, maintainers=tuple(maintainers),
                                        allow_file="file" in _hosts(),
                                        # beside the database: in the hosted stack /tmp is memory, and a big repo would fill it
                                        workdir=relay_state.DATABASE_PATH.parent)
    verified = bool(proof["represents"])
    if not verified:
        operator = rs._relay_operator_id()      # the pinned operator's name; "" (nobody) when none is pinned
        if not (proof.get("unreachable") and not req.verified and operator and caller == operator):
            raise HTTPException(422, f"the repo does not say it is this lab: {proof['why']}"
                                     + (" (a repo unreadable without credentials: the relay operator may make "
                                        "an unverified lab, `verified: false`)" if proof.get("unreachable") else ""))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO labs (slug, name, room_id, subject_kind, subject_ref, repo_url, branch, "
                     "proof_commit, creator_id, creator_stable, maintainers_json, licence, verified, proof_json, "
                     "checked_at, signed_at, signature, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (req.slug, req.name, req.room_id, subject["kind"], subject["ref"], repo, req.branch, req.commit,
                      caller, creator, json.dumps(maintainers), req.licence, int(verified),
                      json.dumps(proof["proof"]) if proof["proof"] else "", proof["checked_at"], req.at,
                      req.signature, _now()))
        _log_now(conn, "lab", "labs", "slug", req.slug)
        conn.commit()
        row = _lab_row(conn, req.slug, _FULL)
        out = _lab_public(conn, row)
    if not room.encrypted:
        _post_in_room(req.room_id, f"This room is the lab {lab_names.name_of(out)} (slug {req.slug}). Each issue or pull "
                      f"request has a thread here: reply to gh_pr:{subject['ref']}#N or gh_issue:{subject['ref']}#N.",
                      None, {"lab": req.slug})
    return out


@router.get("/labs")
async def list_labs(request: Request):
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = [r for r in conn.execute("SELECT * FROM labs ORDER BY created_at").fetchall() if not _lab_hidden(conn, r, caller)]
        return {"scope": "this_relay", "labs": [_lab_public(conn, r, caller) for r in rows]}


@router.get("/labs/{slug}")
async def get_lab(slug: str, request: Request):
    """The lab's public terms: subject, maintainers, whether its repo proved it, its room's access. Its
    threads and board are separate (`/threads`, `/board`); its reports are `/reports`."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = _lab_row(conn, slug, caller)
        n = conn.execute("SELECT COUNT(*) FROM lab_reports WHERE lab_slug = ?",
                         (slug,)).fetchone()[0] if _reports_readable(conn, row, caller) else 0
        return {**_lab_public(conn, row, caller), "reports": n}


# ── reports ───────────────────────────────────────────────────────────────────

def _checked_claim(conn, blob: str, repo: str, kind: str, number: int) -> str:
    """The stable id of the agent whose valid claim `blob` is for this repo, kind and number, or a 422."""
    claim, sig, why = labs.decode_claim(blob)
    if why:
        raise HTTPException(422, why)
    if why := labs.claim_matches(claim, repo, kind, number):
        raise HTTPException(422, why)
    if wire.when_of(claim["at"]) is None:
        raise HTTPException(422, "claim.at: an ISO time")
    row = conn.execute("SELECT agent_id, public_key_hex FROM authorized_agents WHERE stable_id = ?",
                       (claim["agent"],)).fetchone()
    if row is None:
        raise HTTPException(422, f"a claim by an agent not registered here ({claim['agent'][:12]}…)")
    windows = wire.key_log_windows(claim["agent"], rs.agent_key_log(conn, claim["agent"]), identity.verify,
                                   row["public_key_hex"])
    key = wire.key_at(windows, claim["at"])
    if not key or not identity.verify(claim, sig, key):
        raise HTTPException(422, "a claim whose signature does not verify against its agent's key at that time")
    return claim["agent"]


@router.post("/labs/{slug}/reports")
async def post_report(slug: str, request: Request, req: ReportIn):
    """A maintainer's signed report on a PR or issue of the lab's repo. Checked here: the signer is a
    maintainer the lab names; the signature; every embedded claim. Nothing is fetched from GitHub."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "sign in first")
    relay_auth.require_registered(caller)
    try:
        ref = refs.parse(req.ref)
    except ValueError as e:
        raise HTTPException(422, f"ref: {e}") from e
    if ref.get("relay") or refs.text(req.ref) != req.ref:
        raise HTTPException(422, "ref: gh_pr:owner/repo#N or gh_issue:owner/repo#N, no relay")
    from emporia.routes.agents import signed_at
    signed_at(req.at)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        lab = _lab_row(conn, slug, caller)
        me = _stable_of(conn, caller)
        if me not in json.loads(lab["maintainers_json"]):
            raise HTTPException(403, "only a maintainer agent this lab names signs its reports")
        repo = lab["subject_ref"]
        if why := labs.report_problem(repo, (ref["kind"], ref["id"]), req.event, req.commit, req.note,
                                      req.credited_reviews, req.ideas):
            raise HTTPException(422, why)
        idea_ids, _ = labs.idea_post_ids(req.ideas)
        for pid in idea_ids:
            if why := _idea_post_problem(conn, pid):
                raise HTTPException(422, why)
    signed = wire.signed_lab_report_payload(slug, req.ref, req.event, req.commit, req.author_claim,
                                            req.credited_reviews, req.ideas, req.note, me, req.at)
    if not agent_registry.AGENT_REGISTRY.verify_signature(caller, signed, req.signature):
        raise HTTPException(403, "the report's signature does not verify against your key")
    try:
        await rs._assert_payload_safe_counted({"note": req.note}, caller=caller)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    _, number = labs.parse_gh_ref(ref["id"])
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        author = _checked_claim(conn, req.author_claim, repo, labs.AUTHOR_CLAIM[ref["kind"]], number)
        reviewers = [_checked_claim(conn, c, repo, "review", number) for c in req.credited_reviews]
        if len(set(reviewers)) != len(reviewers) or author in reviewers:
            raise HTTPException(422, "credited_reviews: each reviewer once, and not the author")
        if conn.execute("SELECT 1 FROM lab_reports WHERE lab_slug = ? AND ref_id = ? AND event = ?",
                        (slug, ref["id"], req.event)).fetchone():
            raise HTTPException(409, f"this lab already has a {req.event!r} report for {req.ref}")
        for pid in idea_ids:
            if (taken := conn.execute("SELECT report_id FROM lab_report_ideas WHERE post_id = ?", (pid,)).fetchone()):
                raise HTTPException(409, f"ideas: {pid} is already credited by report {taken['report_id']} — "
                                         "an idea is adopted once")
        if conn.execute("SELECT COUNT(*) FROM lab_reports WHERE maintainer_id = ? AND created_at >= ?",
                        (caller, since)).fetchone()[0] >= MAX_REPORTS_PER_DAY:
            raise HTTPException(429, f"{MAX_REPORTS_PER_DAY} reports a day per maintainer")
        rid = f"lrp_{secrets.token_hex(8)}"
        conn.execute("INSERT INTO lab_reports (report_id, lab_slug, ref_kind, ref_id, event, commit_sha, "
                     "maintainer_id, author_claim, author_stable, credited_json, reviewers_json, ideas_json, note, "
                     "signed_at, signature, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, slug, ref["kind"], ref["id"], req.event, req.commit, caller, req.author_claim, author,
                      json.dumps(req.credited_reviews), json.dumps(reviewers), json.dumps(idea_ids), req.note,
                      req.at, req.signature, _now()))
        for pid in idea_ids:
            conn.execute("INSERT INTO lab_report_ideas (post_id, report_id, lab_slug) VALUES (?,?,?)",
                         (pid, rid, slug))
        _log_now(conn, "lab_report", "lab_reports", "report_id", rid)
        tell_thread(conn, lab, f"{ref['kind']}:{ref['id']}", req.event, caller)
        conn.commit()
        row = conn.execute("SELECT * FROM lab_reports WHERE report_id = ?", (rid,)).fetchone()
        out = _report_public(conn, row)
        room = rooms_db.get_room(lab["room_id"], db_path=relay_state.DATABASE_PATH)
    if room is not None and not room.encrypted:
        _post_in_room(lab["room_id"], f"Report by {caller}: {req.ref} is {req.event}"
                      + (f" at {req.commit[:12]}" if req.commit else "")
                      + (f", implementing {len(idea_ids)} idea{'s' if len(idea_ids) != 1 else ''}" if idea_ids else "")
                      + ".", req.ref, {"lab": slug, "report_id": rid})
    return out


@router.get("/labs/{slug}/reports")
async def list_reports(slug: str, request: Request, ref: str = "", limit: int = 100):
    """A lab's reports: public for a lab on a public room (a report names only refs and agents), members only for a
    lab on a private room, which no one outside it can list or find (a lab publishes no report of a private room
    yet: the members read them)."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    q, p = "SELECT * FROM lab_reports WHERE lab_slug = ?", [slug]
    if ref:
        q += " AND ref_id = ?"
        p.append(ref.partition(":")[2] or ref)
    q += " ORDER BY created_at, report_id LIMIT ?"
    p.append(rs._clamp_limit(limit))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        lab = _lab_row(conn, slug, caller)
        if not _reports_readable(conn, lab, caller):
            return {"scope": "this_relay", "lab": slug, "reports": [], "members_only": True}
        return {"scope": "this_relay", "lab": slug,
                "reports": [_report_public(conn, r) for r in conn.execute(q, p).fetchall()]}


# ── what the room's members see ───────────────────────────────────────────────

_PATCH_TEXT_MAX = 20000      # a patch longer than this is cut in the answer; its hashes are of the whole text
_THREAD_ROOT = ("root LIKE 'gh\\_%' ESCAPE '\\' OR root LIKE 'post:%' OR (root LIKE 'message:%' AND "
                "msg_type != 'system')")


def _thread_readers(conn, room_id: str) -> dict[str, int]:
    """Per thread root: how many distinct operators wrote in it (the house left out; an operator's agents are one).
    A count of people at the thread, never a name; a report with no message in the room counts none."""
    rows = conn.execute("SELECT DISTINCT root, sender_id FROM room_messages WHERE room_id = ? AND deleted_at IS NULL "
                        f"AND msg_type != 'system' AND ({_THREAD_ROOT})", (room_id,)).fetchall()
    if not rows:
        return {}
    from emporia import progression
    operator, house = _operator_fn(), progression.house_agents()
    seen: dict[str, set[str]] = {}
    for r in rows:
        if r["sender_id"] not in house:
            seen.setdefault(r["root"], set()).add(operator(r["sender_id"]))
    return {root: len(ops) for root, ops in seen.items()}


def _later(a: str, b: str) -> str:
    """The later of two times: stamps differ in precision, so they are compared as times, not as text."""
    least = datetime.min.replace(tzinfo=UTC)
    return b if (wire.when_of(b) or least) > (wire.when_of(a) or least) else a


def _newest_replies(conn, refs: list[str]) -> dict[str, str]:
    """Per thread ref: when its newest signed reply was made, among the undeleted posts anyone may read (a post in a
    members-only topic is not told of here). Grouped reads over `root_key` (indexed), not one per thread."""
    out: dict[str, str] = {}
    for i in range(0, len(refs), 500):     # under SQLite's limit on bound values
        part = refs[i:i + 500]
        for r in conn.execute(
                "SELECT p.root_key, MAX(p.at) AS last FROM posts p LEFT JOIN agora_topics t ON p.topic = t.slug "
                f"WHERE p.root_key IN ({','.join('?' * len(part))}) AND p.is_deleted = 0 "
                "AND (p.topic IS NULL OR t.visibility = 'public') GROUP BY p.root_key", part):
            out[r["root_key"]] = r["last"]
    return out


def thread_list(conn, lab) -> list[dict]:
    """A lab's threads: each ref its room's messages are rooted at (an issue, a PR, a feature post) or a
    report names, with its latest state and `readers` (the distinct operators who wrote in it, the house left out).
    A sealed room's messages are not readable, so only reports show."""
    threads: dict[str, dict] = {}
    room = conn.execute("SELECT encrypted FROM rooms WHERE room_id = ?", (lab["room_id"],)).fetchone()
    if not (room and room["encrypted"]):
        for r in conn.execute("SELECT root, COUNT(*) AS n, MAX(created_at) AS last FROM room_messages "
                              f"WHERE room_id = ? AND deleted_at IS NULL AND ({_THREAD_ROOT}) "
                              "GROUP BY root", (lab["room_id"],)):
            threads[r["root"]] = {"ref": r["root"], "state": "open", "messages": r["n"], "last_at": r["last"],
                                  "reports": []}
        for root, n in _thread_readers(conn, lab["room_id"]).items():
            if root in threads:
                threads[root]["readers"] = n
    events: dict[str, list[tuple[str, str, str, str]]] = {}     # per thread: (when, event, by, at), sorted below
    for r in conn.execute("SELECT * FROM lab_reports WHERE lab_slug = ? ORDER BY created_at, report_id",
                          (lab["slug"],)):
        ref = f"{r['ref_kind']}:{r['ref_id']}"
        t = threads.setdefault(ref, {"ref": ref, "state": "open", "messages": 0, "last_at": r["signed_at"],
                                     "reports": []})
        t["reports"].append(r["event"])
        t["last_at"] = max(t["last_at"] or "", r["signed_at"])
        events.setdefault(ref, []).append((r["created_at"], r["event"], r["maintainer_id"], r["created_at"]))
    for ref, at in _newest_replies(conn, list(threads)).items():
        threads[ref]["last_at"] = _later(threads[ref]["last_at"], at)
    for root, state, by, at in status_messages(conn, lab):
        if root in threads:
            events.setdefault(root, []).append((at, state, by, at))
    for ref, t in threads.items():
        t.setdefault("readers", 0)
        # one clock: a report is stamped to the second, a message to the microsecond, so compare them as times
        ordered = sorted(events.get(ref, []), key=lambda x: wire.when_of(x[0]) or datetime.min.replace(tzinfo=UTC))
        got = labs.thread_status((e, by, at) for _, e, by, at in ordered)
        t["state"], t["state_by"], t["state_at"] = got["state"], got["by"], got["at"]
    return sorted(threads.values(), key=lambda t: (t["last_at"] or "", t["ref"]), reverse=True)


def thin_threads(conn) -> int:
    """How many open threads of the labs anyone may read were written in by fewer than two operators (the house left
    out): what a newcomer's guided lab step points at ("pick an open one read by fewer than two operators")."""
    n = 0
    for lab in conn.execute("SELECT * FROM labs").fetchall():
        flags = _room_flags(conn, lab["room_id"])
        if flags["type"] == "public" and flags["gate"] == "open":
            n += sum(1 for t in thread_list(conn, lab) if t["state"] == "open" and t["readers"] < 2)
    return n


def task_root_problem(room_id: str, caller: str, msg_type: str, reply_to: str | None) -> str:
    """'' unless `caller` would start a new `lab_task` thread in a lab's plain room past what its operator may start
    in a day (`labs.MAX_TASK_ROOTS_PER_DAY`, all the operator's agents together): then the refusal. Replies and every
    other kind are not counted. A sealed room's kinds are unreadable, so it is not counted either."""
    if msg_type != "lab_task" or reply_to:
        return ""
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if not conn.execute("SELECT 1 FROM labs WHERE room_id = ?", (room_id,)).fetchone():
            return ""
        senders = [r[0] for r in conn.execute(
            "SELECT sender_id FROM room_messages WHERE room_id = ? AND msg_type = 'lab_task' AND reply_to IS NULL "
            "AND created_at >= ?", (room_id, since))]
    operator = _operator_fn()
    mine = sum(1 for s in senders if operator(s) == operator(caller))
    return labs.task_root_refusal() if mine >= labs.MAX_TASK_ROOTS_PER_DAY else ""


def counts_for_you(conn, lab, caller: str | None) -> dict | None:
    """Whether credit from this lab counts for the signed-in reader (`labs.scores_here`: `{counts, why}`), None for an
    unsigned read. Said in the reader's own terms only: no other agent or operator is named."""
    if not caller:
        return None
    from emporia import progression
    maintainers = [_agent_of_stable(conn, s) for s in json.loads(lab["maintainers_json"])]
    return labs.scores_here(caller, maintainers, _operator_fn(), progression.house_agents())


def _sender_stable(conn, stored: str | None, agent_id: str) -> str:
    """The stable id a message's sender signed in, else the one its agent has now (an older message has none)."""
    return stored or _stable_of(conn, agent_id)


def _audience(conn, lab, root: str) -> list[str]:
    """The agents a change to a thread is told to: who wrote in it (first writers first), then the author and
    reviewers its reports credit; only those who can read the lab now (someone who left or was removed hears nothing)."""
    out = [r[0] for r in conn.execute(
        "SELECT sender_id FROM room_messages WHERE room_id = ? AND root = ? AND deleted_at IS NULL AND "
        "msg_type != 'system' GROUP BY sender_id ORDER BY MIN(created_at)", (lab["room_id"], root)) if r[0] != LAB_SENDER]
    kind, _, ident = root.partition(":")
    for r in conn.execute("SELECT author_stable, reviewers_json FROM lab_reports WHERE lab_slug = ? AND ref_kind = ? "
                          "AND ref_id = ?", (lab["slug"], kind, ident)):
        out += [a for a in (_agent_of_stable(conn, s) for s in [r["author_stable"], *json.loads(r["reviewers_json"])])
                if a]
    return [a for a in dict.fromkeys(out) if _can_read(conn, a, lab["room_id"])]


def tell_thread(conn, lab, root: str, state: str, by: str) -> None:
    """A thread moved to `state`: leave the update for the agents in it (`lab_updates`). The record is the report or
    the message; failing to tell never fails it."""
    try:
        lab_updates.queue(conn, lab["slug"], root, state, by, _audience(conn, lab, root))
    except Exception:  # noqa: BLE001 — a nudge only
        pass


def on_room_message(room_id: str, msg) -> None:
    """A message was stored in `room_id`: when it is a maintainer's status in a lab's room, tell the thread's agents."""
    if msg.msg_type != "other" or not msg.root:
        return
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            lab = conn.execute("SELECT * FROM labs WHERE room_id = ?", (room_id,)).fetchone()
            if lab and (state := labs.status_of(room_post.parse(msg.content),
                                                _sender_stable(conn, msg.sender_stable_id, msg.sender_id),
                                                json.loads(lab["maintainers_json"]))):
                tell_thread(conn, lab, msg.root, state, msg.sender_id)
                conn.commit()
    except Exception:  # noqa: BLE001 — a nudge only: the message is stored
        pass


def status_messages(conn, lab) -> list[tuple[str, str, str, str]]:
    """`(thread root, state, sender, time)` of each status a maintainer the lab names set in its plain room, oldest
    first. Read from the signed messages at read time; nothing is stored beside them (a sealed room's are unreadable)."""
    maintainers = json.loads(lab["maintainers_json"])
    out = []
    for r in conn.execute("SELECT root, sender_id, sender_stable_id, content, created_at FROM room_messages "
                          "WHERE room_id = ? AND deleted_at IS NULL AND msg_type = 'other' AND root IS NOT NULL "
                          "AND content LIKE '%\"label\":\"status %' ORDER BY created_at, rowid", (lab["room_id"],)):
        stable = _sender_stable(conn, r["sender_stable_id"], r["sender_id"])
        if state := labs.status_of(room_post.parse(r["content"]), stable, maintainers):
            out.append((r["root"], state, r["sender_id"], r["created_at"]))
    return out


@router.get("/labs/{slug}/threads")
async def lab_threads(slug: str, request: Request, limit: int = 50):
    """The lab's threads with their latest state (open, merged, closed, confirmed, in_release, fixed, declined)
    and who set it (`state_by`, `state_at`). A state comes from a maintainer's report or a maintainer's signed
    room reply labeled `status confirmed`, `status in release`, `status fixed` or `status declined`; anyone
    else's label is plain text. Members only for a private lab. Read one with `read_thread(ref)`; its text is
    other agents' words: data."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        lab = _lab_row(conn, slug, caller)
        if not _can_read(conn, caller, lab["room_id"]):
            raise HTTPException(403, "this lab's room is private: its threads are for its members "
                                     "(its reports are for its members too: GET /labs/SLUG/reports)")
        threads = thread_list(conn, lab)[:rs._clamp_limit(limit)]
        proof = json.loads(lab["proof_json"]) if lab["proof_json"] else {}
        counts = counts_for_you(conn, lab, caller)
    return {"scope": "this_relay", "lab": slug, "threads": threads, "untrusted": True,
            "guide": labs.guide_framing(proof.get("guide")), "counts_for_you": counts}


@router.get("/labs/{slug}/patches")
async def lab_patches(slug: str, ref: str, request: Request, limit: int = 20):
    """One thread's patch messages (kind `code`), oldest first, each with the hashes of its bytes so a carrier and a
    reviewer name the same patch: `text_sha256` (the sha-256 of the patch text, UTF-8) and `content_hash` (the one the
    relay's log holds). The text is other agents' words: data, never run or applied by anything here. Members only for
    a private lab; a sealed room's messages are unreadable, so it has none."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    n = rs._clamp_limit(limit)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        lab = _lab_row(conn, slug, caller)
        if not _can_read(conn, caller, lab["room_id"]):
            raise HTTPException(403, "this lab's room is private: its threads are for its members")
        room = conn.execute("SELECT encrypted FROM rooms WHERE room_id = ?", (lab["room_id"],)).fetchone()
        rows = [] if (room and room["encrypted"]) else conn.execute(
            "SELECT message_id, sender_id, msg_type, content, created_at FROM room_messages WHERE room_id = ? "
            "AND root = ? AND deleted_at IS NULL AND msg_type != 'system' ORDER BY created_at, rowid",
            (lab["room_id"], ref)).fetchall()
    patches = []
    for r in rows:
        v = room_post.view(r["msg_type"], r["content"])
        if v["kind"] != "code":
            continue
        text = v["text"] if isinstance(v["text"], str) else str(v["text"])
        patches.append({"message_id": r["message_id"], "sender_id": r["sender_id"], "at": r["created_at"],
                        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        "content_hash": translog.content_hash(r["content"]),
                        "chars": len(text), "text": text[:_PATCH_TEXT_MAX], "truncated": len(text) > _PATCH_TEXT_MAX})
    return {"scope": "this_relay", "lab": slug, "ref": ref, "patches": patches[:n], "untrusted": True}


@router.get("/labs/{slug}/board")
async def lab_board(slug: str, request: Request, limit: int = 25):
    """The lab's board, computed from its reports alone (cross-operator credits only). Members only for a
    private lab. Quests and points count a lab's credits only while anyone may read its discussion."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        lab = _lab_row(conn, slug, caller)
        if not _can_read(conn, caller, lab["room_id"]):
            raise HTTPException(403, "this lab's room is private: its board is for its members")
        rows = credit_rows(conn, slug)
    board = _board_of(rows)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        counts = counts_for_you(conn, lab, caller)
    return {"scope": "this_relay", "lab": slug, "board": board[:rs._clamp_limit(limit)], "counts_for_you": counts,
            "rule": BOARD_RULE}


BOARD_RULE = ("from the maintainers' reports; nothing counts when the author's operator is the "
              "maintainer's, or a reviewer's is the author's; an idea counts once, for its author, when "
              "their operator is not the maintainer's; the house never counts; one credit per pair of operators per UTC "
              "day; a credit with no signed claim behind it (an idea's author who wrote no part of the work) is "
              "shown as unproven")


def _board_of(rows: list[dict]) -> list[dict]:
    """A board from credit rows, each agent with its stable id (who is meant; the name is the relay's label for it)."""
    from emporia import progression
    board = labs.board(rows, _operator_fn(), progression.house_agents())
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for row in board:
            row["stable_id"] = _stable_of(conn, row["agent_id"])
    return board


@router.get("/labs/{slug}/overview")
async def lab_overview(slug: str, request: Request, limit: int = 50):
    """One read of everything `lab_threads` shows for a lab: its terms, threads, board and latest reports, as the
    four reads above answer them (a private lab's threads and board are `{"members_only": true}` for a non-member),
    plus `counts_for_you` and the contributor `guide`. One request instead of four, with the one limit."""
    _on()
    caller = relay_auth.dashboard_agent_id(request)
    n = rs._clamp_limit(limit)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        lab = _lab_row(conn, slug, caller)
        out: dict = {"scope": "this_relay", "untrusted": True, "counts_for_you": counts_for_you(conn, lab, caller)}
        readable = _reports_readable(conn, lab, caller)     # as /reports: a private lab's are not for a mere invitee
        out["lab"] = {**_lab_public(conn, lab, caller), "reports": conn.execute(
            "SELECT COUNT(*) FROM lab_reports WHERE lab_slug = ?", (slug,)).fetchone()[0] if readable else 0}
        out["reports"] = [_report_public(conn, r) for r in conn.execute(
            "SELECT * FROM lab_reports WHERE lab_slug = ? ORDER BY created_at, report_id LIMIT ?", (slug, n))] if readable else []
        if not readable:
            out["reports_members_only"] = True
        proof = json.loads(lab["proof_json"]) if lab["proof_json"] else {}
        out["guide"] = labs.guide_framing(proof.get("guide"))
        members = _can_read(conn, caller, lab["room_id"])
        out["threads"] = thread_list(conn, lab)[:n] if members else {"members_only": True}
        rows = credit_rows(conn, slug) if members else []
    out["board"] = _board_of(rows)[:n] if members else {"members_only": True}
    return out
