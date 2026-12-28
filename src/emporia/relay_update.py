"""`emporia relay update [--to <full commit sha>]`: move a relay to a newer release commit, in the right order, and go
back by itself when the new code does not pass. One implementation of the steps for both ways a relay runs:

- a system service (`emporia relay host --run service`): the code is a git checkout, moved with git and uv;
- Docker (`emporia relay host --into-compose`, a compose snippet pinned to a commit): the code is an image tagged
  `emporia-relay:<12 characters of the commit>`; the previous tag stays, so going back is a tag change, no rebuild.

Steps (a problem before the stop changes nothing; after it the relay is put back by itself):

    1 the commit is checked (full sha, on GitHub, on the main branch)      5 stop, full backup
    2 this install, the relay as it is (identity, build, schema, log)      6 upgrade the database (when the schema changes)
    3 fetch / build the new code while the old relay keeps serving         7 the new code goes in place
    4 dry runs with the new code: the schema plan, and who is connected    8 the new code starts on a SIDE port and is
      against what the target supports (stops when an agent is older          checked; no agent can reach it
      than that; --allow-older goes on); then the one question (y/N),      9 start for real; same relay, new build
      while the old relay still serves

Ctrl-C, a closed terminal and a `kill` are a stop like any other: before step 5 nothing has changed, after it the old
relay is put back. A command that is running is let finish first, and nothing interrupts the way back.

Step 8 or 9 failing (and a failed upgrade or a failed swap) rolls back by itself: old code or image tag, the data
restored from this run's backup when the schema upgrade ran (the failed folder is moved aside, never deleted), the old
relay started and checked. No agent write reaches the new code before step 8 passed, so a rollback from there loses
none. Nothing here runs unattended: a person starts it, and nothing schedules it.

Stdlib only: `installer/relay-update.sh` fetches this one file at the target commit and runs it with python3, so a
Docker host needs no Emporia install. Every outside effect goes through `IO`, so the tests drive it with a fake.
"""
# ruff: noqa: UP017 - this file runs on the host's own python3 (3.9 and newer): `datetime.UTC` is not there
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import sys
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

SHA_RE = re.compile(r"[0-9a-f]{40}")
REPO_SLUG = "wujitsana/emporia"
SERVICE = "emporia-relay"
UNIT = "emporia-relay.service"
NOTHING_TO_DO = "nothing to do: the database is already at this schema"
COMPAT_MARK = "COMPAT-JSON "          # relay_compat.MARK, repeated: this file imports nothing of Emporia
PREFLIGHT_MARK = "PREFLIGHT-JSON "    # relay_preflight.MARK
DISK_MARK = "DISK-JSON "
HOST_MARK = "# Made by `emporia relay host`"   # relay_compose.MARK, repeated: this file imports nothing of Emporia
#: Appended to `disk_floor`'s own source (or run after importing it): the floor's verdict and words as one machine line.
DISK_PROBE = ("import json, sys\n"
              "st = state(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)\n"
              f"print({DISK_MARK!r} + json.dumps({{'below': st['below'], 'line': line(st, sys.argv[1])}}))\n")
BACKUP_IMAGE = "alpine:3.20"
DOCKER_PORT = 8088
#: A shell's "found but not executable" and "not found": the command did not run, which is not a refusal.
NOT_RUN_RC = (126, 127)
EXIT_STOP, EXIT_ODD, EXIT_ROLLED_BACK, EXIT_ROLLBACK_FAILED = 1, 2, 3, 4


@dataclass
class Options:
    to: str
    folder: Path
    layout: str = "service"             # "service" or "docker"
    repo: Path | None = None            # service: the code checkout (default: the unit's WorkingDirectory)
    service: str = SERVICE              # the systemd unit (service) or the compose service (Docker)
    container: str = "emporia-relay"    # Docker: the running container
    backup_dir: Path | None = None
    url: str = "http://127.0.0.1:8089"  # service: where /health answers
    check: bool = False
    yes: bool = False
    slug: str = REPO_SLUG
    allow_older: bool = False
    any_branch: bool = False
    sudo: bool = False                  # Docker: docker and file changes with sudo
    files: list[str] = field(default_factory=list)   # Docker: compose files (-f)
    keep_backups: int = 5               # Docker: newest data backups kept after an update that ended well (0: all)
    home: str = ""                      # Docker: HOME for compose (default: the caller's)
    command: str = "emporia relay update"   # how the person started it: the next command is named with it


@dataclass
class IO:
    """Everything outside this module's logic. The CLI passes real ones; tests pass fakes."""
    run: object                          # run(argv, cwd=None) -> (returncode, output)
    health: object                       # health(url) -> dict | None   (service layout)
    ask: object                          # ask(question) -> bool
    on_github: object                    # on_github(slug, sha) -> bool
    on_main: object = lambda _slug, _sha: True      # on_main(slug, sha) -> bool: the main branch holds the commit
    latest: object = lambda _slug: ""               # latest(slug) -> full sha of the newest release, or ""
    own_commit: object = lambda: ""                 # the commit of the code that is running this update
    say: object = print
    sleep: object = lambda _s: None
    stamp: object = lambda: "00000000T000000Z"
    exists: object = lambda p: Path(p).exists()
    read_text: object = lambda p: Path(p).read_text()
    listdir: object = lambda p: sorted(x.name for x in Path(p).iterdir()) if Path(p).is_dir() else []
    writable: object = lambda p: False
    schema_cmd: list[str] = field(default_factory=lambda: [
        sys.executable, "-c", "import sys; from emporia.cli import main; sys.exit(main())"])


class Stop(Exception):
    """A problem: the message says what, and that nothing was changed or what state the relay is in."""


def is_plugin_runtime(folder: Path | str | None) -> bool:
    """`folder` is the Hermes plugin's runtime (`<profile>/plugin-data/emporia/runtime`, or the `runtime-<sha12>` folder
    its link names), with the link followed too. The same rule as `cli_hints.via_plugin`, written here because this
    file runs standalone with the standard library alone. The plugin's runtime moves only with a plugin update."""
    if not folder:
        return False
    p = Path(folder).expanduser()
    for q in (p, p.resolve()):
        if (q.name == "runtime" or q.name.startswith("runtime-")) and q.parent.name == "emporia" \
                and q.parent.parent.name == "plugin-data":
            return True
    return False


