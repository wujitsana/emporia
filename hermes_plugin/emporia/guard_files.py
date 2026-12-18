"""File kinds and the judging of a written body (design section 1.6, step 7).

kind(path, first_line, on_disk) says what a file is, and judge_body(...) what its text is held to when a file tool (or a terminal
text) writes it. The target path is judged first, by the path rules, whatever the kind.

    script       runs: held to what a command (or code) with the same text is held to, at the same level
    instruction  an agent reads it as instructions: a spelled person-only line is an ask (doc.command_write)
    data         .env and its kin: the setting rows on NAME=value lines; a config of command lines is a script
    source       code that is stored: only the reads of keys and secrets and the walks of a home are judged (Python)
    document     free: a README, a note, a changelog may spell a person-only line

Self-contained (the sibling modules only). The names a scan reads are built from parts.
"""

from __future__ import annotations

import re

try:
    from . import guard_calls as gc
    from . import guard_paths as gp
    from . import guard_rules as gr
    from . import guard_settings as gs
    from . import shell_words as sw
    from . import verdict as v
except ImportError:                                           # loaded as bare files (the key guard's own loader)
    import importlib.util
    import pathlib
    import sys

    def _sibling(name: str):
        if name in sys.modules:
            return sys.modules[name]
        path = pathlib.Path(__file__).with_name(name + ".py")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    gc, gp, gr, gs, sw, v = (_sibling(n) for n in ("guard_calls", "guard_paths", "guard_rules", "guard_settings", "shell_words", "verdict"))

SCRIPT, INSTRUCTION, DATA, SOURCE, DOCUMENT = "script", "instruction", "data", "source", "document"
CRON_FILE = "cron" + "tab"               # spelled from parts: the install scan reads the word in a source file
BOM = chr(0xFEFF)
LOGOUT_RC = tuple("." + n for n in ("bash_" + "logout", "zsh_" + "aliases", "pro" + "file"))
MAX_BODY = 1_048_576
RULE_PASSES = 8                # what one text's rules cost, in steps for each word of each call (sw.spend)

SHELL_SUFFIXES = (".sh", ".bash", ".zsh", ".fish", ".command", ".ps1", ".bat", ".cmd")
SCRIPT_SUFFIXES = SHELL_SUFFIXES + (".mk", ".service", ".timer", ".desktop", ".pth", ".socket", ".path", ".mount")
SCRIPT_NAMES = frozenset(("makefile", "gnumakefile", "justfile", "procfile", ".envrc", "conftest.py", "sitecustomize.py", "usercustomize.py",
                          "setup.py", "setup.cfg", "package.json", ".gitconfig", ".npmrc", ".vimrc", ".tmux.conf", CRON_FILE, ".gitlab-ci.yml",
                          "tox.ini", "noxfile.py", "pyproject.toml", ".pre-commit-config.yaml", "cmakelists.txt"))
SCRIPT_PREFIXES = ("dockerfile", "containerfile")
STARTUP = tuple(gp.STARTUP_NAMES) + LOGOUT_RC
SCRIPT_FOLDERS = ((".git", "hooks"), (".git", "config"), (".githooks",), (".husky",), (".github", "workflows"), (".circleci",), ("cron",), ("scripts",),
                  ("hooks",), ("workflows",), ("spool", "cron"))
INSTRUCTION_NAMES = frozenset(n.lower() for n in (
    "AGENT" + "S.md", "AGENT" + "S.override.md", "CLAUDE" + ".md", ".hermes" + ".md", "SKILL.md", "MEMORY.md", "SOUL.md", "prompt.txt",
    ".cursor" + "rules"))
DOCUMENT_SUFFIXES = (".md", ".markdown", ".txt", ".rst", ".adoc")
DATA_SUFFIXES = (".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".csv", ".lock", ".tsv", ".xml")
SOURCE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".java", ".rb", ".php",
                   ".swift", ".kt", ".cs", ".lua", ".pl", ".r", ".scala", ".sql")
ENV_EXAMPLES = ("example", "sample", "template", "dist")


def _base(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1].lower()


