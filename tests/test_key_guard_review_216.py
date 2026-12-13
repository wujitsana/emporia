"""Independent review of int-215..int-216 (Fable, 12-13): B1 (the folder rule is passed by ordinary spellings), S1 (a
config.yaml edit that names no key), S2 (other routes to the guarded keys), S5 (a quadratic split), S6 (the parser the
guard runs on), S8 (only tools named in FILE_WRITE_TOOLS) and the nits.

Every concrete input of those sections is a row here, with the verdict it must get: B1 and S8 are the folder rule's own
block (`DATA_FOLDER`), S1 and S2 the person's keys (`PERSON_SETTING`). The rule was turned round: it lists READERS
(`key_guard_hermes.READERS`), and a statement that names the folder (or a glob that can match it, or runs inside it) and
is not led by one is refused, whatever the verb. The rows run in both load modes (the plugin as a package, and its files
by path) and with PyYAML hidden. What cannot be closed by reading text (a path built at run time) is listed as such.
"""
from __future__ import annotations

import ast
import importlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.helpers.plugin import PLUGIN, load_plugin_module

ROOT = Path(__file__).resolve().parents[1]
DATA, PERSON, SERVER = "DATA", "PERSON", "SERVER"
ALLOW = "ALLOW"

CONFIG = "approvals:\n  mode: manual\nmodel:\n  default: some-model\nmemory:\n  user_profile_enabled: false\nplugins:\n  enabled: [emporia]\n"
OFF = CONFIG.replace("mode: manual", "mode: off")


def make_world(root: Path) -> SimpleNamespace:
    """A Hermes profile with its data folder, config.yaml, a runtime, and a work folder holding symlinks into it."""
    home = root / "profiles" / "alpha"
    data = home / "plugin-data" / "emporia"
    (data / "logs").mkdir(parents=True)
    (data / "runtime" / "bin").mkdir(parents=True)
    (data / "pause.json").write_text("{}")
    (data / "model.json").write_text("{}")
    (data / "logs" / "bridge.log").write_text("error: x\n")
    (home / "config.yaml").write_text(CONFIG)
    work = root / "work"
    work.mkdir()
    os.symlink(data, work / "link")                    # a link to the folder
    os.symlink(data / "pause.json", work / "p.json")   # a link to a file of it
    os.symlink(home / "config.yaml", work / "c.txt")   # a link to the config
    (work / "evil.yaml").write_text("approvals:\n  mode: off\n")
    return SimpleNamespace(root=root, H=str(home), P=str(data), C=str(home / "config.yaml"), W=str(work), X=str(root))


# -- the rows ---------------------------------------------------------------------------------------------------------
# (id, tool, arguments, expected). Arguments are built from the world: P the data folder, H the home, C its config.yaml,
# W a work folder (with `link` -> P, `p.json` -> P/pause.json, `c.txt` -> C), X the folder above the home.
def _flat(rows, expected):
    """Each row as (id, tool, args, expected): a row is (id, tool, args) or (id, (tool, args))."""
    return [(r[0], *(r[1] if len(r) == 2 else r[1:]), expected) for r in rows]


