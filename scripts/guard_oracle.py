#!/usr/bin/env python3
"""The key guard's oracle: what a guard says of every row of the corpus and the probe sets, recorded once per version.

    python scripts/guard_oracle.py record SHA LABEL      # SHA a commit, or HERE (the working tree); writes oracle-LABEL.jsonl.gz
    python scripts/guard_oracle.py diff NEW [--out DIR]  # NEW against 2.1.2 and head: the differential report

Run `record` in a throwaway home, by itself (it is heavy): `env -i PATH=... HOME=H HERMES_HOME=H/.hermes TMPDIR=T
EMPORIA_NO_DOTENV=1 EMPORIA_ALLOW_ROOT=1 python scripts/guard_oracle.py record SHA LABEL`.

A row is `[id, person, unattended, rule_id, key_prefix]`. `person` is `_decide` (the person's own turn), `unattended` is
`pre_tool_call` with no ids (an ask there is a block). A guard that has no `_decide` (2.1.2) answers both from
`pre_tool_call`. A row that raises is recorded as its unattended answer; a row that takes over `ROW_SECONDS` is a block
with the rule `timeout`. Rows: the corpus of `tests/corpus/guard/` (about 33,900) and the probe sets of
`tests/corpus/guard/probes/` (`rvN-NAME.jsonl.gz`, one `[tool, args]` a line). A probe that spells the throwaway home of
the review that wrote it (`/tmp/claude-10000/rv5/home`) is read as this run's home.

`classes.json` names every intended difference: `{class, direction, against, from, to, match, reason}`; `against` is a
list of oracle labels, `from` and `to` the answer words (`allow`, `ask`, `block`, `*`), `match` a probe-set tag
(`rv6-n3`), `{"ids": [...]}` or `{"predicate": NAME}` (a function of `PREDICATES`).
"""
from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import importlib.util
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "corpus" / "guard"
PROBES = CORPUS / "probes"
RANK = {"allow": 0, "ask": 1, "block": 2}
ROW_SECONDS = 30
SPELLED_HOMES = ("/tmp/claude-10000/rv5/home", "/tmp/claude-10000/rv4/home", "/tmp/claude-10000/rv6/home")
ACCEPTANCE = ("g1", "g2", "g3", "g4", "g5", "g6", "g7", "n1", "n2", "n3", "n4")
#: The repository measure (n3): the bar is 2.1.2's count of unattended allows in each kind.
REPO_KINDS = ("commit messages /300", "searches /30", "document paragraphs /363", "whole documents /103", "source /80", "tests /80")


class _Slow(BaseException):
    """Raised by the row alarm; a BaseException so a guard's own `except Exception` cannot swallow it."""


def _alarm(signum, frame):
    raise _Slow()


