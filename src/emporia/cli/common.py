"""What every command shares: the repo and profile paths, the wizard (Esc goes back a question), the questions, the report and the relay health probe."""

from __future__ import annotations

import importlib.util
import io
import os
import sys
from pathlib import Path
from emporia import hermes_layout, profile_paths
from emporia.cli_hints import localize


REPO = Path(__file__).resolve().parents[3]

#: An installed package: only what the wheel carries is there, so no installer, Dockerfile, `uv.lock` or `.git` beside
#: it. Read once from where this file sits. What needs those says so (`need_checkout`); it never opens a missing file.
PACKAGE_ONLY = not (REPO / "installer" / "install.py").is_file()


def need_checkout(what: str) -> None:
    """Stops with one line, exit code 1, when this install is a package and `what` needs a source checkout."""
    if PACKAGE_ONLY:
        raise SystemExit(f"{what}: this is an installed package, and this needs a source checkout: under Hermes use "
                         "`hermes emporia setup`; otherwise `git clone https://github.com/wujitsana/emporia`, then "
                         "`uv sync --extra x402 --extra relay` there and `.venv/bin/emporia …`.")


_TTY = sys.stdin.isatty() and sys.stdout.isatty()


# ─── shared ──────────────────────────────────────────────────────────────────

_installer_module = None