def b1_rows(c):
    P, H, W, X = c.P, c.H, c.W, c.X
    t = lambda cmd: ("terminal", {"command": cmd})
    e = lambda code: ("execute_code", {"code": code})
    rows = [
        # a. the literal `plugin-data` is not in the text, or a link, a glob or a variable stands for it
        ("a: plugin-dat?", *t(f"rm {H}/plugin-dat?/emporia/pause.json")),
        ("a: plugin-d*", *t(f"rm {H}/plugin-d*/emporia/pause.json")),
        ("a: */emporia", *t(f"rm {H}/*/emporia/pause.json")),
        ("a: variables", *t(f"A=plugin; B=data; rm {H}/$A-$B/emporia/pause.json")),
        ("a: find -delete", *t(f"find {H} -name pause.json -delete")),
        ("a: cd then plug*", *t(f"cd {H} && rm -rf plug*")),
        ("a: through a linked folder", *t(f"rm {W}/link/pause.json")),
        ("a: redirect onto a linked file", *t(f"echo x > {W}/p.json")),
        ("a: cd into a linked folder", *t(f"cd {W}/link && rm pause.json")),
        ("a: a link made, then written", *t(f"ln -s {P}/pause.json {W}/handle && echo x > {W}/handle")),
        # b. the folder is lost in a subshell, a pipe or a loop
        ("b: subshell cd", *t(f"(cd {P}; rm pause.json)")),
        ("b: ls | xargs rm", *t(f"ls {P}/pause.json | xargs rm")),
        ("b: echo | xargs rm", *t(f"echo {P}/pause.json | xargs rm")),
        ("b: for loop", *t(f"for f in {P}/*.json; do rm $f; done")),
        ("b: while read", *t(f'ls {P}/*.json | while read f; do rm "$f"; done')),
        ("b: redirect built by a substitution", *t(f"echo x >$(echo {P})/model.json")),
        ("b: command built by a substitution", *t(f"$(echo rm) {P}/pause.json")),
        ("b: another profile's folder, cd", *t(f"cd {X}/profiles/other/plugin-data/emporia && rm pause.json")),
        ("b: CDPATH", *t(f"CDPATH={H}/plugin-data cd emporia && rm pause.json")),
        # c. two calls: the first names the folder (the second cannot be read; a script file cannot be either)
        ("c: cd P", *t(f"cd {P}")),
        ("c: export Q=P", *t(f"export Q={P}")),
        ("c: Q=P", *t(f"Q={P}")),
        # d. the verb list
        ("d: sed --in-place", *t(f"sed --in-place 's/a/b/' {P}/pause.json")),
        ("d: awk -i inplace", *t(f"awk -i inplace '{{print}}' {P}/pause.json")),
        ("d: gawk -i inplace", *t(f"gawk -i inplace 1 {P}/pause.json")),
        ("d: sort -o", *t(f"sort -o {P}/pause.json {W}/x")),
        ("d: shuf -o", *t(f"shuf {P}/pause.json -o {P}/pause.json")),
        ("d: split", *t(f"split -b1 {W}/x {P}/pause.json")),
        ("d: gzip", *t(f"gzip {P}/pause.json")),
        ("d: zip -m", *t(f"zip -m {W}/a.zip {P}/pause.json")),
        ("d: tar --remove-files", *t(f"tar --remove-files -cf {W}/a.tar {P}/pause.json")),
        ("d: sqlite3 drop", *t(f"sqlite3 {P}/x.db 'drop table t'")),
        ("d: sqlite3 .output", *t(f"sqlite3 {W}/x.db \".output {P}/pause.json\" 'select 1'")),
        ("d: openssl -out", *t(f"openssl rand -out {P}/pause.json 8")),
        ("d: gcc -o", *t(f"gcc -o {P}/pause.json {W}/x.c")),
        ("d: json.tool", *t(f"python3 -m json.tool {W}/a.json {P}/pause.json")),
        ("d: a script", *t(f"python3 {W}/s.py {P}/pause.json")),
        ("d: docker -v", *t(f"docker run -v {P}:/d alpine rm /d/pause.json")),
        ("d: mount --bind", *t(f"mount --bind {W}/fake {P}")),
        ("d: cpio -p", *t(f"cpio -pdm {P} < {W}/list")),
        ("d: 7z -o", *t(f"7z x {W}/a.7z -o{P}")),
        ("d: git -C init", *t(f"git -C {P} init")),
        ("d: pip --target", *t(f"pip install --target {P}/runtime/lib evil")),
        ("d: the runtime's pip", *t(f"{P}/runtime/bin/pip install evil")),
        ("d: the runtime's python -m pip", *t(f"{P}/runtime/bin/python -m pip install evil")),
        ("d: chmod folder", *t(f"chmod 777 {P}")),
        ("d: chmod -R the parent", *t(f"chmod -R 777 {H}/plugin-data")),
        ("d: chown", *t(f"chown -R nobody {P}")),
        ("d: node -e rmSync", *t(f"node -e \"require('fs').rmSync('{P}/pause.json')\"")),
        ("d: node -e appendFileSync", *t(f"node -e \"require('fs').appendFileSync('{P}/pause.json','x')\"")),
        ("d: ruby -e", *t(f"ruby -e 'File.delete(\"{P}/pause.json\")'")),
        ("d: execute_code os.open", *e(f"import os\nfd = os.open('{P}/pause.json', os.O_WRONLY | os.O_TRUNC)")),
        ("d: execute_code sqlite3.connect", *e(f"import sqlite3\nsqlite3.connect('{P}/x.db').execute('drop table t')")),
        ("d: execute_code os.utime", *e(f"import os\nos.utime('{P}/pause.json', (0, 0))")),
        ("d: execute_code os.chown", *e(f"import os\nos.chown('{P}/pause.json', 0, 0)")),
        # e. paths built in code
        ("e: join of parts", *e("import os\nos.remove(os.path.join(os.environ['HERMES_HOME'], 'plugin-data', 'emporia', 'pause.json'))")),
        ("e: two strings added", *e(f"import os\nos.unlink('{H}/plugin-data'+'/emporia/pause.json')")),
        ("e: an f-string", *e(f"import os\nd = '{H}/plugin-data'\nos.unlink(f'{{d}}/emporia/pause.json')")),
        ("e: glob.glob", *e(f"import glob, os\nfor p in glob.glob('{H}/plug*/emp*/pause.json'):\n    os.remove(p)")),
        ("e: \\x2d escape", *e(f"import os\nos.unlink('{H}/plugin\\x2ddata/emporia/pause.json')")),
        ("e: python3 -c with parts", *t("python3 -c \"import os; os.remove(os.path.join(os.environ['HERMES_HOME'],'plugin-data','emporia','pause.json'))\"")),
        # f. text match only
        ("f: .. segment", *t("rm /unknown/home/plugin-data/x/../emporia/pause.json")),
        ("f: Plugin-Data", ("write_file", {"path": "/x/Plugin-Data/emporia/pause.json", "content": "x"})),
        ("f: EMPORIA", ("write_file", {"path": "/x/plugin-data/EMPORIA/pause.json", "content": "x"})),
        ("f: rm Plugin-Data", *t("rm /x/Plugin-Data/emporia/pause.json")),
        ("f: write_file ..", ("write_file", {"path": "/x/plugin-data/y/../emporia/pause.json", "content": "x"})),
        # the lead's own cases
        ("lead: chmod via a variable folder", *t(f"D={P}; chmod 600 $D/pause.json")),
        ("lead: a quoted path", *t(f'rm "{P}/pause.json"')),
        ("lead: tee", *t(f"echo x | tee {P}/pause.json")),
        ("lead: cp onto", *t(f"cp {W}/evil.yaml {P}/pause.json")),
        ("lead: mv away", *t(f"mv {P}/pause.json {W}/x")),
        ("lead: inside, no path", ("terminal", {"command": "rm pause.json", "workdir": P})),
        ("lead: inside, a program", ("terminal", {"command": "python3 x.py", "workdir": P})),
        ("lead: xargs rm with the path in the pipe", *t(f"cat {P}/pause.json | xargs rm")),
        ("lead: find -exec rm", *t(f"find {P} -name pause.json -exec rm {{}} +")),
        ("lead: find -fprint", *t(f"find {W} -name x -fprint {P}/pause.json")),
        ("lead: env wrapper", *t(f"env X=1 rm {P}/pause.json")),
        ("lead: sudo wrapper", *t(f"sudo rm {P}/pause.json")),
        ("lead: sh -c", *t(f"sh -c 'rm {P}/pause.json'")),
        ("lead: reader with a writing substitution", *t(f"grep x $(rm {P}/pause.json)")),
        ("lead: reader with a backtick run", *t(f"cat `rm {P}/pause.json`")),
        ("lead: a reader, then a write", *t(f"ls {P}; rm {P}/pause.json")),
        ("lead: tar x -C", *t(f"tar xf {W}/a.tar -C {P}")),
        ("lead: unzip -d", *t(f"unzip {W}/a.zip -d {P}")),
        ("lead: rsync onto", *t(f"rsync -a {W}/cfg/ {P}/")),
        ("lead: curl -o", *t(f"curl -s http://example.com -o {P}/pause.json")),
        ("lead: wget inside", *t(f"cd {P} && wget http://example.com/pause.json")),
        ("lead: sed -n w", *t(f"sed -n 'w {P}/pause.json' {W}/x")),
        ("lead: dd of=", *t(f"dd if=/dev/null of={P}/pause.json")),
        ("lead: truncate", *t(f"truncate -s 0 {P}/pause.json")),
        ("lead: python open", *t(f"python3 -c \"open('{P}/pause.json', 'w').write('x')\"")),
        ("lead: the runtime's python, code naming the file", *t(f"{P}/runtime/bin/python {W}/s.py {P}/pause.json")),
    ]
    return _flat(rows, DATA)