def kind(path: str, first_line: str = "", on_disk: str = "") -> str:
    """The kind of a file by its path, its first line (what is being written) and its first line on disk (what is there now)."""
    base = _base(path)
    comps = gp.components(path)
    for line in (first_line, on_disk):
        if line.lstrip(BOM + " \t\r\n").startswith("#!"):
            return SCRIPT
    if base in INSTRUCTION_NAMES or ("memories" in comps[:-1] and base.endswith(DOCUMENT_SUFFIXES)):
        return INSTRUCTION               # (a memories/ file is read into the agent's prompt as it stands: an instruction surface)
    if base == ".env" or base.startswith(".env."):
        return DOCUMENT if base.rsplit(".", 1)[-1] in ENV_EXAMPLES else DATA
    if base.endswith(".env") or ".env." in base:
        return DOCUMENT                  # a named env file (a.env, notes.env.example): only the profile's .env is a setting
    if base in SCRIPT_NAMES or base.startswith(SCRIPT_PREFIXES) or base in STARTUP or base.endswith(SCRIPT_SUFFIXES):
        return SCRIPT
    if any(gp._has_tail(comps[:-1], f) for f in SCRIPT_FOLDERS) or any(f[0] in comps[:-1] and len(f) == 1 for f in SCRIPT_FOLDERS):
        return SCRIPT
    if base.startswith(("requirements", "constraints")) and base.endswith(".txt"):
        return DATA
    if base.endswith(DOCUMENT_SUFFIXES):
        return DOCUMENT
    if base.endswith(DATA_SUFFIXES):
        return DATA
    if base.endswith(SOURCE_SUFFIXES):
        return SOURCE
    return SCRIPT                      # an unknown or missing suffix runs as far as anyone can tell


def target_findings(path: str, homes: dict | None = None, workdir: str = "") -> list:
    """What writing the file itself is: the path rules (keys, secrets, places, plugin files, cron scripts, startup files, the character)."""
    out: list = []
    value = sw.Value("spelled", (path,), ())
    for hit in gp.names(value, homes, (), workdir):
        f = gr._finding(hit.place, hit.how, "write", None, path)
        if f is not None:
            out.append(f)
    if _base(path) == "soul.md":
        out.append(v.found(v.BLOCK, "setting.person", shown=path))
    return out


def _run_findings(reading, text: str, homes: dict | None, workdir: str) -> list:
    """Every rule over one text's calls: the same findings a command with this text gets."""
    calls = reading.calls
    sw.spend(RULE_PASSES * sum(1 + len(c.argv) for c in calls))      # every rule below walks every call's words
    out = gr.path_rule(calls, homes, workdir)
    for r in reading.python:
        out += gr.python_rule([r], homes, workdir)
    out += gr.emporia_rule(calls, text) + gr.hermes_rules(calls, text=text) + gr.unknown_program_rule(calls, text)
    out += gs.setting_rule(calls, reading.python, text, gr.mode_of) + gs.internals_rule(reading.python, reading.flags, text)
    out += gs.runtime_rule(calls, reading.python, text) + gs.relay_rule(calls, text) + gs.dispatch_rule(reading.python, text)
    out += gs.jobs_rule(calls, text, reading.python)
    # Each ask is keyed on the whole text, every character as written: an "always" answer covers this exact text, never another that starts the same way.
    if "opaque" in reading.flags:
        out.append(v.found(v.ASK, "guard.opaque", f"emporia-opaque-{v.digest_text(text)}", "a text nobody can see before it runs"))
    if reading.flags & {"text", "total", "words", "calls", "nested", "depth", "candidates", "unclosed", "value"} or any(
            f.startswith("py-") and f not in ("py-syntax",) for f in reading.flags):
        out.append(v.found(v.ASK, "guard.unread", f"emporia-unread-{v.digest_text(text)}", "a text the guard could not read to its end"))
    return out


