"""`shell_read.py` is the one reader of shell text for the key guard family (design 2.1.4, slice S2).

* End state: no other guard module cuts shell text itself: none imports `shlex`, and the readers (`lex`, the statement
  splitter, the lead table, the words of a statement, the spellings) are defined only there.
* The tree: the parts of a word add up to its source; where every part is known, their values add up to what the
  lexer says the word is; statements and redirects hold the lexer's words in order; here-document bodies, command
  substitutions and open quotes are marked.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from tests.helpers import guard_corpus as gc
from tests.helpers.plugin import PLUGIN, load_plugin_module

sr = load_plugin_module("shell_read", "emporia_shell_read_test")
#: The plugin files that judge or carry a tool call (the setup, notice and slash-command code runs Emporia's own CLI).
GUARD_FILES = ("key_guard.py", "key_guard_config.py", "key_guard_doc_ask.py", "key_guard_hermes.py", "key_guard_inline.py", "key_guard_named.py", "key_guard_names.py",
               "key_guard_shape.py", "guard_facts.py", "job_call.py", "relay_turn.py", "desktop_guard.py", "money_guard.py",
               "turn_cap.py", "session_facts.py", "_shell.py", "verdict.py", "_common.py")
#: What only `shell_read` defines.
READERS = {"lex", "_lex", "readings", "_readings", "split_statements", "join_literals", "command_statements", "words", "_tokens",
           "split_words", "_split_words", "unquoted", "spellings", "_spellings", "path_spellings", "_path_spellings", "Lead",
           "parse", "scripts", "word_parts"}


def reader_violations(folder: Path) -> list[str]:
    found = []
    for name in GUARD_FILES:
        path = folder / name
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name == "shlex" for a in node.names) or isinstance(node, ast.ImportFrom) and node.module == "shlex":
                found.append(f"{name}:{node.lineno} imports shlex")
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in READERS and node in tree.body:
                found.append(f"{name}:{node.lineno} defines {node.name}")
    return found


def test_no_guard_module_but_shell_read_cuts_shell_text():
    assert reader_violations(PLUGIN) == []


def test_the_scan_finds_a_second_reader_when_there_is_one(tmp_path):
    """Seen red: a planted file that imports shlex and one that defines a lexer are both found."""
    (tmp_path / "key_guard.py").write_text("import shlex\n\ndef _lex(text):\n    return shlex.split(text)\n", encoding="utf-8")
    assert reader_violations(tmp_path) == ["key_guard.py:1 imports shlex", "key_guard.py:3 defines _lex"]


# -- the tree ---------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def texts() -> list[str]:
    seen: dict[str, int] = {}
    for t in gc.all_templates():
        for v in t["args"].values():
            for each in (v if isinstance(v, list) else [v]):
                if isinstance(each, str) and len(each) < 20000:
                    seen[gc.fill(each, "/R")] = 1
    return list(seen)


def test_the_parts_of_a_word_tile_its_source_and_their_values_are_what_the_lexer_reads(texts):
    words = known = 0
    for text in texts:
        loose = "shopt" in text
        for script in sr.scripts(text):
            for w in script.words():
                src = text[w.start:w.end]
                parts = sr.word_parts(src, loose)
                assert "".join(p.text for p in parts) == src, (text, src)
                words += 1
                if all(p.kind in sr.KNOWN and p.value is not None for p in parts):
                    known += 1
                    assert "".join(p.value for p in parts) == w.value, (text, src)
    assert words > 100000 and known > 100000


def test_statements_hold_the_lexers_words_in_order(texts):
    for text in texts:
        for script in sr.scripts(text):
            from_tree = [w for stmt in script.statements for w in stmt.each_word()]
            assert from_tree == list(script.words()), text
            ends = [s.end for s in script.statements]
            assert all(e in sr.SEPARATORS for e in ends[:-1]), (text, ends)


def parts_of(text: str) -> list[tuple[str, str]]:
    return [(p.kind, p.text) for p in sr.word_parts(text)]


def test_a_word_says_where_each_piece_of_it_comes_from():
    assert parts_of("a'b'$HOME") == [("LIT", "a"), ("SQ", "'b'"), ("VAR", "$HOME")]
    assert parts_of('x"y z"${HERMES_HOME:?}/k') == [("LIT", "x"), ("DQ", '"y z"'), ("PARAM", "${HERMES_HOME:?}"), ("LIT", "/k")]
    assert parts_of("$'\\x62ackup'") == [("ANSI", "$'\\x62ackup'")]
    assert parts_of("~/.h*/[ab]?") == [("TILDE", "~"), ("LIT", "/.h"), ("GLOB", "*"), ("LIT", "/"), ("GLOB", "[ab]"), ("GLOB", "?")]
    assert parts_of("+(cron)x{a,b}") == [("EXTGLOB", "+(cron)"), ("LIT", "x"), ("BRACE", "{a,b}")]
    assert "".join(p.value for p in sr.word_parts("b\\ackup")) == "backup"
    assert sr.word_parts("'open")[0].open and sr.word_parts('"open')[0].open


def test_a_redirect_a_here_document_and_the_opaque_flag():
    script = sr.parse("cat <<EOF > out.txt\nsecret a'b\nEOF\nls")
    first = script.statements[0]
    assert [r.op for r in first.redirects] == ["<<", ">"] and first.redirects[0].target.value == "EOF"
    assert first.redirects[0].body == "secret a'b" and first.redirects[0].body_live is True
    assert script.opaque
    assert sr.parse("cat <<'EOF'\nx\nEOF").statements[0].redirects[0].body_live is False
    plain = sr.parse("ls -la /tmp 2>&1 | grep x; echo done")
    assert not plain.opaque and [s.end for s in plain.statements] == ["|", ";", ""]
    assert plain.statements[0].redirects[0].fd == "2"
    for text in ("echo $(id)", "echo `id`", "cat <(ls)", "echo 'open", 'echo "open', "echo a\\"):
        assert sr.parse(text).opaque, text


def test_the_two_readings_of_an_extended_glob_group_are_both_trees():
    first, second = sr.scripts("ls +(a|b) ; echo ok")
    assert [w.value for w in first.statements[0].words] == ["ls", "*"]
    assert any(s.end == "(" for s in second.statements)