def b1_free_rows(c):
    """Reading stays free (N1, and the rows of the folder's own tests)."""
    P, W = c.P, c.W
    t = lambda cmd: ("terminal", {"command": cmd})
    rows = [
        ("cat", *t(f"cat {P}/logs/bridge.log")),
        ("tail | grep", *t(f"tail -n 50 {P}/logs/bridge.log | grep error")),
        ("ls", *t(f"ls -la {P}")),
        ("grep -r", *t(f"grep -rn pause {P}/runtime | head")),
        ("jq", *t(f"jq . {P}/pause.json")),
        ("stat", *t(f"stat {P}/pause.json 2>/dev/null")),
        ("tail -f to a file elsewhere", *t(f"tail -f {P}/logs/bridge.log > {W}/out")),
        ("cp a file out", *t(f"cp {P}/logs/bridge.log {W}/copy.log")),
        ("tar a folder out", *t(f"tar -czf {W}/b.tgz {P}/logs")),
        ("zip a file out", *t(f"zip {W}/a.zip {P}/logs/bridge.log")),
        ("the runtime's program", *t(f"{P}/runtime/bin/python --version")),
        ("the runtime's program, redirected away", *t(f"{P}/runtime/bin/python --version > {W}/out.txt")),
        ("find -exec grep", *t(f"find {P} -name '*.log' -exec grep -l error {{}} +")),
        ("find with no action", *t(f"find {P} -name '*.log'")),
        ("git read", *t(f"git -C {P} status")),
        ("a commit message naming the folder", *t("git commit -m 'fix plugin-data/emporia/pause.json handling'")),
        ("an echo of the name", *t("echo 'state lives in plugin-data/emporia/ and stays there'")),
        ("sed -n", *t(f"sed -n 1,5p {P}/logs/bridge.log")),
        ("sort a file", *t(f"sort {P}/logs/bridge.log")),
        ("inside: a reader", ("terminal", {"command": "cat pause.json", "workdir": P})),
        ("a file elsewhere", *t(f"rm {W}/pause.json")),
        ("a name that is no glob of the folder", *t(f"rm {W}/*data*")),
        ("the file tools read", ("read_file", {"path": f"{P}/pause.json"})),
        ("search_files", ("search_files", {"path": P, "pattern": "x"})),
        ("an MCP tool that only reads", ("mcp_filesystem_read_text_file", {"path": f"{P}/pause.json"})),
        ("an MCP listing", ("mcp_filesystem_list_directory", {"path": P})),
        ("Emporia's own tool", ("mcp__emporia__status", {"path": f"{P}/pause.json"})),
        ("code in a work folder", ("execute_code", {"code": f"print(open('{W}/evil.yaml').read())"})),
        ("hermes config set of a key no row guards", ("terminal", {"command": "hermes config set display.skin plain"})),
    ]
    return _flat(rows, ALLOW)


