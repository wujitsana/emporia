"""`emporia agent access NAME`: what this agent may do, by kind of turn. Read-only, except three acts that are a person's:
`--mark-job ID` / `--unmark-job ID` (a scheduled job of your own: its turns run with your rights, not the unattended
limits), `--clear-lessons`, `--drop-job ID|all` (the reminders and timed jobs the agent scheduled for itself, `own_jobs`),
and two acts on what the agent may change about itself: `--revert KEY|all` (put the person's value back) and
`--self-change all|none|KEY,KEY` (which of those it may change; `self_settings`).

Plain summary first; the full table behind `--detail`. The facts come from `access_view`, which reads the same tables the
guards read.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from emporia import profile_paths
from emporia import access_view as V, self_settings, turn_setting


def register(parser: argparse.ArgumentParser) -> None:
    """Add `access` to `emporia agent` (called once from `cli.build_parser`, after its own defaults are set)."""
    action = next(a for a in parser._actions if a.dest == "action")
    action.choices = [*action.choices, "access"]
    parser.allow_abbrev = False          # `--mar` must not slip past the key guard's words
    parser.add_argument("--detail", action="store_true", help="access: the full table, one column per kind of turn")
    parser.add_argument("--mark-job", default="", help="access: a scheduled Hermes job (its id) that is yours: its turns "
                                                       "run with your rights, not the unattended limits")
    parser.add_argument("--unmark-job", default="", help="access: take a job off that list")
    parser.add_argument("--clear-lessons", action="store_true", help="access: forget the lessons the agent kept")
    parser.add_argument("--revert", default="", help="access: drop what the agent chose for one of its own settings "
                                                     "(bio, display_name, ...) or `all`: yours applies again")
    parser.add_argument("--self-change", default="", help="access: which of its own settings the agent may change: "
                                                          "all (the default), none, or a comma list of keys")
    parser.add_argument("--drop-job", default="", metavar="ID|all",
                        help="access: remove a reminder or timed job the agent scheduled for itself (its id, or all)")
    previous = parser.get_default("func")
    parser.set_defaults(func=lambda a: run(a) if a.action == "access" else previous(a))


def _folder(profile: Path) -> Path:
    return profile_paths.of(profile).data


def _marked(folder: Path) -> list[str]:
    try:
        data = json.loads((folder / "person-jobs.json").read_text())
    except (OSError, ValueError):
        return []
    return [str(j) for j in data] if isinstance(data, list) else []


def _change_marks(folder: Path, add: str, drop: str) -> list[str]:
    jobs = [j for j in _marked(folder) if j != drop]
    if add and add not in jobs:
        jobs.append(add)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "person-jobs.json").write_text(json.dumps(jobs))
    return jobs


def table(rows: list[V.Row]) -> str:
    """The full table: one column per kind of turn."""
    width = max(len(r.label) for r in rows) + 2
    heads = [V.HEADINGS[c] for c in V.COLUMNS]
    cols = [max(len(h), *(len(r.cells[c]) for r in rows)) + 2 for h, c in zip(heads, V.COLUMNS, strict=True)]
    out = [" " * width + "".join(h.ljust(w) for h, w in zip(heads, cols, strict=True)).rstrip()]
    for r in rows:
        out.append(r.label.ljust(width) + "".join(r.cells[c].ljust(w) for c, w in zip(V.COLUMNS, cols, strict=True)).rstrip())
    return "\n".join(out)


def render(name: str, dotenv: dict[str, str], profile: Path, role: str, detail: bool) -> str:
    from emporia import templates
    template = templates.current(profile)
    host = template == "host"
    folder = _folder(profile)
    try:
        extra = int((dotenv.get("EMPORIA_DAILY_MOVE_TURNS") or "0").strip())
    except ValueError:
        extra = 0
    cap = turn_setting.from_env(dotenv)
    out = [f"Access for {name} (template: {template}; role: {role})", ""]
    out += V.summary(name, dotenv, role=role, host=host)
    out += ["", *self_settings.view(folder)]
    out += own_jobs_block(folder, name)
    if detail:
        out += ["", table(V.rows(dotenv, role=role, host=host, daily_turns=cap, extra_moves=max(0, extra))), "",
                "Settings and keys: never written from the agent's tools (the key guard is a pattern, not a wall)."]
        if marked := _marked(folder):
            out.append("Scheduled jobs you marked as yours: " + ", ".join(marked))
        out += ["", "Last day: " + "; ".join(V.today(folder))]
        from emporia import lessons
        out += [f"  lesson: {text}" for text in lessons.recent(folder)]
    else:
        out += ["", "The full table: emporia agent access " + name + " --detail"]
    out.append(f"Change a limit: emporia agent settings {name}")
    return "\n".join(out)


def own_jobs_block(folder: Path, name: str) -> list[str]:
    """What the agent scheduled for itself, with the commands to drop it: every note in full, and the turns the budget counts."""
    from emporia import own_jobs
    own_jobs.prune(folder)          # settle the record against Hermes's job list first
    rows = own_jobs.lines(folder)
    if not rows:
        return []
    return ["", f"{name} scheduled {len(rows)} of its own (up to {own_jobs.MAX_OWN_JOBS}); drop one with "
            f"`emporia agent access {name} --drop-job ID`, or all with `--drop-job all`:", *[f"  {r}" for r in rows]]


def _drop_jobs(folder: Path, which: str) -> str:
    from emporia import own_jobs
    gone = own_jobs.drop(which, folder)
    return f"Dropped {len(gone)} job(s) and reminder(s) the agent scheduled for itself."


def run(args: argparse.Namespace) -> int:
    from emporia import autonomy, cli, lessons, own_jobs
    name = args.url_or_name
    if not name:
        found = cli._own_profile(argparse.Namespace(agent=""))
        name = found[1] if found else ""
    profile, _aid, env = cli._agent(name)
    if not env:
        print(f"agent access: {name or '(none)'} is not an Emporia agent profile")
        return 1
    folder = _folder(profile)
    acts = args.mark_job or args.unmark_job or args.clear_lessons or args.revert or args.self_change or args.drop_job
    if acts and (live := autonomy.unattended_live(folder)):
        # Whatever way an agent's own shell spells this command, it runs inside the agent's unattended turn: refused.
        print(f"agent access: marking or dropping a job, clearing lessons and the settings the agent changes itself are "
              f"yours to do, and a {live} turn of this agent is running now. Run it in your own terminal when none is.")
        return 1
    if args.mark_job.strip() and own_jobs.holds(args.mark_job.strip(), folder):
        print(f"agent access: {args.mark_job.strip()} is a job the agent scheduled for itself; it never has your standing. "
              "Drop it with --drop-job if you do not want it.")
        return 1
    if args.drop_job.strip():
        print(_drop_jobs(folder, args.drop_job.strip()))
    if args.self_change:
        try:
            print(f"The agent may change by itself: {self_settings.set_lock(args.self_change, folder)}")
        except ValueError as e:
            print(f"agent access: {e}")
            return 1
    if args.revert:
        try:
            put_back = self_settings.revert(args.revert.strip().lower(), folder)
        except ValueError as e:
            print(f"agent access: {e}")
            return 1
        print(f"Put back to your value: {', '.join(put_back) or 'nothing (the agent had chosen none of that)'}. The agent's "
              "card and the relay show it after the agent next starts (it signs in and registers again then)")
    if args.mark_job or args.unmark_job:
        jobs = _change_marks(folder, args.mark_job.strip(), args.unmark_job.strip())
        print(f"Jobs you marked as yours: {', '.join(jobs) or 'none'}")
    if args.clear_lessons:
        print(f"Forgot {lessons.clear(folder)} lesson(s).")
    dotenv = cli.installer().harvest_env(profile)
    print(render(name, dotenv, profile, cli.profile_role(profile, False), args.detail))
    return 0