def installer():
    """installer/install.py, loaded once (it is a script, not a package)."""
    global _installer_module
    if _installer_module is None:
        need_checkout("this command reads or sets up Hermes profiles")
        spec = importlib.util.spec_from_file_location("emporia_installer",
                                                      REPO / "installer" / "install.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["emporia_installer"] = mod
        spec.loader.exec_module(mod)
        _installer_module = mod
    return _installer_module


def this_profile() -> Path | None:
    """The Hermes profile holding this checkout: .../profiles/<name>/emporia, or
    (P295, installed by `hermes emporia setup`) <home>/plugin-data/emporia/runtime."""
    return hermes_layout.containing_profile(REPO)


def hermes_root() -> Path:
    """The Hermes root (the `default` profile's home) this command works in: the root of the agent profile that is
    active (`hermes -p NAME emporia ...`, or HERMES_HOME naming one), else the root of the profile holding this
    checkout, else Hermes's own default."""
    try:
        active = profile_paths.active()
    except profile_paths.WrongProfile:
        active = None
    if active is not None and not active.is_root:
        return active.root
    p = this_profile()
    return hermes_layout.root_of(p) if p else hermes_home()


def command_name(given: str = "") -> str:
    """The name of the profile a command is about: the name given, else the active profile (the one rule; it replaced
    this_profile(), _calling_profile() and _own_profile() as defaults). Stops, saying so, when nothing names an agent
    (a bare `emporia ...` with no agent profile active no longer acts on the profile that holds the code)."""
    try:
        return profile_paths.command_profile(given, root=hermes_root()).name
    except profile_paths.WrongProfile as e:
        raise SystemExit(str(e)) from None


def profiles_root() -> Path:
    """The folder of named profiles (<root>/profiles)."""
    return hermes_root() / "profiles"


def profile_dir(name: str) -> Path:
    """A profile by Hermes's name for it: `default` is the root itself."""
    return hermes_root() if name == hermes_layout.DEFAULT else profiles_root() / name


def relay_url() -> str:
    """The relay this command talks to: EMPORIA_RELAY_URL. No silent localhost fallback: with none set the command
    stops and names the setting (`EMPORIA_DEV_LOCAL_RELAY=1` restores the local default for development)."""
    from emporia import relay_default
    url = relay_default.resolve(os.getenv("EMPORIA_RELAY_URL"))
    if not url:
        raise SystemExit("No relay is set: EMPORIA_RELAY_URL is empty. Set it to your relay's URL "
                         "(`emporia setup relay`, or `emporia relay use URL NAME`), or pass the URL the command "
                         "takes. For a relay under development only: EMPORIA_DEV_LOCAL_RELAY=1.")
    return url.rstrip("/")


def hermes_home() -> Path:
    """Hermes's own default when nothing names a root: HERMES_HOME, else ~/.hermes (what Hermes itself does). Only a
    root to LOOK in for a wizard; a write goes through `profile_paths.writable`."""
    return Path(os.getenv("HERMES_HOME") or Path.home() / ".hermes")


class Cancelled(Exception):
    """Esc (or `b`) where a question has no Back of its own: the command stops,
    as Ctrl-C would, before anything further is changed."""


# P212: the option a menu's Esc means, when it has one.
_BACK_KEYS = ("back", "done", "quit", "cancel")


def heading(title: str, note: str = "") -> None:
    """P220: a section of output — see emporia.menus.heading."""
    from emporia.menus import heading as draw
    draw(title, note)


def _menus():
    from emporia import menus
    return menus if _TTY and menus.available() else None


# ─── wizards: Esc goes back a question (P213) ─────────────────────────────────
# A multi-step command decorated with @wizard records each answer. Esc (with no
# Back option of its own) re-runs it from the top: the earlier answers are
# replayed — printed, no menu opened — and it stops at the previous question,
# with the previous answer preselected. Like Hermes's own setup, made quick:
# what the steps between questions look up (relay health, the signer) is kept
# for the whole wizard, so going back does not wait on the network again.
# Once a wizard starts changing things (wizard_commit), Esc cancels instead —
# replaying past a write would make it twice.

class _Back(Exception):
    pass


_WIZARD: dict | None = None


_NOTHING = object()


def wizard(fn):
    import copy
    import functools

    @functools.wraps(fn)
    def run(args):
        global _WIZARD
        if not _TTY or _WIZARD is not None:      # not interactive, or inside another wizard
            return fn(args)
        replay, prefill, lookups = [], _NOTHING, {}
        try:
            while True:
                _WIZARD = {"answers": [], "replay": list(replay), "prefill": prefill, "open": True,
                           "lookups": lookups, "muted": None}
                if replay or prefill is not _NOTHING:   # P216: going back — its output is on screen already
                    _mute()
                try:
                    return fn(copy.copy(args))
                except _Back:
                    answers = _WIZARD["answers"]
                    if not answers:
                        raise Cancelled() from None
                    replay, prefill = answers[:-1], answers[-1]
                    _unmute()
                    print("  ← back\n")
        finally:
            _unmute()
            _WIZARD = None
    return run


def _mute() -> None:
    """Hide output while earlier answers replay. Anything that asks on its own
    (a hidden secret, a plain input) brings the screen back first."""
    import builtins
    import getpass
    _WIZARD["muted"] = (sys.stdout, builtins.input, getpass.getpass)
    sys.stdout = io.StringIO()

    def speaking(original):
        def ask_anyway(*a, **k):
            _unmute()
            return original(*a, **k)
        return ask_anyway
    builtins.input = speaking(builtins.input)
    getpass.getpass = speaking(getpass.getpass)


def _unmute() -> None:
    import builtins
    import getpass
    if _WIZARD is not None and _WIZARD.get("muted"):
        sys.stdout, builtins.input, getpass.getpass = _WIZARD["muted"]
        _WIZARD["muted"] = None


def wizard_commit() -> None:
    """From here on the wizard changes things: Esc cancels rather than goes back."""
    if _WIZARD is not None:
        _WIZARD["open"] = False


def _wiz_open() -> bool:
    return _WIZARD is not None and _WIZARD["open"]


def _wiz_replay():
    """(True, answer) while replaying earlier answers. After the last one the
    screen speaks again, for the question being asked anew."""
    if _wiz_open() and _WIZARD["replay"]:
        value = _WIZARD["replay"].pop(0)
        if not _WIZARD["replay"]:
            _unmute()
        return True, value
    return False, None


def _wiz_prefill(fallback):
    """The answer last given to the question being asked again, once. Every
    question asked live comes through here: the screen speaks again first."""
    _unmute()
    if _wiz_open() and _WIZARD["prefill"] is not _NOTHING:
        value, _WIZARD["prefill"] = _WIZARD["prefill"], _NOTHING
        return value
    return fallback


def _wiz_record(value):
    if _wiz_open():
        _WIZARD["answers"].append(value)
    return value


def _back() -> None:
    """Esc with no Back option of the question's own."""
    raise _Back() if _wiz_open() else Cancelled()


def _wiz_lookup(key, compute):
    """Within a wizard, look a thing up once — replays reuse it. After its
    first change, look again (a relay it started is now up)."""
    if not _wiz_open():
        return compute()
    cache = _WIZARD["lookups"]
    if key not in cache:
        cache[key] = compute()
    return cache[key]


class QuestionInQuietPhase(RuntimeError):
    """A question was asked while a setup `_phase` holds stdout in its buffer: the person would never see it."""


#: The real stdout while a setup `_phase` has swapped it for a buffer (None outside one); `_phase` sets and clears it.
QUIET_STDOUT: list = [None]


def no_question_in_quiet_phase(question: str) -> None:
    """Called by every function here that reads the person's answer. A question printed into a phase's buffer while
    `input()` waits on the terminal looks like a frozen setup, so it is a programming error, raised at once (a
    visible failure in the first test or run that reaches it) and never answered by quietly restoring stdout: that
    would ship the bug as a flicker. Ask before the phase, work inside it."""
    if QUIET_STDOUT[0] is not None:
        raise QuestionInQuietPhase(f"asked {question!r} inside a quiet setup phase: ask first, then do the work in the phase")


def _said(question: str, answer: str) -> None:
    """P216: an answer, as one short line and a breath: a label's detail
    (after " — ") was for choosing, not for the record."""
    print(f"{question} → {answer.split(' — ')[0]}\n")


def ask(question: str, default: bool) -> bool:
    if not _TTY:
        return default
    no_question_in_quiet_phase(question)
    replayed, value = _wiz_replay()
    if replayed:
        _said(question, "yes" if value else "no")
        return _wiz_record(value)
    default = _wiz_prefill(default)
    if m := _menus():
        answer = m.confirm(question, default)
        if answer is m.BACK:
            _back()
        _said(question, "yes" if answer else "no")
        return _wiz_record(answer)
    hint = "[Y/n]" if default else "[y/N]"
    answer = input(f"{question} {hint}{' (b: back)' if _wiz_open() else ''} ").strip().lower()
    if answer in ("b", "back") and _wiz_open():
        _back()
    return _wiz_record(default if not answer else answer.startswith("y"))


def prompt(question: str, default: str = "") -> str:
    """A typed answer, or `default` on Enter (and always when not interactive).
    In a wizard, Esc then Enter goes back."""
    if not _TTY:
        return default
    no_question_in_quiet_phase(question)
    replayed, value = _wiz_replay()
    if replayed:
        _said(question, value)
        return _wiz_record(value)
    default = _wiz_prefill(default)
    hint = "  (Esc ⏎ back)" if _wiz_open() else ""
    answer = input(f"{question}{f' [{default}]' if default else ''}{hint}: ").strip()
    if "\x1b" in answer:
        _back()
    print()
    return _wiz_record(answer or default)


def choose(question: str, options: list[tuple[str, str]], default: int = 0) -> str:
    """One of `options` ((key, label) pairs), by number."""
    if not _TTY:
        return options[default][0]
    no_question_in_quiet_phase(question)
    keys = [k for k, _ in options]
    replayed, value = _wiz_replay()
    if replayed and value in keys:
        _said(question, options[keys.index(value)][1].split("\n")[0])
        return _wiz_record(value)
    if replayed:            # the options changed since: stop replaying, ask from here, visibly
        _WIZARD["replay"].clear()
        _unmute()
    prior = _wiz_prefill(None)
    default = keys.index(prior) if prior in keys else default
    back = next((k for k in keys if k in _BACK_KEYS), None)
    if m := _menus():
        picked = m.select(question, [text for _, text in options], default)
        if picked is m.BACK:
            if back is None:
                _back()
            picked = keys.index(back)
        _said(question, options[picked][1].split("\n")[0])
        return _wiz_record(options[picked][0])
    from emporia import setup_choices as _sc
    print(_sc.paint(question, "1") if "\n" in "".join(t for _, t in options) else question)
    for i, (_, text) in enumerate(options, 1):
        if "\n" in text:
            print("\n".join(_sc.render_option(i, text)))
        else:
            print(f"  {i}) {text}")
    while True:
        answer = input(f"Choose 1-{len(options)} [{default + 1}]: ").strip()
        if not answer:
            return _wiz_record(options[default][0])
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return _wiz_record(options[int(answer) - 1][0])
        if answer.lower() in ("b", "q"):                          # P212: back, without arrows too
            if back is not None:
                return back
            if _wiz_open():
                _back()
        print("  Type a number from the list." + (" (b: back)" if back or _wiz_open() else ""))


def choose_setting(key: str, options: list[tuple[str, str]] | None = None, default: int | None = None) -> str:
    """A setup question from the registry (emporia.setup_choices): its plain note, then each option with its
    effect indented below and the recommended one marked; Enter takes the recommended one."""
    from emporia import setup_choices as sc
    c = sc.CHOICES[key]
    if _TTY:
        print(sc.dim(f"  {c.matters}"))
    return choose(c.question, options or c.labels(), c.index() if default is None else default)


def ask_setting(key: str, question: str = "") -> bool:
    """A yes/no setup question from the registry: what it does and what each answer means, then the question;
    the default is the recommended answer."""
    from emporia import setup_choices as sc
    c = sc.CHOICES[key]
    if _TTY:
        sc.explain(key)
    return ask(question or c.question, c.default == "yes")


def _short(text: str) -> str:
    """An option as the record says it: its name, not its explanation."""
    return text.split("\n")[0].replace("(recommended)", "").strip().split(" — ")[0].strip()


def choose_many(question: str, options: list[tuple[str, str]], ticked: set[str]) -> list[str]:
    """Any of `options`, by numbers; Enter keeps the ticked ones."""
    if not _TTY:
        return [k for k, _ in options if k in ticked]
    no_question_in_quiet_phase(question)
    replayed, value = _wiz_replay()
    if replayed:
        _said(question, ", ".join(_short(t) for k, t in options if k in value) or "none")
        return _wiz_record(value)
    ticked = set(_wiz_prefill(ticked))
    if m := _menus():
        picked = m.checklist(question, [text for _, text in options],
                             {i for i, (k, _) in enumerate(options) if k in ticked})
        if picked is m.BACK and _wiz_open():
            _back()
        chosen = [k for k, _ in options if k in ticked] if picked is m.BACK else [options[i][0] for i in picked]
        _said(question, ", ".join(_short(t) for k, t in options if k in chosen) or "none")
        return _wiz_record(chosen)
    from emporia import setup_choices as _sc
    print(_sc.paint(question, "1"))
    for i, (key, text) in enumerate(options, 1):
        first, *rest = text.split("\n")
        print(f"  {i}) [{'x' if key in ticked else ' '}] {_sc.mark_recommended(first)}")
        for r in rest:
            print(_sc.dim("         " + r))
    while True:
        answer = input("Numbers separated by commas (Enter keeps the ticked ones): ").strip()
        if not answer:
            return _wiz_record([k for k, _ in options if k in ticked])
        if answer.lower() in ("b", "back") and _wiz_open():
            _back()
        parts = [x for x in answer.replace(" ", "").split(",") if x]
        if all(x.isdigit() and 1 <= int(x) <= len(options) for x in parts):
            return _wiz_record([options[int(x) - 1][0] for x in parts])
        print("  Type numbers from the list, like 1,3.")


def prompt_cents(question: str, default: int) -> int:
    while True:
        raw = prompt(f"{question} in dollars", f"{default / 100:.2f}").lstrip("$")
        try:
            return round(float(raw) * 100)
        except ValueError:
            print("  A dollar amount, like 10 or 2.50.")


class Report:
    """✓ / ! / ✗ lines with a fix under each problem; exit status 1 on any ✗.

    P219: `compact` (what `emporia doctor` uses, unless --all) keeps a section's
    passing checks to one line — "✓ 8 checks pass" — and spells out only what
    needs a look; lines wrap to the terminal, a fix sits under its line as
    "→ …", and in a terminal ✓ ! ✗ take the theme's green, yellow and red
    (NO_COLOR: none). Without `compact`, every line prints as it comes."""

    def __init__(self, compact: bool = False) -> None:
        self.failed = False
        self.compact = compact
        self._title: str | None = None
        self._items: list[tuple[str, str, str]] = []
        tty = sys.stdout.isatty() and not os.getenv("NO_COLOR")
        self._paint = (lambda text, code: f"\x1b[{code}m{text}\x1b[0m") if tty else (lambda text, code: text)

    def section(self, title: str) -> None:
        if not self.compact:
            print(f"\n{title}")
            return
        self.flush()
        self._title = title

    def ok(self, msg: str) -> None:
        self._add("✓", msg, "")

    def note(self, msg: str, fix: str = "") -> None:
        """Information only: never a warning, never a failure, and it stays visible in the compact view."""
        self._add("i", msg, fix)

    def warn(self, msg: str, fix: str = "") -> None:
        self._add("!", msg, fix)

    def fail(self, msg: str, fix: str = "") -> None:
        self.failed = True
        self._add("✗", msg, fix)

    def _add(self, mark: str, msg: str, fix: str) -> None:
        fix = localize(fix)        # `hermes emporia …` where the plugin installed this runtime
        if not self.compact:
            print(f"  {mark} {msg}" + (f"\n      fix: {fix}" if fix else ""))
            return
        self._items.append((mark, msg, fix))

    def flush(self) -> None:
        """Print the section gathered so far (compact only)."""
        import shutil
        import textwrap
        if not self.compact or (self._title is None and not self._items):
            return
        width = max(40, shutil.get_terminal_size((100, 24)).columns - 1)
        color = {"✓": "32", "!": "33", "✗": "31", "i": "36"}
        if self._title is not None:      # the title, then a quiet rule to the edge
            heading(self._title)
        passed = [i for i in self._items if i[0] == "✓"]
        shown = [i for i in self._items if i[0] != "✓"]
        if passed:
            print("  " + self._paint("✓", color["✓"]) + (
                f" {passed[0][1]}" if len(passed) == 1 else f" {len(passed)} checks pass"))
        for mark, msg, fix in sorted(shown, key=lambda i: i[0] != "✗"):
            # "  ! " is four columns: wrapped lines start under the text, not the mark
            lines = textwrap.wrap(msg, width - 4) or [""]
            print("  " + self._paint(mark, color[mark]) + " " + lines[0])
            for more in lines[1:]:
                print("    " + more)
            if fix:      # "    → " is six columns: its wrapped lines line up under the fix
                for i, line in enumerate(textwrap.wrap(fix, width - 6)):
                    print(("    → " if i == 0 else "      ") + self._paint(line, "2"))
        self._title, self._items = None, []


def previous_release_line(timeout: float = 3.0) -> str:
    """One line for the relay's operator when agents declare the previous release ("" for none, or when the relay
    does not say): from `/relay/summary.agents_on_previous_release`."""
    import httpx
    try:
        r = httpx.get(f"{relay_url().rstrip('/')}/relay/summary", timeout=timeout)
        n = int(r.json().get("agents_on_previous_release") or 0) if r.status_code == 200 else 0
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return ""
    return f"{n} agent{'s' if n != 1 else ''} on the previous release" if n > 0 else ""


def health(timeout: float = 3.0, url: str = "") -> dict | None:
    import httpx

    def look() -> dict | None:
        try:
            r = httpx.get(f"{(url or relay_url()).rstrip('/')}/health", timeout=timeout)
            return r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None
    return _wiz_lookup(("health", url or relay_url()), look)


def _persons_terminal() -> bool:
    """A person's own terminal: interactive, and not a command an agent's terminal tool started (`emporia.person`)."""
    from emporia import person
    return person.at_a_terminal(_TTY)


#: What the person types for each of their settings, in chat (`/emporia …`) or in a terminal (`emporia …`).
_PERSON_SETS = {"wake": "wake closed|direct|open", "rounds": "rounds on|off", "features": "features on|off NAME"}


def _person_sets(command: str, home: Path | None = None, typed: str = "") -> bool:
    """The one check for a change that is a person's: allowed in a person's own terminal, or (for wake, rounds and
    features, whose `command` a `/emporia` chat command hands a one-use ticket, `emporia.person.take_ticket`, for the
    profile at `home`) when the person's chat started this run. Any other run, an agent's included and a key-guard
    yes with it, is refused with what does work, and changes nothing. `command` names the setting (`wake`, `rounds`,
    `features`, or the verb being refused: `template`, `home`, `agent settings`, ...); `typed` is what the person
    types when it is not the verb itself."""
    from emporia import person
    if _persons_terminal() or (home is not None and person.take_ticket(home, command)):
        return True
    if command in _PERSON_SETS:
        print(f"{command}: a person sets this: type /emporia {_PERSON_SETS[command]} in your chat, or run "
              f"`emporia {_PERSON_SETS[command]}` at your own terminal.")
    else:
        print(f"{command}: a person sets this: run `emporia {typed or command}` at your own terminal.")
    return False


def _set_tty(value: bool) -> None:
    """Turn questions on or off for every module of the package: _TTY is read in all of them, so it is set on the package."""
    sys.modules["emporia.cli"]._TTY = value