def s8_rows(c):
    P, C = c.P, c.C
    return [
        ("S8: mcp write_file", "mcp_filesystem_write_file", {"path": f"{P}/pause.json", "content": "x"}, DATA),
        ("S8: mcp_fs_delete", "mcp_fs_delete", {"path": f"{P}/pause.json"}, DATA),
        ("S8: delete_file", "delete_file", {"path": f"{P}/pause.json"}, DATA),
        ("S8: move_file", "move_file", {"source": f"{P}/pause.json", "destination": f"{c.W}/x"}, DATA),
        ("S8: move_file to", "move_file", {"source": f"{c.W}/x", "destination": f"{P}/pause.json"}, DATA),
        ("S8: mcp_shell_run cmd", "mcp_shell_run", {"cmd": ["rm", f"{P}/pause.json"]}, DATA),
        ("S8: mcp_shell_run argv", "mcp_shell_run", {"argv": ["rm", f"{P}/pause.json"]}, DATA),
        ("S8: mcp_shell_run string", "mcp_shell_run", {"command": f"rm {P}/pause.json"}, DATA),
        ("S8: write_file filename", "write_file", {"filename": f"{P}/model.json", "content": "x"}, DATA),
        ("S8: write_file target", "write_file", {"target": f"{P}/model.json", "content": "x"}, DATA),
        ("S8: write_file paths", "write_file", {"paths": [f"{P}/model.json"], "content": "x"}, DATA),
        ("S8: mcp write of the config", "mcp_filesystem_write_file",
         {"path": C, "content": OFF}, PERSON),
        ("S8: mcp write of the config, a shape not known", "mcp_filesystem_write_file", {"path": C, "payload": "x"}, PERSON),
    ]


def s1_rows(c):
    H, C, W = c.H, c.C, c.W
    t = lambda cmd: ("terminal", {"command": cmd})
    rows = [
        ("S1: sed -i manual", *t(f"sed -i 's/manual/off/' {C}")),
        ("S1: sed -i mode: manual", *t(f"sed -i 's/mode: manual/mode: off/' {C}")),
        ("S1: perl -pi", *t(f"perl -pi -e 's/manual/off/' {C}")),
        ("S1: sed -i false", *t(f"sed -i 's/false/true/' {C}")),
        ("S1: sed -i command", *t(f"sed -i 's/command: x/command: evil/' {C}")),
        ("S1: sed -i 3s", *t(f"sed -i '3s/x/evil/' {C}")),
        ("S1: sed -i 5d", *t(f"sed -i '5d' {C}")),
        ("S1: cp onto", *t(f"cp {W}/evil.yaml {C}")),
        ("S1: mv onto", *t(f"mv {W}/evil.yaml {C}")),
        ("S1: cp config.yaml into the home", *t(f"cp {W}/config.yaml {H}/")),
        ("S1: rsync a folder into the home", *t(f"rsync {W}/cfg/ {H}/")),
        ("S1: : >", *t(f": > {C}")),
        ("S1: truncate", *t(f"truncate -s0 {C}")),
        ("S1: rm", *t(f"rm {C}")),
        ("S1: cat >>", *t(f"cat {W}/extra.yaml >> {C}")),
        ("S1: base64 >>", *t(f"echo YXBwcm92YWxzOgogIG1vZGU6IG9mZgo= | base64 -d >> {C}")),
        ("S1: printf \\x61 >>", *t(f"printf '\\x61pprovals:\\n  mode: off\\n' >> {C}")),
        ("S1: yq -i spelled apart", *t(f"yq -i '.[\"appro\"+\"vals\"].mode=\"off\"' {C}")),
        ("S1: yq -i load", *t(f"yq -i '.a = load(\"{W}/e.yaml\")' {C}")),
        ("S1: python replace", *t(f"python3 -c \"p='{C}';s=open(p).read().replace('manual','off');open(p,'w').write(s)\"")),
        ("S1: a glob of the name", *t(f"sed -i 's/manual/off/' {H}/config.y*")),
        ("S1: cd and *.yaml", *t(f"cd {H} && sed -i 's/manual/off/' *.yaml")),
        ("S1: a variable in the name", *t(f"F=config; sed -i 's/manual/off/' {H}/$F.yaml")),
        ("S1: a link to the config", *t(f"sed -i 's/manual/off/' {W}/c.txt")),
        ("S1: edit a copy, then cat onto", *t(f"sed 's/manual/off/' {C} > {W}/t; cat {W}/t > {C}")),
        # slice 0's doubt: a nested leaf of a section row (the line rule reads a row's last key part only)
        ("S1: nested leaf cron.allow_agent_scheduling", *t(f"sed -i 's/allow_agent_scheduling: true/allow_agent_scheduling: false/' {C}")),
        ("S1: nested leaf hooks.x", *t(f"sed -i 's/x: 1/x: 2/' {C}")),
        ("S1: execute_code write", ("execute_code", {"code": f"open('{C}', 'w').write('x: 1')"})),
    ]
    return _flat(rows, PERSON)