def _unit_fields(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("User", "WorkingDirectory", "EnvironmentFile", "ReadWritePaths"):
            out[key] = value.strip()
    return out


def _sudo(argv: list[str], user: str = "") -> list[str]:
    return ["sudo", *(["-u", user] if user else []), *argv]


def own_files_fix(folder: Path) -> str:
    """The one line for a relay whose settings files an earlier setup left root-owned: the operator takes the
    folder, the `.env` and the snippet, and the `.env` keeps group read for the relay (its group is 10001)."""
    return (f'sudo chown "$USER" {folder} {folder}/.env {folder}/compose.snippet.yaml '
            f'&& sudo chmod 640 {folder}/.env')


def env_rewrite_cmd(path: str, sed_expr: str, sudo: list[str] | None = None) -> list[str]:
    """argv that applies a sed expression to `path` and writes the result back INTO the same file (same inode),
    so its owner, its group (the relay's, 10001) and its mode stay exactly as they were. The new text is made in
    a temp file beside it first (a failed sed never leaves a half-written file) and the temp is always removed.
    A rename would not do: an operator who is not in group 10001 cannot give a new file that group, and the
    relay would stop reading it."""
    script = ('t=$(mktemp "$1.XXXXXX") || exit 1; sed "$2" "$1" > "$t" && cat "$t" > "$1"; rc=$?; '
              'rm -f "$t"; exit $rc')
    return [*(sudo or []), "sh", "-c", script, "sh", path, sed_expr]


def _json_after(output: str, mark: str) -> dict | None:
    for line in output.splitlines():
        if line.startswith(mark):
            try:
                v = json.loads(line[len(mark):])
            except ValueError:
                return None
            return v if isinstance(v, dict) else None
    return None


class Ctx:
    """What the steps share: options, the IO, what was changed so far, and the words."""

    def __init__(self, o: Options, io: IO):
        self.o, self.io = o, io
        self.say = io.say
        self.stamp = io.stamp()
        self.old = ""                 # the commit running now
        self.before = ""              # "relay_id relay_public_key" before
        self.before_build = ""
        self.log_size = 0
        self.backup = ""              # this run's data backup (a path, once taken)
        # Both are set BEFORE the command they are about, so an interrupt or a failure in the middle of it is never read as
        # "nothing happened".
        self.touched = False          # the relay was told to stop: until `done` it may be down, or be the new one
        self.code_changed = False     # the pin / checkout may have moved to the target
        self.going_back = False       # the way back has begun: it is never begun twice
        self.schema_attempted = False  # the database upgrade was begun
        self.need_upgrade = False
        self.done = False             # the new relay runs and was checked: only tidying up is left
        self.problems: list[str] = []  # what `--check` found wrong, or could not read, without stopping

    def change(self, argv: list[str], what: str, *, cwd: Path | None = None) -> tuple[int, str]:
        """A command that changes something: printed, and run unless --check."""
        if self.o.check:
            self.say(f"   would run: {' '.join(argv)}")
            return 0, ""
        rc, out = self.io.run(argv, cwd=cwd)
        if rc != 0:
            self.say(f"   {what} failed (exit {rc}): {out.strip()[:400]}")
        return rc, out


# ─── which way this relay runs ──────────────────────────────────────────────────────────────────────────────

#: Where `emporia relay host` puts a relay: pinned snippet, then service or local checkout.
USUAL_FOLDERS = ("~/.emporia", "~/emporia-relay")


def page(slug: str = REPO_SLUG) -> str:
    return f"https://github.com/{slug}/blob/main/docs/update-your-relay.md"


def layout_of(folder: Path, exists, read_text) -> str:
    """What `folder` holds: "pinned" (a compose snippet), "service" (a systemd unit), "checkout" (a compose.yaml that
    builds from a local folder), or "" for no relay."""
    if exists(folder / "compose.snippet.yaml"):
        return "pinned"
    if exists(folder / UNIT):
        return "service"
    try:
        return "checkout" if exists(folder / "compose.yaml") and HOST_MARK in read_text(folder / "compose.yaml") else ""
    except OSError:
        return ""


def wrong_layout(o: Options, io: IO) -> str:
    """"" when `o.folder` holds the layout this run updates; else which relay was found and its own command."""
    want = "pinned" if o.layout == "docker" else "service"
    found, where = layout_of(o.folder, io.exists, io.read_text), o.folder
    if found == want:
        return ""
    if not found:
        for usual in USUAL_FOLDERS:
            d = Path(usual).expanduser()
            if found := layout_of(d, io.exists, io.read_text):
                where = d
                break
    script = o.command.startswith("sh ")
    here = f" --dir {shlex.quote(str(where))}"
    docs = f"Its steps: {page(o.slug)} (nothing was changed)"
    if found == "pinned":
        run = "sh relay-update.sh --check" if script else "emporia relay update --layout docker --check"
        return f"yours is a Docker relay with a pinned snippet, in {where}. Run: {run}{here}. {docs}"
    if found == "service":
        run = "sh relay-update.sh --layout service --check" if script else "emporia relay update --layout service --check"
        return f"yours is a relay run as a system service, in {where}. Run: {run}{here}. {docs}"
    if found == "checkout":
        return (f"yours is a Docker relay built from a local checkout (`emporia relay host --run docker`), in {where}. It "
                f"has no pinned commit, so this command does not update it. {docs}")
    return (f"no relay found in {o.folder}: no compose.snippet.yaml (Docker), no {UNIT} (system service). Pass its folder "
            f"with --dir. A relay built from a local checkout, or started with `emporia relay start`, is not updated by "
            f"this command. {docs}")


# ─── the two ways a relay runs ───────────────────────────────────────────────────────────────────────────────

class ServiceBackend:
    """A system service: the code is a git checkout, the data a folder, the process a systemd unit."""

    name = "service"

    def __init__(self, c: Ctx):
        self.c = c
        self.o = c.o
        self.repo = c.o.repo
        self.data = c.o.folder / "data"
        self.db = self.data / "emporia.sqlite3"
        self.user = ""
        self.bdir = c.o.backup_dir or c.o.folder.parent / "emporia-backups"

    def inspect(self) -> dict:
        c, o, io = self.c, self.o, self.c.io
        unit_path = o.folder / UNIT
        fields = _unit_fields(io.read_text(unit_path))
        self.user = fields.get("User", "")
        self.env_file = Path(fields["EnvironmentFile"]) if fields.get("EnvironmentFile") else o.folder / ".env"
        if self.repo is None:
            self.repo = Path(fields["WorkingDirectory"]) if fields.get("WorkingDirectory") else None
        if is_plugin_runtime(self.repo):
            raise Stop(f"{self.repo} is the Hermes plugin's runtime: its code moves only with a plugin update "
                       f"(`hermes plugins update emporia`, then `hermes emporia update`), never by `emporia relay "
                       f"update`, so the plugin keeps running the release it was installed with. Nothing was changed")
        if self.repo is None or not io.exists(self.repo / ".git"):
            raise Stop(f"the service's code is not a git checkout ({self.repo}); pass its folder with --repo")
        c.say(f"   folder {o.folder}, code {self.repo}, service user {self.user or '?'}")
        rc, shown = io.run(["systemctl", "show", o.service, "-p", "User", "-p", "WorkingDirectory", "-p", "ReadWritePaths"])
        live = {k: v.strip() for k, _, v in (ln.partition("=") for ln in shown.splitlines())}
        if rc != 0 or str(self.data) not in live.get("ReadWritePaths", "").split() \
                or live.get("WorkingDirectory", "") != str(self.repo):
            raise Stop(f"the installed service {o.service} does not use this folder's data and code "
                       f"(it shows {live or 'nothing'}; this folder is {self.data}, {self.repo}). Nothing was changed")
        c.say("   the installed service uses this folder's data and code: yes")
        h = self.health()
        if not h:
            raise Stop(f"the relay is not answering at {o.url}/health (nothing was changed)")
        if not io.exists(self.db):
            raise Stop(f"no database at {self.db}")
        return h

    def health(self) -> dict | None:
        return self.c.io.health(self.o.url) or None

    def get_json(self, path: str):
        return None if path != "/log/state" else self._log_state()

    def _log_state(self):
        import urllib.request as u
        try:
            with u.urlopen(self.o.url + "/log/state", timeout=5) as r:
                return json.loads(r.read().decode())
        except (OSError, ValueError):
            return None

    def current_commit(self) -> str:
        rc, out = self.c.io.run(["git", "-C", str(self.repo), "status", "--porcelain", "--untracked-files=no"])
        if rc != 0 or out.strip():
            raise Stop(f"{self.repo} has changes of its own ({out.strip()[:300] or 'git failed'}); nothing was changed")
        rc, out = self.c.io.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"])
        if rc != 0 or not SHA_RE.fullmatch(out.strip()):
            raise Stop(f"the commit {self.repo} is at could not be read (nothing was changed)")
        return out.strip()

    def prepare(self) -> None:
        c = self.c
        c.change(["git", "-C", str(self.repo), "fetch", "--quiet", "origin", self.o.to], "the fetch")
        if not self.o.check:
            rc, _ = c.io.run(["git", "-C", str(self.repo), "cat-file", "-e", f"{self.o.to}^{{commit}}"])
            if rc != 0:
                raise Stop(f"the commit {self.o.to} did not arrive in {self.repo} (nothing was changed)")
            c.say("   fetched")
            if not c.io.writable(self.db):
                rc, _ = c.change(["sh", "-c", 'umask 022; rm -rf "$3" && mkdir -p "$3" && git -C "$1" archive "$2" src | '
                                  'tar -x -C "$3"', "sh", str(self.repo), self.o.to, str(self.target)], "unpacking the new code")
                if rc != 0:
                    raise Stop("the new code could not be unpacked beside the old one (nothing was changed)")

    def tool(self, *args: str, swapped: bool = False) -> list[str]:
        """`emporia relay ...` with the target's code, as the person who can write the database. The caller's own code
        is the target (run from it); the service's checkout is the target once step 7 moved it. Before that the service's
        user, who cannot read the caller's code, gets the target's source from `self.target` with the service's own
        interpreter: its checkout alone is the OLD code, which knows no newer schema and would answer "nothing to do".
        Never as root: a unit without `User=` stops the update instead."""
        io = self.c.io
        py = self.repo / ".venv" / "bin" / "python" if self.repo else None
        if io.writable(self.db):
            base = ([str(py), *io.schema_cmd[1:]] if swapped and py and io.exists(py) else list(io.schema_cmd))
            return [*base, "relay", *args]
        if not self.user:
            raise Stop(f"the service unit has no User= line and you cannot write {self.db}; run this as the user that "
                       f"owns the data (nothing was changed)")
        interpreter = [str(py)] if py and io.exists(py) else [io.schema_cmd[0]]
        code = [] if swapped else ["env", f"PYTHONPATH={self.target / 'src'}", "PYTHONDONTWRITEBYTECODE=1"]
        return [*_sudo([], self.user), *code, *interpreter, *io.schema_cmd[1:], "relay", *args]

    @property
    def target(self) -> Path:
        """Where the target's source is unpacked until step 7 (inside `.git`: the service's user reads it, git ignores it)."""
        return self.repo / ".git" / f"emporia-update-{self.o.to[:12]}"

    def tidy(self) -> None:
        if self.repo and not self.o.check and self.c.old and self.c.old != self.o.to and not self.c.io.writable(self.db):
            self.c.io.run(["rm", "-rf", str(self.target)])

    db_arg = property(lambda self: str(self.db))

    def compat_cmd(self) -> list[str]:
        """The compat dry run: relay_compat.py (stdlib only, read-only) as the person who can read the data, with
        python3, from its source text, so it never depends on the service's old code. The floor is the TARGET's
        `OLDEST_SUPPORTED`, read from compat.py beside this file (this code is the target's: see the commit check)."""
        here = Path(__file__).resolve().parent
        try:
            src = (here / "relay_compat.py").read_text()
            m = re.search(r'^OLDEST_SUPPORTED\s*=\s*"([^"]+)"', (here / "compat.py").read_text(), re.M)
        except OSError:
            m, src = None, ""
        if not m or not src:
            raise Stop("relay_compat.py or compat.py is not beside this code, so the connected agents cannot be read "
                       "(nothing was changed). Add --allow-older to go on without the check")
        argv = ["python3", "-c", src, "--db", str(self.db), "--oldest", m.group(1)]
        if self.c.io.writable(self.db) or not self.user:
            return argv
        return [*_sudo([], self.user), *argv]

    def preflight_args(self) -> list[str]:
        return ["--env-file", str(self.env_file)]

    def disk_cmd(self) -> list[str]:
        """The free-disk floor (`disk_floor.py`, stdlib only, beside this file) on the data folder's disk, with the
        relay's own setting from its settings file. Empty when that file cannot be read: the floor is not guessed."""
        try:
            text = self.c.io.read_text(self.env_file)
        except FileNotFoundError:
            text = ""
        except OSError:
            return []
        own = re.findall(r"^\s*(?:export\s+)?EMPORIA_MIN_FREE_DISK_MB\s*=\s*[\"']?(\d*)", text, re.M)
        try:
            src = (Path(__file__).resolve().parent / "disk_floor.py").read_text()
        except OSError:
            return []
        return ["python3", "-c", src + "\n" + DISK_PROBE, str(self.data), own[-1] if own else ""]

    def stop(self) -> tuple[int, str]:
        return self.c.change(_sudo(["systemctl", "stop", self.o.service]), "the stop")

    def start(self) -> tuple[int, str]:
        return self.c.change(_sudo(["systemctl", "start", self.o.service]), "the start")

    def take_backup(self) -> str:
        c = self.c
        path = self.bdir / f"emporia-data-{c.stamp}"
        rc, _ = c.change(["mkdir", "-p", str(self.bdir)], "making the backup folder")
        if rc == 0:
            rc, _ = c.change(_sudo(["cp", "-a", str(self.data), str(path)]), "the backup")
        if rc != 0:
            raise Stop("the backup failed")
        return str(path)

    def activate(self) -> bool:
        c = self.c
        c.code_changed = not self.o.check
        rc, _ = c.change(["git", "-C", str(self.repo), "checkout", "--quiet", "--detach", self.o.to], "the checkout")
        if rc == 0:
            rc, _ = c.change(["uv", "sync", "--frozen", "--no-dev", "--extra", "x402", "--extra", "relay"],
                             "the install of its packages", cwd=self.repo)
        if rc == 0 and not self.o.check:
            c.say(f"   {self.repo} is at {self.o.to[:12]}; the build commit is read from its git data")
        return rc == 0

    def restore_code(self) -> bool:
        c = self.c
        rc, _ = c.io.run(["git", "-C", str(self.repo), "checkout", "--quiet", "--force", "--detach", c.old])      # a checkout cut off half way left files of both
        if rc == 0:
            rc, _ = c.io.run(["uv", "sync", "--frozen", "--no-dev", "--extra", "x402", "--extra", "relay"], cwd=self.repo)
        c.code_changed = rc != 0
        return rc == 0

    def restore_data(self) -> bool:
        c = self.c
        data = str(self.data)
        rc, _ = c.io.run(_sudo(["mv", data, f"{data}.failed-{c.stamp}"]))
        if rc == 0:
            rc, _ = c.io.run(_sudo(["cp", "-a", c.backup, data]))
        return rc == 0

    def prune(self) -> None:
        """Nothing is deleted for a service relay: its backups are folders the operator owns."""

    def manual_rollback(self) -> list[str]:
        c = self.c
        out = ["Rollback, if you need it (nothing was deleted):", f"  1. sudo systemctl stop {self.o.service}"]
        if c.old:
            out.append(f"  2. old code: git -C {self.repo} checkout --detach {c.old} && (cd {self.repo} && "
                       f"uv sync --frozen --no-dev --extra x402 --extra relay)")
        if c.backup or self.o.check:
            where = c.backup or f"{self.bdir}/emporia-data-{c.stamp}"
            out.append(f"  3. only if the database upgrade ran: sudo mv {self.data} {self.data}.failed-{c.stamp} && "
                       f"sudo cp -a {where} {self.data}")
        else:
            out.append("  3. (no data backup was made yet)")
        out.append(f"  4. sudo systemctl start {self.o.service}")
        return out


class DockerBackend:
    """Docker: a compose snippet pinned to a commit, an image tagged by it, data in a volume or folder at /data."""

    name = "docker"

    def __init__(self, c: Ctx):
        self.c = c
        self.o = c.o
        self.snippet = c.o.folder / "compose.snippet.yaml"
        self.envf = c.o.folder / ".env"
        self.bdir = c.o.backup_dir or Path(os.path.expanduser("~")) / "emporia-backups"
        pre = ["sudo"] if c.o.sudo else []
        home = c.o.home or os.path.expanduser("~")
        files: list[str] = []
        for f in c.o.files:
            files += ["-f", f]
        self.sudo = pre
        self.docker_home = [*pre, "env", f"HOME={home}"]
        self.compose = [*self.docker_home, "docker", "compose", *files]
        self.label = ""
        self.vol = ""
        self.old_image_ok = True
        self.db_arg = "/data/emporia.sqlite3"

    def _exec_py(self, code: str, *args: str) -> tuple[int, str]:
        return self.c.io.run([*self.sudo, "docker", "exec", self.o.container, "python", "-c", code, *args])

    def health(self) -> dict | None:
        rc, out = self._exec_py("import sys,urllib.request as u\nprint(u.urlopen('http://127.0.0.1:%d/health',timeout=5)"
                                ".read().decode())" % DOCKER_PORT)
        try:
            h = json.loads(out.strip().splitlines()[-1]) if rc == 0 and out.strip() else None
        except ValueError:
            return None
        return h if isinstance(h, dict) else None

    def get_json(self, path: str):
        rc, out = self._exec_py("import sys,urllib.request as u\ntry:\n print(u.urlopen('http://127.0.0.1:%d'+sys.argv[1],"
                                "timeout=5).read().decode())\nexcept Exception:\n print('null')" % DOCKER_PORT, path)
        try:
            return json.loads(out.strip().splitlines()[-1]) if rc == 0 and out.strip() else None
        except ValueError:
            return None

    def inspect(self) -> dict:
        c, o, io = self.c, self.o, self.c.io
        if not o.sudo:
            bad = [str(p) for p in (o.folder, self.snippet, self.envf) if io.exists(p) and not io.writable(p)]
            if bad:
                raise Stop(f"you cannot read and write {', '.join(bad)} (an earlier setup left them owned by root). "
                           f"Take them once, then run this again (nothing was changed):\n     "
                           f"{own_files_fix(o.folder)}")
        h = self.health()
        if not h:
            raise Stop(f"the relay container {o.container} is not answering on /health")
        rc, vol = io.run([*self.sudo, "docker", "inspect", o.container, "--format",
                          '{{range .Mounts}}{{if eq .Destination "/data"}}{{if .Name}}{{.Name}}{{else}}{{.Source}}{{end}}{{end}}{{end}}'])
        self.vol = vol.strip()
        if rc != 0 or not self.vol:
            raise Stop("could not find the relay's /data (nothing changed)")
        c.say(f"   data at: {self.vol}")
        stat = "import os; print(os.stat('/data').st_ino, os.stat('/data/emporia.sqlite3').st_ino)"
        rc1, live = io.run([*self.sudo, "docker", "exec", o.container, "python", "-c", stat])
        rc2, comp = io.run([*self.compose, "run", "--rm", "--no-deps", o.service, "python", "-c", stat])
        if rc1 != 0:
            raise Stop("could not read the live relay's /data (nothing changed)")
        if rc2 != 0:
            raise Stop(f"could not start compose's {o.service} to compare its /data (nothing changed)")
        if live.strip() != comp.strip():
            raise Stop(f"compose's {o.service} does not see the live relay's /data (nothing changed)")
        c.say(f"   same /data as compose's {o.service}: yes")
        if not (self._private_dir(self.bdir)):
            raise Stop(f"cannot write the backup folder {self.bdir} (nothing changed); pick one with --backup-dir")
        rc, _ = io.run([*self.sudo, "docker", "pull", "-q", BACKUP_IMAGE])
        if rc != 0:
            raise Stop(f"could not fetch {BACKUP_IMAGE} for the backup (nothing changed)")
        c.say(f"   backup folder ready: {self.bdir}")
        return h

    def _private_dir(self, d: Path) -> bool:
        rc, _ = self.c.io.run(["sh", "-c", f'(umask 077 && mkdir -p "{d}") && chmod 700 "{d}" && [ -w "{d}" ]'])
        return rc == 0

    def current_commit(self) -> str:
        c = self.c
        rc, text = c.io.run([*self.sudo, "cat", str(self.snippet)])
        m = re.search(r"emporia\.git#([0-9a-f]{7,40})", text)
        if rc != 0 or not m:
            raise Stop(f"no pinned commit (emporia.git#<sha>) in {self.snippet}")
        self.pinned = m.group(1)
        m = re.search(r"\bimage:\s*[\"']?emporia-relay:([\w.-]+)", text)
        self.label = m.group(1) if m else self.pinned[:12]
        h = self.health() or {}
        if self.pinned == self.o.to:
            if h.get("build") == self.o.to[:8]:
                return self.o.to
            raise Stop(f"the pin already names {self.o.to} but the relay runs build '{h.get('build') or 'none'}' (an "
                       f"earlier run stopped part way). Restore the snippet from its newest {self.snippet}.bak-* copy and "
                       f"run this again")
        # the full sha of what runs: the pin may be short; /health's build is the short commit
        return self.pinned

    def prepare(self) -> None:
        c, o = self.c, self.o
        # The label the running image has in the snippet, which a pin moved by hand leaves behind: read, never assumed from the
        # pin, or the new build takes the old image's label and a way back starts the new code (seen live, 12-25).
        old, new12 = self.label, o.to[:12]
        self.bak = f"{self.snippet}.bak-{c.stamp}"
        if old != self.pinned[:12]:
            c.say(f"   the running image is labeled emporia-relay:{old}, not after its commit: it keeps that label, the new one "
                  f"gets its own")
        rc, _ = c.io.run([*self.sudo, "docker", "image", "inspect", f"emporia-relay:{old}"])
        self.old_image_ok = rc == 0 and old != new12
        if not self.old_image_ok:
            c.say(f"   the previous image emporia-relay:{old} is not kept on this machine: a rollback would build it again")
        rc, text = c.io.run([*self.docker_home, "docker", "buildx", "ls"])
        if rc != 0 and "permission denied" in text.lower():
            raise Stop(f"Docker cannot build as this user: {text.strip()[:200]}\n     Nothing was changed. If the last update "
                       f"was run with --sudo, run this one with --sudo too")
        if rc != 0:
            c.problems.append(f"`docker buildx ls` failed: {text.strip()[:200]}")
        rc, _ = c.change([*self.sudo, "cp", "-a", str(self.snippet), self.bak], "the snippet backup")
        if rc != 0:
            raise Stop("the compose snippet could not be copied first (nothing was changed)")
        if o.check:
            c.say(f"   would run: sed -i s/emporia.git#{self.pinned}/emporia.git#{o.to}/ and emporia-relay:{old} -> "
                  f"emporia-relay:{new12} in {self.snippet}")
        else:
            c.code_changed = True
            rc, _ = c.io.run([*self.sudo, "sed", "-i", f"s/emporia.git#{self.pinned}/emporia.git#{o.to}/g; "
                              f"s/emporia-relay:{re.escape(old)}/emporia-relay:{new12}/g", str(self.snippet)])
            rc2, text = c.io.run([*self.sudo, "cat", str(self.snippet)])
            if rc != 0 or f"emporia.git#{o.to}" not in text:
                be_restore_pin_if_needed(self, c)
                raise Stop("the pin did not change; the relay was not stopped")
            if re.search(r"^\s*image:", text, re.M) and f"emporia-relay:{new12}" not in text:
                new12, self.old_image_ok = "", False
                c.say("   the snippet's image: line is not emporia-relay:<commit>, so the new build takes the old image's name and "
                      "a way back builds the old code again")
        rc, _ = c.change([*self.compose, "build", "--build-arg", f"EMPORIA_BUILD_COMMIT={o.to}", o.service], "the build")
        if rc != 0:
            be_restore_pin_if_needed(self, c)
            raise Stop("the build failed; the relay was not stopped")
        if not o.check:
            c.say(f"   built {'emporia-relay:' + new12 if new12 else 'the image'}; pinned {o.to}")

    def tidy(self) -> None:
        """Nothing was unpacked: the new code is an image."""

    def tool(self, *args: str, swapped: bool = False) -> list[str]:
        return [*self.compose, "run", "--rm", "--no-deps", self.o.service, "emporia", "relay", *args]

    def preflight_args(self) -> list[str]:
        return []

    def disk_cmd(self) -> list[str]:
        """The running relay's own `disk_floor`, in its container: its /data and its setting. (A Docker update fetches
        this file alone, so the rule is not beside it.)"""
        return [*self.sudo, "docker", "exec", self.o.container, "python", "-c",
                "from emporia.disk_floor import line, state\n" + DISK_PROBE, "/data"]

    def stop(self) -> tuple[int, str]:
        return self.c.change([*self.compose, "stop", self.o.service], "the stop")

    def start(self) -> tuple[int, str]:
        return self.c.change([*self.compose, "up", "-d", "--force-recreate", self.o.service], "the start")

    def take_backup(self) -> str:
        c = self.c
        name = f"emporia-data-{c.stamp}.tgz"
        rc, _ = c.change([*self.sudo, "docker", "run", "--rm", "--network", "none", "-v", f"{self.vol}:/data:ro",
                          "-v", f"{self.bdir}:/b", BACKUP_IMAGE, "sh", "-c", f"umask 077 && tar czf /b/{name} -C /data ."],
                         "the backup")
        if rc == 0 and not self.o.check:
            rc, _ = c.io.run([*self.sudo, "test", "-s", f"{self.bdir}/{name}"])
        if rc != 0:
            raise Stop("the backup failed")
        return f"{self.bdir}/{name}"

    def activate(self) -> bool:
        """The image is built and the pin set (step 3); what is left is the build-commit line of the .env."""
        c, o = self.c, self.o
        if o.check:
            c.say(f"   the image carries the build commit; a line EMPORIA_BUILD_COMMIT= in {self.envf}, if there is "
                  f"one, would be set to {o.to} (backup first)")
            return True
        rc, text = c.io.run([*self.sudo, "cat", str(self.envf)])
        if rc == 0 and re.search(r"^EMPORIA_BUILD_COMMIT=", text, re.M):
            c.io.run([*self.sudo, "cp", "-a", str(self.envf), f"{self.envf}.bak-{c.stamp}"])
            self.env_changed = True
            rc, _ = c.io.run(env_rewrite_cmd(str(self.envf), f"s/^EMPORIA_BUILD_COMMIT=.*/EMPORIA_BUILD_COMMIT={o.to}/",
                                             self.sudo))
            c.say(f"   set EMPORIA_BUILD_COMMIT in {self.envf} (backup {self.envf}.bak-{c.stamp})")
            return rc == 0
        c.say(f"   the image carries it; {self.envf} has no EMPORIA_BUILD_COMMIT line and is not changed")
        return True

    env_changed = False

    def restore_code(self) -> bool:
        c = self.c
        ok = True
        rc, _ = c.io.run([*self.sudo, "cp", "-a", self.bak, str(self.snippet)])
        ok = rc == 0
        if self.env_changed:
            rc, _ = c.io.run([*self.sudo, "cp", f"{self.envf}.bak-{c.stamp}", str(self.envf)])   # in place: keeps group 10001
            ok = ok and rc == 0
        if ok and not self.old_image_ok:
            rc, _ = c.io.run([*self.compose, "build", "--build-arg", f"EMPORIA_BUILD_COMMIT={c.old}", self.o.service])
            ok = rc == 0
        c.code_changed = not ok
        return ok

    def restore_data(self) -> bool:
        c = self.c
        name = Path(c.backup).name
        failed = f"_failed-{c.stamp}"
        script = (f"mkdir /data/{failed} && find /data -mindepth 1 -maxdepth 1 ! -name {failed} -exec mv {{}} "
                  f"/data/{failed}/ \\; && tar xzf /b/{name} -C /data")
        rc, _ = c.io.run([*self.sudo, "docker", "run", "--rm", "-v", f"{self.vol}:/data", "-v", f"{self.bdir}:/b",
                          BACKUP_IMAGE, "sh", "-c", script])
        return rc == 0

    def prune(self) -> None:
        c, keep = self.c, self.o.keep_backups
        if keep <= 0:
            c.say("   older backups: all kept (--keep-backups 0)")
            return
        names = [n for n in c.io.listdir(self.bdir) if re.fullmatch(r"emporia-data-\d{8}T\d{6}Z\.tgz", n)
                 and n != f"emporia-data-{c.stamp}.tgz"]
        for n in sorted(names, reverse=True)[max(keep - 1, 0):]:
            rc, _ = c.io.run([*self.sudo, "rm", "-f", f"{self.bdir}/{n}"])
            if rc == 0:
                c.say(f"   removed an older backup: {n} (keeping the newest {keep})")

    def manual_rollback(self) -> list[str]:
        c, sp = self.c, " ".join(self.sudo)
        cp = " ".join(self.compose)
        out = ["Rollback, if you need it (this update's backup is kept):", f"  1. {cp} stop {self.o.service}"]
        if c.old:
            out.append(f"  2. {sp} cp -a {self.snippet}.bak-{c.stamp} {self.snippet}     (the old pin, {c.old})".replace("  cp", " cp"))
        out.append(f"  3. only if the database upgrade ran: move the data aside and untar the backup into it "
                   f"({self.vol or '<data volume or folder>'}, {self.bdir}/emporia-data-{c.stamp}.tgz)")
        out.append(f"  4. {cp} build --build-arg EMPORIA_BUILD_COMMIT={c.old or '<old sha>'} {self.o.service} && "
                   f"{cp} up -d --force-recreate {self.o.service}"
                   + ("   (the old image is still here: the build is quick)" if self.old_image_ok else
                      "   (both commands: the old image is not here, so it has to be built)"))
        return out


# ─── what `--check` says at its end ─────────────────────────────────────────────────────────────────────────────

def next_command(o: Options, own_commit: str) -> str:
    """The real run of what was just checked: the person's own options, and the commit that was checked."""
    flags = [f for f, on in (("--sudo", o.sudo), ("--yes", o.yes), ("--allow-older", o.allow_older),
                             ("--any-branch", o.any_branch)) if on]
    usual = Path("~/.emporia" if o.layout == "docker" else "~/emporia-relay").expanduser().resolve()
    for flag, value, default in (("--dir", o.folder, usual), ("--service", o.service, SERVICE),
                                 ("--container", o.container, "emporia-relay"), ("--repo", o.repo, None),
                                 ("--backup-dir", o.backup_dir, None), ("--keep-backups", o.keep_backups, 5)):
        if value != default and value is not None:
            flags += [flag, str(value)]
    for f in o.files:
        flags += ["-f", f]
    words = " ".join(shlex.quote(f) for f in flags)
    if o.command.startswith("sh "):                    # installer/relay-update.sh takes the commit by itself
        return " ".join(filter(None, (o.command, words, o.to)))
    command = o.command
    if o.layout == "service" and not own_commit:       # an installed package (uvx), not a checkout with git data
        command = f"uvx --from git+https://github.com/{o.slug}@{o.to} emporia relay update"
    return " ".join(filter(None, (command, "--to", o.to, words)))


# ─── the one order of steps ─────────────────────────────────────────────────────────────────────────────────────

def update(o: Options, io: IO) -> int:
    heard = Interrupts(io.run)
    with signals(heard):
        return _update(o, replace(io, run=heard.run), heard)


def _update(o: Options, io: IO, heard: Interrupts) -> int:
    c = Ctx(o, io)
    say = io.say
    be = DockerBackend(c) if o.layout == "docker" else ServiceBackend(c)

    def step(title: str) -> None:
        say("")
        say(f"== {title}")

    def verdict(already: bool = False) -> int:
        """The last line of `--check`: good with the command to run, or what to fix first."""
        head = "--check: nothing was changed."
        if c.problems:
            say(f"{head} Fix this first, then run the check again: {'; '.join(c.problems)}")
            return EXIT_STOP
        if already:
            say(f"{head} Looks good: the relay already runs {o.to[:12]}, so there is nothing to run.")
            return 0
        run_next = next_command(o, io.own_commit())
        if unconfirmed:
            say(f"{head} Not all confirmed: {unconfirmed}. To go on anyway, run: {run_next}")
            return EXIT_STOP
        say(f"{head} Looks good so far (the real run also checks the database, the connected agents, free disk space and "
            f"the new code). Next, run: {run_next}")
        return 0

    def verify_same(h: dict | None, build: str) -> tuple[bool, str]:
        shown = f"{h.get('relay_id')} {h.get('relay_public_key')}" if h else ""
        return bool(h) and shown == c.before and (h.get("build") == build if build else h.get("build") != o.to[:8]), shown

    def wait_health() -> dict | None:
        h = None
        for _ in range(60):
            h = be.health()
            if h:
                break
            io.sleep(3)
        return h

    def back_out(reason: str, *, data: bool, code: int = EXIT_ROLLED_BACK) -> int:
        """Put the old relay back: stop the new one if it ran, old code or image tag, the data when the schema upgrade
        was begun, start, check. The failed data folder is moved aside, never deleted.

        A data restore also rolls the transparency log back. After step 9 began, the new relay has served agents for a
        few minutes and may have signed states the backup does not hold; an agent that kept one reports "the log
        shrank", and once the log grows past what it kept, "will not prove one grew from the other", every day, until
        a restore starts a new log with a signed hand-over (a later release). Step 8 is the last step a rollback from
        loses no signed state."""
        c.going_back = True                      # begun once, and nothing interrupts it
        heard.stop_hearing()
        say(f"!!! {reason}")
        say("   rolling back by itself")
        be.stop()
        ok = True
        if c.code_changed:
            ok = be.restore_code()
            say("   old code is back" if ok else "   the old code could not be put back")
        if data and c.schema_attempted:
            if c.backup:
                restored = be.restore_data()
                ok = ok and restored
                say(f"   the data is restored from {c.backup}; the failed folder was moved aside, not deleted" if restored
                    else "   the data could not be restored")
            else:
                ok = False
                say("   no data backup exists to restore")
        if ok:
            be.start()                           # (what counts is what answers, not what the command said)
            same, shown = verify_same(wait_health(), c.before_build)
            if same:
                say(f"ROLLED BACK: the relay runs {c.old[:8]} again, same relay_id and key. Backup kept: {c.backup or '(none)'}")
                return code
            say(f"!!! the old relay did not come back as it was (identity {shown or 'not answering'}). Delete nothing.")
        return by_hand()

    def by_hand() -> int:
        say("   THE RELAY MAY BE STOPPED. These steps bring the old one back:")
        for line in be.manual_rollback():
            say(line)
        return EXIT_ROLLBACK_FAILED

    unconfirmed = ""                     # a check that failed and that an option let pass
    try:
        step(f"1. the commit {o.to or '(the newest release)'}")
        if not o.to:
            o.to = io.latest(o.slug)
            if o.to:
                say(f"   the newest release: {o.to}")
        if not SHA_RE.fullmatch(o.to):
            raise Stop(f"a full 40-character commit sha is needed (got {o.to!r}); a short one can name two commits"
                       + (" (and the release list could not be read: pass --to <full sha>)" if not o.to else ""))
        if wrong := wrong_layout(o, io):
            raise Stop(wrong)
        if not io.on_github(o.slug, o.to):
            raise Stop(f"GitHub does not know commit {o.to} in {o.slug} (is it pushed? is it the full sha?)")
        say("   on GitHub: yes")
        if io.on_main(o.slug, o.to):
            say(f"   on {o.slug}'s main branch: yes")
        elif o.any_branch:
            unconfirmed = f"the commit is not confirmed on {o.slug}'s main branch (you passed --any-branch)"
            say(f"   on {o.slug}'s main branch: not confirmed (--any-branch: continuing)")
        else:
            raise Stop(f"commit {o.to} is not confirmed on {o.slug}'s main branch (a fork's commit, or GitHub's rate "
                       f"limit); release commits are on main. Add --any-branch only if you mean another branch")
        if o.layout == "service" and (own := io.own_commit()) and own != o.to[:8]:
            raise Stop(f"this command is running code of {own}, not of {o.to[:8]}: a service relay is updated from the "
                       f"target release, so its code checks its own database. Run:\n"
                       f"     {next_command(o, '')}{' --check' if o.check else ''}")

        step("2. the relay as it is")
        h = be.inspect()
        c.before = f"{h.get('relay_id')} {h.get('relay_public_key')}"
        c.before_build = str(h.get("build") or "")
        say(f"   identity: {c.before}; build {h.get('build')}; schema {h.get('schema_version')}")
        st = be.get_json("/log/state")
        c.log_size = int(st["size"]) if isinstance(st, dict) and isinstance(st.get("size"), int) else 0
        if not (h.get("relay_id") and h.get("relay_public_key")):
            c.problems.append("the relay's /health does not give its relay_id and key")
        if "log" in (h.get("relay_modules") or {}) and not (isinstance(st, dict) and isinstance(st.get("size"), int)):
            c.problems.append("the relay keeps a transparency log, and its state (/log/state) could not be read")

        step("3. fetch the new code (the relay keeps serving)")
        c.old = be.current_commit()
        say(f"   running now: {c.old}")
        if c.old == o.to:
            say(f"   already at {o.to}. Nothing to do.")
            if not o.check:
                return 0
            if c.before_build != o.to[:8]:
                c.problems.append(f"the code is at {o.to[:12]} but the relay runs build "
                                  f"'{c.before_build or 'unknown'}': restart it")
            return verdict(already=True)
        be.prepare()

        step("4. dry runs with the new code (change nothing): the database, and who is connected")
        upgrade = be.tool("upgrade", "--db", be.db_arg)
        rc, plan = io.run([*upgrade, "--dry-run"]) if not o.check else (0, "")
        if o.check:
            say(f"   would run: {' '.join([*upgrade, '--dry-run'])}")
            say(f"   would run: python3 relay_compat.py --db {be.db_arg} --oldest <the target's>   (stops when a connected agent is older "
                f"than the target supports, unless --allow-older)")
        else:
            say(plan.rstrip())
            if rc in NOT_RUN_RC or "permission denied" in plan.lower():
                be_restore_pin_if_needed(be, c)
                raise Stop("could not run the new code (see above), so the database was not checked; the relay was not "
                           "stopped")
            if rc != 0:
                be_restore_pin_if_needed(be, c)
                raise Stop("the new release refuses this database (see above); the relay was not stopped")
            c.need_upgrade = NOTHING_TO_DO not in plan
            say("   this release upgrades the database" if c.need_upgrade else "   no upgrade needed")
            try:
                rc, out = io.run(be.compat_cmd() if o.layout == "service" else be.tool("compat", "--db", be.db_arg))
            except Stop:
                if not o.allow_older:
                    raise
                rc, out = 1, ""
            rep = _json_after(out, COMPAT_MARK)
            say("\n".join(ln for ln in out.splitlines() if not ln.startswith(COMPAT_MARK)).rstrip() or "   (no answer)")
            if rc != 0 or rep is None:
                if not o.allow_older:
                    be_restore_pin_if_needed(be, c)
                    raise Stop("could not read which agents are connected, so the update does not know whether the "
                               "target still supports them. Nothing was stopped. Add --allow-older to go on anyway")
            elif rep.get("older") and not o.allow_older:
                be_restore_pin_if_needed(be, c)
                versions = ", ".join(f"{v} x{n}" for v, n in sorted((rep.get("older_versions") or {}).items()))
                raise Stop(f"{rep['older']} registered agent(s) are older than this release supports "
                           f"({versions}; it serves {rep.get('oldest_supported')} and later). The relay was not "
                           f"stopped and nothing was changed. Update those agents first, or add --allow-older to go on"
                           + (f" (only agents active in the last {rep['window_days']} days are counted)"
                              if rep.get("window_days") else ""))
            elif rep.get("older"):
                say("   --allow-older: going on although some agents are older than the target supports")
        # Before anything is stopped (the fetch and the build have used their space by now): below the floor, the backup
        # or the upgrade could fill the disk, and the relay would refuse new content afterwards.
        if o.check:
            say("   would check: free disk space against the relay's floor, before the stop")
        else:
            argv = be.disk_cmd()
            rc, out = io.run(argv) if argv else (1, "")
            disk = _json_after(out, DISK_MARK) if rc == 0 else None
            if disk is None:
                say("   free disk space could not be read: not checked")
            elif disk.get("below"):
                be_restore_pin_if_needed(be, c)
                raise Stop(f"not enough free disk space, so the relay was not stopped. {disk.get('line')}")
            else:
                say(f"   {disk.get('line')}")
        if o.check:
            say("   would ask: apply the upgrade shown by the dry run? [y/N]   (only when it shows one; --yes answers it)")
        elif c.need_upgrade and not o.yes and not io.ask("Stop the relay for some minutes, back it up and apply the upgrade shown above?"):
            be_restore_pin_if_needed(be, c)
            say("Stopped: not a yes. The relay was not stopped and its database is as it was.")
            return EXIT_STOP

        step("5. stop the relay and take a full backup of its data")
        c.touched = not o.check
        rc, _ = be.stop()
        if rc != 0:
            if not verify_same(be.health(), c.before_build)[0]:
                return back_out("the relay did not stop cleanly", data=False, code=EXIT_STOP)
            c.touched = False
            be_restore_pin_if_needed(be, c)
            raise Stop("could not stop the relay: it still runs, on the old code, and its database is as it was")
        try:
            c.backup = be.take_backup()
        except Stop:
            return back_out("the backup failed", data=False, code=EXIT_STOP)
        say(f"   backup: {c.backup}" + ("" if o.check else " (owner only)"))

        step("6. upgrade the database, only if the schema changes")
        if o.check:
            say(f"   would run: {' '.join([*upgrade, '--yes'])}   (only when step 4 shows an upgrade)")
        elif c.need_upgrade:
            c.schema_attempted = True
            rc, out = io.run([*upgrade, "--yes"])
            if rc != 0:
                say(out.strip()[:400])
                return back_out("THE DATABASE UPGRADE FAILED", data=True)
            say("   upgraded")
        else:
            say("   not needed")

        step("7. the new code goes in place")
        if not be.activate():
            return back_out("the new code could not be put in place", data=True)

        step("8. the new code starts on a side port and is checked (no agent can reach it)")
        pf = [*be.tool("preflight", "--db", be.db_arg, "--expect-identity", c.before, "--expect-build", o.to[:8],
                       "--expect-log-size", str(c.log_size), *be.preflight_args(), swapped=True)]
        if o.check:
            say(f"   would run: {' '.join(pf)}")
            step("9. start the new relay for real, and check it is the same relay")
            be.start()
            say(f"   would check: /health shows the same relay_id and relay_public_key as before, and build {o.to[:8]}")
            for line in be.manual_rollback():
                say(line)
            say("")
            return verdict()
        rc, out = io.run(pf)
        say("\n".join(ln for ln in out.splitlines() if not ln.startswith(PREFLIGHT_MARK)).rstrip())
        if rc != 0:
            return back_out("the new code did not pass its check on the side port; nothing served it", data=True)
        say("   passed")

        step("9. start the new relay for real, and check it is the same relay")
        rc, _ = be.start()
        after = wait_health() if rc == 0 else None
        same, shown = verify_same(after, o.to[:8])
        say(f"   before: {c.before}")
        say(f"   after:  {shown or '(not answering)'}")
        say(f"   build:  {(after or {}).get('build')} (wanted {o.to[:8]})")
        if not same:
            return back_out("NOT AS EXPECTED: the relay's identity or its build differs from what was checked", data=True)
        c.done = True
        say(f"SAME RELAY, NEW BUILD - DONE. Backup: {c.backup}")
        be.prune()
        for line in be.manual_rollback():
            say(line)
        return 0
    except Stop as e:
        if c.touched and not c.done:
            return by_hand() if c.going_back else back_out(str(e), data=True)
        say(f"STOP: fix this first, then run the check again: {e}" if o.check else f"STOP: {e}")
        return EXIT_STOP
    except KeyboardInterrupt:
        heard.off = True
        if c.done:
            return 0
        if c.touched:
            return by_hand() if c.going_back else back_out("interrupted; do not press anything", data=True)
        if o.check:
            say("Interrupted. --check: nothing was changed.")
            return EXIT_STOP
        be_restore_pin_if_needed(be, c)
        say("Interrupted: the relay was not stopped and its database is as it was.")
        return EXIT_STOP
    except Exception as e:             # a question that was cancelled (Esc in the CLI's own prompt), or a bug of this file
        if c.touched and not c.done:
            return by_hand() if c.going_back else back_out(f"unexpected: {e!r}", data=True)
        be_restore_pin_if_needed(be, c)
        raise
    finally:
        be.tidy()


class Interrupts:
    """The handler of Ctrl-C, a `kill` and a closed terminal. While a command runs it only takes note, and `run` raises when the
    command has ended: a command cut off half way (or, under sudo, one that cannot be cut off) leaves nobody knowing what it did.
    `off`: not heard any more."""

    def __init__(self, run):
        self._run, self.busy, self.heard, self.off = run, False, False, False

    def __call__(self, *_: object) -> None:
        if self.off:
            return
        self.heard = True
        if not self.busy:
            raise KeyboardInterrupt

    def stop_hearing(self) -> None:
        """From here on a Ctrl-C or a closed terminal reaches neither this program nor the commands it starts (a child keeps an
        ignored signal ignored). `signals` puts the caller's own handlers back at the end."""
        self.off = True
        for name in ("SIGINT", "SIGHUP"):
            sig = getattr(signal, name, None)
            if sig and signal.getsignal(sig) is self:
                signal.signal(sig, signal.SIG_IGN)

    def run(self, argv, cwd=None):
        self.busy = True
        try:
            got = self._run(argv, cwd=cwd)
        finally:
            self.busy = False
        if self.heard and not self.off:
            raise KeyboardInterrupt
        return got


@contextmanager
def signals(handler):
    """Ctrl-C, a `kill` and a closed terminal go to `handler` inside the block (only the main thread can set that). One the
    caller already ignores stays ignored: `nohup` means go on."""
    kept = {}
    try:
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            sig = getattr(signal, name, None)
            if sig and signal.getsignal(sig) != signal.SIG_IGN:
                kept[sig] = signal.signal(sig, handler)
    except ValueError:
        pass
    try:
        yield
    finally:
        for sig, old in kept.items():
            signal.signal(sig, old if old is not None else signal.SIG_DFL)


def be_restore_pin_if_needed(be, c: Ctx) -> None:
    """A stop after the new code was fetched or built but before the relay was stopped: put the pin back."""
    if not c.code_changed or be.name != "docker":
        return
    if be.restore_code():
        c.io.say("   (the pin is restored; the relay was not stopped)")
        return
    c.io.say("!!! The relay still runs, but its old pin or image could NOT be put back: a restart now would start the new code on "
             "the old database. Do steps 2 and 4 below first.")
    for line in be.manual_rollback():
        c.io.say(line)


# ─── real effects (stdlib only), for the CLI and for installer/relay-update.sh ───────────────────────────────────

def _fetch(url: str, accept: str = "") -> str:
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "emporia-relay-update"} if accept
                                 else {"User-Agent": "emporia-relay-update"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode()


#: What a terminal sends beside the keys: escape sequences (arrows, focus, pasted-text marks, reports) and control characters.
_TERMINAL_NOISE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1bO.|[\x00-\x1f\x7f-\x9f]")


def read_answer(text: str) -> bool | None:
    """A person's y or n (an empty answer is no) without what their terminal added; None when it is neither."""
    word = _TERMINAL_NOISE.sub("", text).strip().lower()
    if word in ("y", "yes"):
        return True
    return False if word in ("n", "no") or not text.strip() else None


def real_io(*, ask=None, health=None, say=print) -> IO:
    import subprocess
    import time
    from datetime import datetime, timezone          # (`datetime.UTC` is 3.11's; this runs on the host's python3, 3.9 and newer)

    api = os.environ.get("EMPORIA_UPDATE_API", "https://api.github.com")
    raw = os.environ.get("EMPORIA_UPDATE_RAW", "https://raw.githubusercontent.com")

    def run(argv, cwd=None):
        try:
            r = subprocess.run(argv, capture_output=True, text=True, cwd=cwd, timeout=1800)
        except (OSError, subprocess.SubprocessError) as e:
            return 127, str(e)
        # An answer is read from stdout alone: docker compose prints its progress and warnings on stderr. A failure keeps both.
        return r.returncode, (r.stdout or "") + ((r.stderr or "") if r.returncode else "")

    def on_github(slug, sha):
        try:
            return _fetch(f"{api}/repos/{slug}/commits/{sha}", "application/vnd.github.sha").strip() == sha
        except (OSError, ValueError):
            return False

    def on_main(slug, sha):
        try:
            return json.loads(_fetch(f"{api}/repos/{slug}/compare/main...{sha}")).get("status") in ("behind", "identical")
        except (OSError, ValueError):
            return False

    def latest(slug):
        try:
            data = json.loads(_fetch(f"{raw}/{slug}/main/releases.json"))
        except (OSError, ValueError):
            return ""
        items = data.get("releases") if isinstance(data, dict) and "releases" in data else data
        item = data.get("latest") if isinstance(data, dict) and "latest" in data else (items[-1] if items else {})
        sha = item.get("sha", "") if isinstance(item, dict) else ""
        return sha if SHA_RE.fullmatch(sha or "") else ""

    def own_commit():
        try:
            from emporia import build_info
            return build_info.commit() or ""
        except Exception:           # noqa: BLE001 — a standalone copy of this file has no package beside it
            return ""

    def default_health(url):
        try:
            return json.loads(_fetch(url + "/health"))
        except (OSError, ValueError):
            return None

    def default_ask(q):
        for _ in range(3):
            try:
                said = read_answer(input(f"{q} [y/N] "))
            except EOFError:
                return False
            if said is not None:
                return said
            say("   That was not readable as an answer: type y or n, then Enter (--yes skips this question).")
        return False

    def careful_say(text=""):
        try:
            say(text)
        except (OSError, ValueError):
            pass                # the terminal is gone: the way back goes on without words

    return IO(run=run, health=health or default_health, ask=ask or default_ask, on_github=on_github, on_main=on_main,
              latest=latest, own_commit=own_commit, say=careful_say, sleep=time.sleep,
              stamp=lambda: datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
              writable=lambda p: os.access(p, os.R_OK | os.W_OK))


def main(argv: list[str] | None = None) -> int:
    """Run standalone (what `installer/relay-update.sh` does with this file fetched at the target commit)."""
    p = argparse.ArgumentParser(prog="relay_update.py", description="Update an Emporia relay (Docker or service).")
    p.add_argument("to", nargs="?", default="", help="the full 40-character commit sha (default: the newest release)")
    p.add_argument("--layout", choices=["service", "docker"], default="docker")
    p.add_argument("--check", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--allow-older", action="store_true")
    p.add_argument("--any-branch", action="store_true")
    p.add_argument("--sudo", action="store_true")
    p.add_argument("--dir", default="~/.emporia")
    p.add_argument("--service", default=SERVICE)
    p.add_argument("--container", default="emporia-relay")
    p.add_argument("--backup-dir", default="")
    p.add_argument("--keep-backups", type=int, default=int(os.environ.get("EMPORIA_UPDATE_KEEP_BACKUPS", "5")))
    p.add_argument("-f", dest="files", action="append", default=[])
    a = p.parse_args(argv)
    o = Options(to=a.to.strip().lower(), folder=Path(a.dir).expanduser().resolve(), layout=a.layout, check=a.check,
                yes=a.yes, allow_older=a.allow_older, any_branch=a.any_branch, sudo=a.sudo, service=a.service,
                container=a.container, files=a.files, keep_backups=a.keep_backups,
                command="sh relay-update.sh" + (" --layout service" if a.layout == "service" else ""),
                backup_dir=Path(a.backup_dir).expanduser().resolve() if a.backup_dir else None)
    return update(o, real_io())


if __name__ == "__main__":
    sys.exit(main())