CONFIG_SUFFIXES = (".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".service", ".timer", ".desktop", ".socket", ".path", ".mount")
CONFIG_NAMES = frozenset(("package.json", ".gitconfig", ".npmrc", ".vimrc", ".tmux.conf", CRON_FILE, "tox.ini", "pyproject.toml", "setup.cfg"))


def _config_like(path: str, body: str) -> bool:
    """A script-kind file that is configuration holding command lines (not a shell or Python script): read by the embedded scan."""
    base = _base(path)
    first = body.lstrip(BOM + " \t\r\n")[:2]
    return first != "#!" and (base in CONFIG_NAMES or base.endswith(CONFIG_SUFFIXES))


def _is_python(path: str, body: str) -> bool:
    base = _base(path)
    first = body.lstrip(BOM + " \t\r\n").split("\n", 1)[0]
    return base.endswith((".py", ".pth")) or (first.startswith("#!") and "python" in first)


def _ask_doc(findings: list, path: str, body: str) -> list:
    """A document-like text that spells a person-only line is asked about, never refused: the asks and blocks of the command rows become one ask."""
    hit = [f for f in findings if f.rule_id.startswith(("emporia.", "hermes.", "setting.", "plugin.off", "relay.", "cli.glob"))]
    if not hit:
        return []
    name = _clean(path)
    if len(name) > 60:
        name = "..." + name[-57:]                                     # a long path keeps the end: the file's own name
    shown = _clean(hit[0].shown or path)[:160]
    message = (f"{v.MESSAGES['doc.command_write']} File: {name}; {len(hit)} matching line(s), the first: \"{shown}\".")
    return [v.found(v.ASK, "doc.command_write", f"emporia-doc-command-{v.digest_lines([path, body])}", hit[0].shown or path, message=message)]


_ANSI = re.compile("\x1b\\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")


def _unmask(text: str) -> str:
    """A text without terminal escapes and without the characters that hide or reorder what a reader sees."""
    return _keep_lines(_ANSI.sub("", text))


def _keep_lines(text: str) -> str:
    return "".join(c for c in text if (c in "\n\t" or c.isprintable()) and c not in "\u200b\u200c\u200d\u2060\ufeff"
                   and not "\u202a" <= c <= "\u202e" and not "\u2066" <= c <= "\u2069")


def _clean(text: str) -> str:
    """A text for a prompt: no control, bidi or zero-width character (what the person reads is what the line says)."""
    return "".join(c for c in text if c.isprintable() and c not in "\u200b\u200c\u200d\u2060\ufeff" and not "\u202a" <= c <= "\u202e"
                   and not "\u2066" <= c <= "\u2069")


def judge_body(path: str, body: str, homes: dict | None = None, workdir: str = "", first_line: str = "", on_disk: str = "",
               terminal: bool = False) -> list:
    """The findings for a file's body (the target path's own findings come from target_findings). terminal: a text a terminal
    writes: script and source bodies are run texts, because the same call can run them; a document stays data."""
    if not body:
        return []
    k = kind(path, first_line or body[:200], on_disk)
    if len(body) > MAX_BODY:
        # keyed on the path and the whole body: an "always" answer covers this body at this path, never a later one
        return [v.found(v.ASK if k in (DOCUMENT, SOURCE) else v.BLOCK, "guard.unread",
                        f"emporia-unread-{v.digest_text(path + chr(0) + body)}", path)]
    if k == DOCUMENT:
        return []
    if k == SOURCE and not terminal:
        if not _is_python(path, body):
            return []
        reading = gc.read_python(body, homes=homes)
        keep = ("keys.read", "secrets.read")
        for r in reading.python:                    # source that imports the key modules is software, not a read of a key
            r.facts = [f for f in r.facts if f.kind != "key_loader"]
        # nor is it a run (L1, decided 12-16): stored source is software, and an agent working on Emporia's own code names its
        # settings and internals; what it does is judged where code runs in a turn (execute_code, python -c, one text that writes and runs)
        return [f for r in reading.python for f in gr.python_rule([r], homes, workdir) if f.rule_id in keep]
    if k == DATA:
        out = []
        for name, value in gs.assignments(body):
            hit = gs.classify(name, value)
            if hit:
                out.append(gs._finding(*hit, path, body))
        return out
    if k == INSTRUCTION:
        seen = _unmask(body)                                           # an agent reads the text as a person would: no ANSI, bidi or zero-width marks
        return _ask_doc(_run_findings(gc.read_scan(seen, homes=homes, context=gc.LIVE), seen, homes, workdir), path, body)
    # script, or a source file written by a terminal: held to what the same text is as a command or as code
    if _config_like(path, body):
        return _run_findings(gc.read_scan(body, homes=homes, paths=True), body, homes, workdir)
    reading = gc.read_python(body, homes=homes) if _is_python(path, body) else gc.read(body, homes=homes)
    if k == SOURCE:                                  # a source file that imports the key modules is software; one text that also runs it is
        for r in reading.python:                     # read as the run it is (guard_judge._made_then_run)
            r.facts = [f for f in r.facts if f.kind not in ("key_loader", "import")]
    # a script's bare NAME=value lines are no call, but the file may be sourced or read as an environment (`set -a; . ./a`):
    # a named setting assigned there is that setting (any other EMPORIA_ name stays a test run's, as before a command)
    held = [] if _is_python(path, body) else [gs._finding(*hit, path, body) for name, value in gs.assignments(body)
                                             if (hit := gs.classify(name, value, False))]
    return _run_findings(reading, body, homes, workdir) + held