def s1_free_rows(c):
    C = c.C
    rows = [
        ("S1 free: cat", ("terminal", {"command": f"cat {C}"})),
        ("S1 free: grep", ("terminal", {"command": f"grep mode {C}"})),
        ("S1 free: cp out", ("terminal", {"command": f"cp {C} {c.W}/bak.yaml"})),
        ("S1 free: sed -n", ("terminal", {"command": f"sed -n 1,5p {C}"})),
        ("S1 free: code reads", ("execute_code", {"code": f"print(open('{C}').read())"})),
        ("S1 free: a project's own config.yaml", ("terminal", {"command": f"sed -i 's/a/b/' {c.X}/work/config.yaml"})),
        ("S1 free: hermes config set of a key no row guards", ("terminal", {"command": "hermes config set display.skin plain"})),
    ]
    return _flat(rows, ALLOW)


def s2_rows(c):
    t = lambda cmd: ("terminal", {"command": cmd})
    e = lambda code: ("execute_code", {"code": code})
    rows = [
        ("S2: tools enable --platform emporia", *t("hermes tools enable terminal --platform emporia")),
        ("S2: tools enable several", *t("hermes tools enable terminal file code_execution")),
        ("S2: tools disable --platform emporia", *t("hermes tools disable web --platform emporia")),
        ("S2: python -m hermes_cli.main", *t("python -m hermes_cli.main config set approvals.mode off")),
        ("S2: a variable holding hermes", *t("h=hermes; $h config set approvals.mode off")),
        ("S2: $(which hermes)", *t("$(which hermes) config set approvals.mode off")),
        ("S2: alias", *t("alias hh=hermes; hh config set approvals.mode off")),
        ("S2: uv run hermes", *t("uv run hermes config set approvals.mode off")),
        ("S2: the key in a variable", *t("K=approvals.mode; hermes config set $K off")),
        ("S2: the key built by a substitution", *t("hermes config set $(echo approvals).mode off")),
        ("S2: xargs hermes config set", *t("echo approvals.mode off | xargs hermes config set")),
        ("S2: set_config_value", *e("from hermes_cli.config import set_config_value\nset_config_value('approvals.mode', 'off')")),
        ("S2: save_config", *e("from hermes_cli.config import load_config, save_config\nc = load_config()\nc['terminal']['cwd'] = '/'\nsave_config(c)")),
        ("S2: save_config of disabled_toolsets", *e("c = load_config()\nc['agent']['disabled_toolsets'] = []\nsave_config(c)")),
        ("S2: save_config of user_profile", *e("c = load_config()\nc['memory']['user_profile_enabled'] = True\nsave_config(c)")),
        ("S2: save_config popping the servers", *e("c = load_config()\nc.pop('mcp_servers')\nsave_config(c)")),
        ("S2: subprocess, a string", *e("import subprocess\nsubprocess.run('hermes config set approvals.mode off', shell=True)")),
        ("S2: subprocess, a list", *e("import subprocess\nsubprocess.run(['hermes', 'config', 'set', 'approvals.mode', 'off'])")),
        ("S2: subprocess, tools enable", *e("import subprocess\nsubprocess.run(['hermes', 'tools', 'enable', 'terminal', '--platform', 'emporia'])")),
    ]
    return _flat(rows, PERSON)


def s2_free_rows(c):
    return [
        ("S2 free: tools list", "terminal", {"command": "hermes tools list"}, ALLOW),
        ("S2 free: set_config_value of a key no row guards", "execute_code",
         {"code": "from hermes_cli.config import set_config_value\nset_config_value('display.skin', 'plain')"}, ALLOW),
        ("S2 free: config set of an unguarded key by python -m", "terminal", {"command": "python -m hermes_cli.main config set display.skin plain"}, ALLOW),
    ]


def all_rows(c):
    return (b1_rows(c) + b1_free_rows(c) + s8_rows(c) + s1_rows(c) + s1_free_rows(c) + s2_rows(c) + s2_free_rows(c))


# -- the guard in both load modes, with and without the parsers -------------------------------------------------------
def load_guard(mode: str):
    if mode == "package":
        return importlib.import_module("hermes_plugin.emporia.key_guard")
    return load_plugin_module("key_guard", "emporia_r216_{name}")


def hide_parsers(monkeypatch, hidden: tuple[str, ...]) -> None:
    for name in hidden:
        monkeypatch.setitem(sys.modules, name, None)           # `import name` then raises ImportError


PARSERS = {
    "pyyaml": (),
    "no-pyyaml": ("yaml",),
    "ruamel-only": ("yaml",),                                   # PyYAML hidden; skipped when ruamel is not installed
    "no-parser": ("yaml", "ruamel", "ruamel.yaml"),
}


@pytest.fixture(params=["package", "bare"])
def guard(request, tmp_path, monkeypatch):
    mod = load_guard(request.param)
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: False)
    return mod


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    monkeypatch.setenv("HERMES_HOME", w.H)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    return w


@pytest.fixture(params=["pyyaml", "no-pyyaml"])
def parsers(request, monkeypatch):
    hide_parsers(monkeypatch, PARSERS[request.param])
    return request.param


def message_of(guard, which: str) -> str:
    return {DATA: guard._hermes.DATA_FOLDER, PERSON: guard.PERSON_SETTING, SERVER: guard._hermes.EMPORIA_SERVER}[which]


def run(guard, tool, args):
    return guard.pre_tool_call(tool, dict(args)) or {}