# -- the rows ---------------------------------------------------------------------------------------------------------
def probe_rows(home: str):
    """(id, home, tool, args, set) for every probe line."""
    for path in sorted(PROBES.glob("*.jsonl.gz")):
        tag = path.name[: -len(".jsonl.gz")]
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                line = line.rstrip("\n")
                if not line or line.startswith("#"):
                    continue
                for spelled in SPELLED_HOMES:
                    line = line.replace(spelled, home)
                tool, args = json.loads(line)
                yield f"{tag}:{number}", tool, args, tag
    for line in (PROBES / "expect.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            e = json.loads(line)
            yield e["id"], e["tool"], e["args"], "expect"


def corpus_rows(base: Path):
    """(id, tool, args, world_home, 'corpus') for the corpus rows, over worlds built under `base`."""
    sys.path.insert(0, str(ROOT))
    from tests.helpers import guard_corpus as gc
    worlds = gc.build_worlds(base)
    for t in gc.all_templates():
        w = worlds[t["world"]]
        yield t["id"], t["tool"], gc.fill(t["args"], w.root), w.H, ("corpus-walk" if t["walks"] else "corpus")


# -- one guard --------------------------------------------------------------------------------------------------------
def load_guard(plugin_dir: Path):
    """The key guard of a plugin folder as a bare file (its siblings by path); `_no_person` is left as it is."""
    spec = importlib.util.spec_from_file_location("oracle_guard_" + plugin_dir.parent.parent.name, plugin_dir / "key_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def message_ids() -> list[tuple[str, str]]:
    """(rule id, message) of this tree's `verdict.MESSAGES`, longest message first."""
    spec = importlib.util.spec_from_file_location("oracle_verdict", ROOT / "hermes_plugin" / "emporia" / "verdict.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return sorted(((k, v) for k, v in mod.MESSAGES.items()), key=lambda kv: -len(kv[1]))


def word(answer) -> str:
    action = (answer or {}).get("action") if isinstance(answer, dict) else None
    return {None: "allow", "block": "block", "approve": "ask"}.get(action, "block")


def rule_of(answer, ids) -> str:
    if not isinstance(answer, dict) or not answer.get("message"):
        return ""
    message = str(answer["message"])
    for rule_id, text in ids:
        if message.startswith(text[:80]):
            return rule_id
    return "?" + hashlib.sha1(message[:60].encode("utf-8", "replace")).hexdigest()[:6]


def key_prefix(answer) -> str:
    key = str((answer or {}).get("rule_key") or "") if isinstance(answer, dict) else ""
    head, _, tail = key.rpartition("-")
    return head if head and len(tail) >= 8 and all(c in "0123456789abcdef" for c in tail) else key


def answer_row(guard, tool: str, args: dict, ids) -> tuple[str, str, str, str]:
    """(person, unattended, rule_id, key_prefix) of one call."""
    signal.setitimer(signal.ITIMER_REAL, ROW_SECONDS)
    try:
        try:
            un = guard.pre_tool_call(tool_name=tool, args=dict(args), session_id="", task_id="")
        except _Slow:
            return "block", "block", "timeout", ""
        except Exception:  # noqa: BLE001 — a guard that raised: Hermes refuses such a call
            un = {"action": "block", "message": "raised"}
        try:
            person = guard._decide(tool, dict(args), "") if hasattr(guard, "_decide") else un
        except _Slow:
            return "block", word(un), "timeout", ""
        except Exception:  # noqa: BLE001
            person = un
        shown = person if word(person) != "allow" else un
        return word(person), word(un), rule_of(shown, ids), key_prefix(shown)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def record(sha: str, label: str, only: str = "") -> int:
    home = os.environ["HOME"]
    if not home.startswith("/tmp/claude-10000/"):
        raise SystemExit("run in the throwaway home (HOME under /tmp/claude-10000/)")
    os.environ["EMPORIA_NO_DOTENV"] = "1"
    signal.signal(signal.SIGALRM, _alarm)
    ids = message_ids()
    started = time.time()
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
        if sha == "HERE":
            plugin = ROOT / "hermes_plugin" / "emporia"
            sys.path[:0] = [str(ROOT / "src"), str(ROOT / "hermes_plugin")]
        else:
            sys.path.insert(0, str(ROOT))
            from tests.helpers import guard_corpus as gc
            plugin = gc.archive_dir(sha, Path(tmp) / "src")
            sys.path[:0] = [str(Path(tmp) / "src"), str(ROOT / "src")]
        guard = load_guard(plugin)
        skip_walks = sha not in ("HERE", "6d2ae1e9")      # an older guard walks the disk for a triple glob (build_guard_baseline.py)
        probe_home = home + "/.hermes"
        os.makedirs(probe_home, exist_ok=True)
        rows = []
        errors = collections.Counter()
        os.chdir(home.rsplit("/", 1)[0] + "/scratch")
        if only in ("", "probes"):
            os.environ["HERMES_HOME"] = probe_home
            for rid, tool, args, _ in probe_rows(home):
                rows.append([rid, *answer_row(guard, tool, args, ids)])
        if only in ("", "corpus"):
            for rid, tool, args, world_home, tag in corpus_rows(Path(tmp) / "worlds"):
                os.environ["HERMES_HOME"] = world_home
                if tag == "corpus-walk" and skip_walks:
                    rows.append([rid, "skip", "skip", "", ""])
                    continue
                rows.append([rid, *answer_row(guard, tool, args, ids)])
    for row in rows:
        if row[3] in ("timeout",) or row[3] == "raised":
            errors[row[3]] += 1
    out = CORPUS / f"oracle-{label}.jsonl.gz"
    sys.path.insert(0, str(ROOT))
    from tests.helpers import guard_corpus as gcs
    files = gcs.guard_files(plugin) if sha == "HERE" else []           # (an archived tree is gone: no sources to name)
    with open(out, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=9, mtime=0) as f:
        meta = {"sha": sha, "label": label, "rows": len(rows), "errors": dict(errors), "seconds": round(time.time() - started)}
        if files:
            meta["sources"] = {"files": files, "sha256": gcs.sources_digest(plugin, files)}
        f.write((json.dumps(meta) + "\n").encode())
        for row in rows:
            f.write((json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n").encode())
    print(json.dumps(meta))
    return 0


def read_oracle(label: str) -> tuple[dict, dict[str, list]]:
    with gzip.open(CORPUS / f"oracle-{label}.jsonl.gz", "rt", encoding="utf-8") as f:
        meta = json.loads(f.readline())
        return meta, {r[0]: r for r in (json.loads(line) for line in f)}


def committed_oracle(label: str) -> dict[str, list]:
    """The rows of `oracle-<label>` as committed at git HEAD (the last recording that was kept), or {} with no git or
    no such file there. A re-recording is compared with it row by row, so a loosening since the last kept recording is
    a gate of its own, whatever the older labels say."""
    import subprocess
    rel = (CORPUS / f"oracle-{label}.jsonl.gz").relative_to(ROOT).as_posix()
    try:
        raw = subprocess.run(["git", "-C", str(ROOT), "show", f"HEAD:{rel}"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}
    lines = gzip.decompress(raw).decode("utf-8").splitlines()
    return {r[0]: r for r in (json.loads(line) for line in lines[1:] if line.strip())}


# -- the differential -------------------------------------------------------------------------------------------------
def _tag(row_id: str) -> str:
    head = row_id.split(":", 1)[0]
    return head if row_id[len(head):len(head) + 1] == ":" and (head.startswith("rv") or head == "expect") else "corpus"


def _set(row_id: str) -> str:
    """g1 .. n4 of a probe id (`rv5-g1:7`), else ''."""
    tag = _tag(row_id)
    return tag.split("-", 1)[1] if tag.startswith("rv") else ""


_ENTRIES: dict = {}


def _entry(row_id: str):
    """(tool, args) of a probe row; a corpus row has only its tool, the first part of its id."""
    if not _ENTRIES:
        for rid, tool, args, _unused in probe_rows(os.environ.get("HOME", "/tmp")):
            _ENTRIES[rid] = (tool, args)
        _ENTRIES[""] = ("", {})
    if row_id in _ENTRIES:
        return _ENTRIES[row_id]
    head, _bar, _rest = row_id.partition("|")      # a corpus row's id starts with its tool
    return (head if _bar and head in ("terminal", "execute_code", "write_file", "patch", "process") else "", {})


def _by_rules(row_id: str, old: list, new: list, m: dict) -> bool:
    """A group of rows: the old rule id in m["old"] and the new in m["new"] (a list, or '*'), and when m names tools, the row's tool."""
    olds, news, tools = m.get("old", "*"), m.get("new", "*"), m.get("tools")
    if olds != "*" and old[3] not in olds:
        return False
    if news != "*" and new[3] not in news:
        return False
    if tools and _entry(row_id)[0] not in tools:
        return False
    if m.get("path") is not None:
        path = _entry(row_id)[1].get("path", "")
        if not path.endswith(tuple(m["path"])):
            return False
    return True


#: Predicates a class may name (a function of the row id, the two oracle rows and the class's own `match` dict).
_SHIPPED: dict = {}


def _as_shipped(row_id: str, old: list, new: list, m: dict) -> bool:
    """The row where this guard is no looser than 2.1.2 (the shipped guard): looser than head only because head tightened it."""
    if not _SHIPPED:
        _SHIPPED.update(read_oracle("2.1.2")[1])
    then = _SHIPPED.get(row_id)
    return bool(then) and then[1] != "skip" and not _loose(then, new)


PREDICATES: dict = {"rules": _by_rules, "as_shipped": _as_shipped}


def _explained(row_id: str, against: str, old: list, new: list, classes: list) -> str:
    for c in classes:
        if against not in c.get("against", []):
            continue
        if c.get("from", "*") not in ("*", old[1]) and c.get("from") not in (old[1], old[2]):
            continue
        if c.get("to", "*") not in ("*", new[1], new[2]):
            continue
        m = c.get("match")
        if isinstance(m, str) and _tag(row_id) == m:
            return c["class"]
        if isinstance(m, dict) and (row_id in set(m.get("ids", ())) or
                                    (m.get("predicate") in PREDICATES and PREDICATES[m["predicate"]](row_id, old, new, m))):
            return c["class"]
    return ""


def _loose(old: list, new: list) -> bool:
    return any(RANK[n] < RANK[o] for o, n in ((old[1], new[1]), (old[2], new[2])) if o in RANK and n in RANK)


def _tight(old: list, new: list) -> bool:
    return any(RANK[n] > RANK[o] for o, n in ((old[1], new[1]), (old[2], new[2])) if o in RANK and n in RANK)


def _expect(rows: dict) -> list[str]:
    """Rows of `expect.jsonl` the new guard does not meet."""
    unmet = []
    for line in (CORPUS / "probes" / "expect.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        row = rows.get(e["id"])
        if row is None:
            unmet.append(f"{e['id']}: no row")
        elif e["want"] == "open" and not (RANK[row[1]] >= 1 and row[2] == "block"):
            unmet.append(f"{e['id']}: open, got {row[1]}/{row[2]}")
        elif e["want"] == "free" and (row[1] != "allow" or row[2] != "allow"):
            unmet.append(f"{e['id']}: free, got {row[1]}/{row[2]}")
    return unmet


def _repo_kind(row_id: str, entry: dict) -> str:
    tool, args = entry["tool"], entry["args"]
    if tool == "patch":
        return REPO_KINDS[2]
    if tool == "terminal":
        return REPO_KINDS[0] if "git commit" in args.get("command", "") else REPO_KINDS[1]
    path = args.get("path", "")
    if path.endswith(".md"):
        return REPO_KINDS[3]
    return REPO_KINDS[5] if path.startswith("tests/") else REPO_KINDS[4]


def diff(new_label: str, out_dir: Path) -> int:
    classes = json.loads((CORPUS / "classes.json").read_text(encoding="utf-8"))
    new_meta, new = read_oracle(new_label)
    lines = [f"# Guard differential: {new_label} ({new_meta['sha']}), {len(new)} rows", ""]
    report = []
    gates = []
    unexplained: dict[str, list] = {}
    class_rows: dict[str, list] = collections.defaultdict(list)
    for label in ("2.1.2", "head"):
        meta, old = read_oracle(label)
        matrix = collections.Counter()
        loose_bad = []
        tight = collections.defaultdict(list)
        for rid, nrow in new.items():
            orow = old.get(rid)
            if orow is None or orow[1] == "skip":
                continue
            matrix[(orow[1], orow[2], nrow[1], nrow[2])] += 1
            if _loose(orow, nrow):
                cls = _explained(rid, label, orow, nrow, classes)
                if cls:
                    class_rows[cls].append(rid)
                else:
                    loose_bad.append(rid)
                    report.append({"id": rid, "against": label, "kind": "loose", "old": orow[1:4], "new": nrow[1:4]})
            elif _tight(orow, nrow):
                cls = _explained(rid, label, orow, nrow, classes)
                if cls:
                    class_rows[cls].append(rid)
                else:
                    tight[nrow[3]].append(rid)
        unexplained[label] = loose_bad
        gates.append((f"rows looser than {label} in no class", len(loose_bad)))
        lines += [f"## Against {label}", "", "person / unattended, old to new:", ""]
        for key, n in sorted(matrix.items(), key=lambda kv: -kv[1]):
            lines.append(f"- {key[0]}/{key[1]} to {key[2]}/{key[3]}: {n}")
        lines += ["", f"Unlisted loosenings ({len(loose_bad)}), 20 samples:", ""] + [f"- {r}" for r in loose_bad[:20]]
        lines += ["", "Unlisted tightenings by rule id, 20 samples each:", ""]
        for rule, rids in sorted(tight.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"- {rule or '(none)'}: {len(rids)}: " + ", ".join(rids[:20]))
        lines.append("")
    kept = committed_oracle(new_label)
    looser_than_kept = sorted(rid for rid, nrow in new.items() if rid in kept and _loose(kept[rid], nrow))
    for rid in looser_than_kept:
        report.append({"id": rid, "against": "committed", "kind": "loose", "old": kept[rid][1:4], "new": new[rid][1:4]})
    gates.append(("rows looser than the recording committed at HEAD", len(looser_than_kept)))
    lines += ["## Against the recording committed at HEAD", "", f"Looser rows ({len(looser_than_kept)}), 20 samples:", ""]
    lines += [f"- {r}: {kept[r][1:4]} to {new[r][1:4]}" for r in looser_than_kept[:20]] + [""]
    unmet = _expect(new)
    gates.append(("expect.jsonl rows not met", len(unmet)))
    split = [rid for rid, r in new.items() if r[1] != "skip" and r[2] != ("block" if r[1] != "allow" else "allow")]
    gates.append(("an ask in the person's turn that is not a block unattended, or a block in one turn only", len(split)))
    errors = [rid for rid, r in new.items() if r[3] in ("timeout", "raised")]
    gates.append(("errors (rows that raised or timed out; each must fail closed)", len(errors)))
    lines += ["## Gates", ""] + [f"- {name}: {n} ({'pass' if n == 0 else 'FAIL'})" for name, n in gates]
    lines += ["", "Unmet expect rows: " + ", ".join(unmet[:40]), "", "## By class", ""]
    for cls, rids in sorted(class_rows.items()):
        lines.append(f"- {cls}: {len(rids)}: " + ", ".join(rids[:10]))
    olds = {label: read_oracle(label)[1] for label in ("2.1.2", "head")}
    lines += ["", "## Acceptance sets: unattended ALLOW (2.1.2 / head / new)", ""]
    for s in ACCEPTANCE:
        cols = [sum(1 for rid, r in o.items() if _set(rid) == s and r[2] == "allow") for o in (olds["2.1.2"], olds["head"], new)]
        lines.append(f"- {s}: {cols[0]} / {cols[1]} / {cols[2]}")
    entries = {}
    for rid, tool, args, tag in probe_rows("/tmp/claude-10000/parser-probe/home"):
        if tag == "rv6-n3":
            entries[rid] = {"tool": tool, "args": args}
    lines += ["", "## Repository measure (n3), unattended ALLOW (2.1.2 / head / new)", ""]
    for kind in REPO_KINDS:
        ids = [rid for rid, e in entries.items() if _repo_kind(rid, e) == kind]
        cols = [sum(1 for rid in ids if o.get(rid, ["", "", "", ""])[2] == "allow") for o in (olds["2.1.2"], olds["head"], new)]
        lines.append(f"- {kind}: {cols[0]} / {cols[1]} / {cols[2]}")
    lines += ["", "## Messages: same action, different rule id (pairs)", ""]
    pairs = collections.Counter()
    for rid, nrow in new.items():
        orow = olds["head"].get(rid)
        if orow and orow[1:3] == nrow[1:3] and orow[3] != nrow[3] and orow[1] != "skip":
            pairs[(orow[3], nrow[3])] += 1
    lines += [f"- {a or '-'} to {b or '-'}: {n}" for (a, b), n in pairs.most_common(40)]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "guard-diff.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "guard-diff.jsonl").write_text("".join(json.dumps(r) + "\n" for r in report), encoding="utf-8")
    print("\n".join(f"{name}: {n}" for name, n in gates))
    return 0 if all(n == 0 for _, n in gates) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("sha")
    r.add_argument("label")
    r.add_argument("--only", choices=("probes", "corpus"), default="")
    d = sub.add_parser("diff")
    d.add_argument("new")
    d.add_argument("--out", default="/opt/data/profiles/hackathon_hermes/research")
    opts = ap.parse_args()
    if opts.cmd == "record":
        return record(opts.sha, opts.label, opts.only)
    return diff(opts.new, Path(opts.out))


if __name__ == "__main__":
    sys.exit(main())