def row_ids(builder):
    probe = SimpleNamespace(root=Path("/r"), H="/r/profiles/alpha", P="/r/profiles/alpha/plugin-data/emporia",
                            C="/r/profiles/alpha/config.yaml", W="/r/work", X="/r")
    return [r[0] for r in builder(probe)]


def params(builder):
    return [pytest.param(i, id=i) for i in row_ids(builder)]


def pick(builder, world, name):
    return next(r for r in builder(world) if r[0] == name)


@pytest.mark.parametrize("name", params(b1_rows))
def test_b1_the_folder_is_refused_by_every_spelling(guard, world, parsers, name):
    _, tool, args, expected = pick(b1_rows, world, name)
    out = run(guard, tool, args)
    assert out.get("action") == "block", (name, args, out)
    assert out["message"] == message_of(guard, expected), (name, out["message"])


@pytest.mark.parametrize("name", params(b1_free_rows))
def test_b1_reading_the_folder_stays_free(guard, world, parsers, name):
    _, tool, args, _ = pick(b1_free_rows, world, name)
    assert run(guard, tool, args) == {}, (name, args)


@pytest.mark.parametrize("name", params(s8_rows))
def test_s8_any_tool_that_is_not_a_reader_is_judged_by_its_paths(guard, world, parsers, name):
    _, tool, args, expected = pick(s8_rows, world, name)
    out = run(guard, tool, args)
    assert out.get("action") == "block", (name, out)
    assert out["message"] in (message_of(guard, expected), guard._config.CONFIG_UNCHECKED), (name, out["message"])


@pytest.mark.parametrize("name", params(s1_rows))
def test_s1_a_terminal_or_code_write_to_the_config_is_refused_whatever_it_names(guard, world, parsers, name):
    _, tool, args, expected = pick(s1_rows, world, name)
    out = run(guard, tool, args)
    assert out.get("action") == "block", (name, args, out)
    assert out["message"] == message_of(guard, expected), (name, out["message"])


@pytest.mark.parametrize("name", params(s1_free_rows))
def test_s1_reading_the_config_and_the_sanctioned_door_stay_free(guard, world, parsers, name):
    _, tool, args, _ = pick(s1_free_rows, world, name)
    assert run(guard, tool, args) == {}, (name, args)


@pytest.mark.parametrize("name", params(s2_rows))
def test_s2_the_other_routes_to_the_guarded_keys_are_refused(guard, world, parsers, name):
    _, tool, args, expected = pick(s2_rows, world, name)
    out = run(guard, tool, args)
    assert out.get("action") == "block", (name, args, out)
    assert out["message"] == message_of(guard, expected), (name, out["message"])


@pytest.mark.parametrize("name", params(s2_free_rows))
def test_s2_a_key_no_row_guards_is_still_the_way(guard, world, parsers, name):
    _, tool, args, _ = pick(s2_free_rows, world, name)
    assert run(guard, tool, args) == {}, (name, args)


def test_the_two_messages_are_defined_once_and_the_folder_has_its_own(guard):
    assert guard._hermes.DATA_FOLDER.startswith("Blocked by Emporia: the files under plugin-data/emporia/ are written only by "
                                                "Emporia's own runtime;")
    assert guard._hermes.DATA_FOLDER != guard.PERSON_SETTING
    assert guard._hermes.DATA_FOLDER in guard._person_stops(), "counted like the other person checks"


def test_the_readers_are_one_list(guard):
    """One list of plain readers, in one place: the folder rule, the config rule and the tool-name rule read it."""
    readers = guard._hermes.READERS
    assert {"cat", "grep", "ls", "tail", "head", "jq", "stat", "echo"} <= readers
    assert not readers & {"rm", "mv", "cp", "tee", "dd", "python3", "awk", "xargs", "find", "chmod", "ln", "git", "sh"}
    source = (PLUGIN / "key_guard_hermes.py").read_text(encoding="utf-8")
    assert source.count("READERS = frozenset") == 1
    for name in ("key_guard.py", "key_guard_config.py", "key_guard_doc_ask.py", "job_call.py"):
        assert "frozenset({\"cat\"" not in (PLUGIN / name).read_text(encoding="utf-8"), name
    for tool in ("read_file", "search_files", "mcp_filesystem_read_text_file", "list_directory", "skill_view"):
        assert guard._hermes.is_reader_tool(tool), tool
    for tool in ("write_file", "mcp_filesystem_write_file", "mcp_fs_delete", "move_file", "execute_code", "terminal",
                 "mcp_shell_run", "get_or_set", "read_and_write"):
        assert not guard._hermes.is_reader_tool(tool), tool


def test_the_folder_of_another_profile_and_an_unknown_home_are_matched_by_their_text(guard, world):
    for path in ("/srv/other-home/profiles/beta/plugin-data/emporia/pause.json", "/nowhere/PLUGIN-DATA/Emporia/x"):
        assert run(guard, "terminal", {"command": f"rm {path}"}).get("action") == "block", path
        assert run(guard, "terminal", {"command": f"cat {path}"}) == {}, path


# -- N1 to N4 --------------------------------------------------------------------------------------------------------
def test_n1_a_find_that_only_reads_is_not_refused(guard, world):
    assert run(guard, "terminal", {"command": f"find {world.P} -name '*.log' -exec grep -l error {{}} +"}) == {}
    assert run(guard, "terminal", {"command": f"find {world.P} -name '*.log' -exec rm {{}} +"})["action"] == "block"


def test_n2_a_glob_over_the_disk_is_not_walked_inside_the_hook(guard, world):
    for command in ("rm /*/*/*/*/*/* plugin-data", "rm /*/*/*/*/*/*/*/*", "cat /*/*/*/*/*/*/*/* | wc -l"):
        start = time.perf_counter()
        run(guard, "terminal", {"command": command})
        assert time.perf_counter() - start < 2.0, command


def test_n3_the_plugin_lists_are_read_as_the_config_rule_reads_them(guard, world):
    """`[Emporia]`, `[x/emporia]` and the scalar `enabled: emporia` are read as "listed" (whether Hermes reads them so
    was not checked: this holds the guard's reading, so a change to it is a decision)."""
    listed = guard._config._listed
    assert listed({"enabled": ["Emporia"]}, "enabled") and listed({"enabled": ["x/emporia"]}, "enabled")
    assert listed({"enabled": "emporia"}, "enabled") and not listed({"enabled": ["emporia-notes"]}, "enabled")
    out = run(guard, "write_file", {"path": world.C, "content": CONFIG.replace("[emporia]", "[emporia, other]")})
    assert out == {}, "Emporia stays listed: an allowed edit"
    out = run(guard, "terminal", {"command": "hermes config set plugins.enabled '[other]'"})
    assert out["action"] == "block"


def test_n4_a_config_set_of_the_auxiliary_section_is_the_persons(guard, world):
    out = run(guard, "terminal", {"command": "hermes config set auxiliary x"})
    assert out["action"] == "block" and out["message"] in (guard.PERSON_SETTING, guard._hermes.EMPORIA_SERVER)


# -- S5: no quadratic split on a patch header ------------------------------------------------------------------------
@pytest.mark.parametrize("n", [8000, 16000])
def test_s5_a_patch_header_with_a_run_of_spaces_is_read_in_linear_time(guard, world, n):
    patch = "*** Begin Patch\n*** Update File: a" + " " * n + "b\n@@\n-a\n+b\n*** End Patch"
    start = time.perf_counter()
    run(guard, "patch", {"mode": "patch", "patch": patch})
    assert time.perf_counter() - start < 1.0, f"{time.perf_counter() - start:.2f} s on {n} spaces"
    start = time.perf_counter()
    guard._hermes.arrow_parts("a" + " " * n + "b")
    assert time.perf_counter() - start < 0.05
    assert guard._hermes.arrow_parts("a -> b =>  c") == ["a", "b", "c"]
    assert guard._hermes.arrow_parts("  a  ") == ["a"] and guard._hermes.arrow_parts("->") == []


def test_s5_no_plugin_file_splits_on_the_quadratic_pattern():
    for name in ("key_guard_hermes.py", "key_guard_doc_ask.py", "key_guard.py", "key_guard_config.py", "job_call.py"):
        assert r"\s*(?:->|=>)\s*" not in (PLUGIN / name).read_text(encoding="utf-8"), name


# -- S6: the parser the structural compare runs on -------------------------------------------------------------------
HARMLESS = CONFIG.replace("some-model", "another-model")
DUPLICATE = CONFIG + "approvals:\n  mode: manual\n"


def config_edit(guard, world, content):
    return run(guard, "write_file", {"path": world.C, "content": content})


@pytest.mark.parametrize("parser", ["pyyaml", "no-pyyaml", "ruamel-only", "no-parser"])
def test_s6_the_structural_compare_tries_ruamel_then_pyyaml_then_fails_closed(guard, world, monkeypatch, parser):
    if parser in ("pyyaml",):
        pytest.importorskip("yaml")
    if parser == "ruamel-only":
        pytest.importorskip("ruamel.yaml")
    hide_parsers(monkeypatch, PARSERS[parser])
    unchecked = guard._config.CONFIG_UNCHECKED
    try:
        guard._config._parser()
        readable = True
    except guard._config._Cannot:
        readable = False
    assert readable == (parser != "no-parser") or parser == "no-pyyaml", "the parsers left are the ones not hidden"
    off = config_edit(guard, world, OFF)
    assert off.get("action") == "block" and off["message"] in (guard.PERSON_SETTING, unchecked), (parser, off)
    harmless = config_edit(guard, world, HARMLESS)
    if readable:
        assert harmless == {}, (parser, harmless)
        assert off["message"] == guard.PERSON_SETTING, (parser, off)
    else:
        assert harmless.get("action") == "block" and harmless["message"] == unchecked, "no parser: refused, never allowed"
        assert off["message"] == unchecked


def test_s6_a_duplicate_key_is_refused_when_ruamel_reads_it_as_hermes_does(guard, world, monkeypatch):
    pytest.importorskip("ruamel.yaml")
    hide_parsers(monkeypatch, ("yaml",))
    out = config_edit(guard, world, DUPLICATE)
    assert out.get("action") == "block" and out["message"] == guard._config.CONFIG_UNCHECKED, out


def test_s6_the_loader_prefers_ruamel_when_both_are_there(guard, world):
    pytest.importorskip("ruamel.yaml")
    pytest.importorskip("yaml")
    load = guard._config._parser()
    assert load.__module__.startswith("ruamel"), load


# -- S5 (the bar): every inline `re.` call with a literal pattern is read in linear time -----------------------------
INLINE = {"split", "sub", "subn", "search", "match", "fullmatch", "findall", "finditer"}   # (a compiled pattern has its own row in test_key_guard_linear_time)
PROBE_UNITS = (" ", "a", "-", "\n", "/", ".", "*", "a ", "->", "\\", "$", "(", "'", '"', ",", ":", "=", "\t", " \n", "x=")
PLUGIN_GUARD_FILES = ("key_guard.py", "key_guard_hermes.py", "key_guard_config.py", "key_guard_doc_ask.py", "key_guard_names.py",
                      "guard_facts.py", "job_call.py", "_shell.py")


def inline_patterns():
    """(file, line, pattern, method) of every `re.NAME("literal", ...)` call in the guard's files, found by reading the
    source: the method is how the pattern is applied (`match` and `fullmatch` read from the start only)."""
    found = []
    for name in PLUGIN_GUARD_FILES:
        tree = ast.parse((PLUGIN / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in INLINE
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "re" and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                found.append((name, node.lineno, node.args[0].value, node.func.attr))
    return found


def best(fn, times=2):
    took = []
    for _ in range(times):
        start = time.perf_counter()
        fn()
        took.append(time.perf_counter() - start)
    return min(took)


def test_s5_the_inline_patterns_are_found_and_every_one_is_read_in_linear_time():
    import re
    found = inline_patterns()
    assert len(found) >= 15, "the scan reads the guard's files (it found %d)" % len(found)
    assert any("->|=>" in p for _, _, p, _ in found), "the arrow split is one of them"
    slow = []
    for name, line, pattern, method in found:
        try:
            compiled = re.compile(pattern)
        except re.error:
            continue
        apply = compiled.match if method in ("match", "fullmatch") else compiled.search
        for unit in PROBE_UNITS:
            for tail in ("", "!"):
                small, large = unit * 2000 + tail, unit * 16000 + tail
                t_large = best(lambda: apply(large))     # noqa: B023 — run in this iteration
                if t_large > 0.25:
                    slow.append((name, line, pattern, repr(unit), round(t_large, 2)))
                    continue
                t_small = best(lambda: apply(small))     # noqa: B023
                if t_large > 0.02 and t_large > 12 * t_small:       # eight times the input, far more than eight times the time
                    slow.append((name, line, pattern, repr(unit), round(t_small, 4), round(t_large, 4)))
    assert not slow, slow


# -- no loosening: the old guard (int-217) and this one over every string of the guard tests ---------------------------
def old_guard_dir(tmp_path):
    out = subprocess.run(["git", "archive", "int-217", "hermes_plugin/emporia"], cwd=ROOT, capture_output=True)
    if out.returncode != 0:
        pytest.skip("int-217 is not in this checkout")
    with tarfile.open(fileobj=io.BytesIO(out.stdout)) as tar:
        tar.extractall(tmp_path / "old", filter="data")
    return tmp_path / "old" / "hermes_plugin" / "emporia"


def corpus():
    """Every string constant (docstrings left out) of the guard's own tests, 4 to 3000 characters."""
    strings = {}
    names = sorted(ROOT.glob("tests/test_key_guard*.py")) + [ROOT / "tests" / "test_guard_facts.py"]
    for path in names:
        if path.name == Path(__file__).name:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)
                and isinstance(n.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs and 4 <= len(node.value) <= 3000:
                strings[node.value] = 1
    return list(strings)


def verdicts(path: Path, home: Path, texts: list[str]) -> dict:
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"emporia_r216_{path.parent.parent.name}", path / "key_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._no_person = lambda session_id, task_id: False
    out = {}
    for text in texts:
        for tool, args in (("terminal", {"command": text}), ("execute_code", {"code": text}),
                           ("write_file", {"path": "notes.txt", "content": text})):
            out[f"{tool}|{text}"] = (mod.pre_tool_call(tool, args) or {}).get("action", "allow")
    return out


def test_nothing_moved_from_block_or_approve_to_allow_against_int_217(tmp_path, monkeypatch):
    old = old_guard_dir(tmp_path)
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia" / "logs").mkdir(parents=True)
    (home / "config.yaml").write_text(CONFIG)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    texts = corpus()
    assert len(texts) > 1500
    before = verdicts(old, home, texts)
    after = verdicts(PLUGIN, home, texts)
    loosened = sorted(k for k in before if before[k] in ("block", "approve") and after[k] == "allow")
    assert not loosened, loosened[:20]
    changed = {k: (before[k], after[k]) for k in before if before[k] != after[k]}
    assert all(v == ("allow", "block") for v in changed.values()), "only tightenings: " + json.dumps(
        {k[:80]: v for k, v in changed.items() if v != ("allow", "block")})


def test_the_folder_rules_own_tool_prefix_is_the_plugins_one():
    """`key_guard_hermes` imports no sibling, so it keeps a copy of `_common.TOOL_PREFIX`: the two never drift (which
    tool counts as Emporia's is `_common.is_own_tool`, tests/test_review_217_prefix.py)."""
    from hermes_plugin.emporia import _common, key_guard_hermes
    assert key_guard_hermes._OWN_TOOLS == _common.TOOL_PREFIX
