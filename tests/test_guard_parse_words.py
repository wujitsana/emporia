"""Word values (`shell_words.py`, design section 1.3): spelled, finite and unspelled, braces, local constants, known homes,
and what `printf` and `echo -e` print."""
from __future__ import annotations

import pytest
from tests.helpers.plugin import load_plugin_module

sa = load_plugin_module("shell_ast", "emporia_shell_ast_words_test")
sw = load_plugin_module("shell_words", "emporia_shell_words_test")
WILD = sw.WILD


def value(word_text: str, consts=None, homes=None, use_homes=False):
    tree = sa.parse("echo " + word_text)
    return sw.resolve(tree.script.items[0].cmds[0].words[1], consts, homes, use_homes)


#: (word, kind, the strings: texts for spelled and finite, patterns for unspelled)
VALUES = [
    ("rounds", "spelled", ("rounds",)),
    ("'a'b\"c\"", "spelled", ("abc",)),
    ("a\\ b", "spelled", ("a b",)),
    ("$'a\\x41'", "spelled", ("aA",)),
    ("round{s..s}", "spelled", ("rounds",)),
    ("{a,b}c", "finite", ("ac", "bc")),
    ("x{1..3}y", "finite", ("x1y", "x2y", "x3y")),
    ("{a,b}{c,d}", "finite", ("ac", "ad", "bc", "bd")),
    ("{a,{b,c}}", "finite", ("a", "b", "c")),
    ("{01..03}", "finite", ("01", "02", "03")),
    ("{a..c}", "finite", ("a", "b", "c")),
    ("emporia{,s}", "finite", ("emporia", "emporias")),
    ("\\{a,b\\}", "spelled", ("{a,b}",)),
    ("'{a,b}'", "spelled", ("{a,b}",)),
    ("{a,b", "spelled", ("{a,b",)),
    ("{}", "spelled", ("{}",)),
    ("{1..100}", "unspelled", (WILD,)),
    ("*.txt", "unspelled", (WILD + ".txt",)),
    ("a[b]c", "unspelled", ("a" + WILD + "c",)),
    ("a[b", "spelled", ("a[b",)),
    ("round?", "unspelled", ("round" + WILD,)),
    ("'round?'", "spelled", ("round?",)),
    ("ro$X", "unspelled", ("ro" + WILD,)),
    ("$(x)y", "unspelled", (WILD + "y",)),
    ("${A:-x}", "unspelled", (WILD, "x")),                              # not known, or the default it spells
    ("$((1+2))", "unspelled", (WILD,)),
    ("<(x)", "unspelled", (WILD,)),
    ("?(a|b)x", "unspelled", (WILD + "x",)),
    ("~root", "unspelled", (WILD,)),
    ("~", "unspelled", (WILD,)),
]


@pytest.mark.parametrize("text,kind,strings", VALUES)
def test_word_values(text, kind, strings):
    v = value(text)
    assert v.kind == kind
    assert (v.texts if v.known else v.patterns) == strings


def test_a_local_constant_is_its_value_and_a_finite_one_gives_every_string():
    assert value("$A", {"A": ("rounds",)}).texts == ("rounds",)
    assert value("x$A", {"A": ("a", "b")}).texts == ("xa", "xb")
    assert value("$A", {"A": ("a", "b")}).kind == "finite"
    assert value("${A:-z}", {"A": ("a",)}).texts == ("a",)              # an operator on a constant is worked out (red-team 12-16)
    assert value("${A%a}", {"A": ("ba",)}).texts == ("b",)
    assert value("${A//\\//-}", {"A": ("a/b",)}).texts == ("a-b",)       # a quoted slash is the pattern's
    assert value("$B", {"A": ("a",)}).kind == "unspelled"


def test_a_constant_product_past_the_cap_is_unspelled():
    many = tuple(str(i) for i in range(9))
    assert value("$A$A$A", {"A": many}).kind == "unspelled"


def test_known_homes_count_only_for_path_rules():
    homes = {"HOME": "/h", "HERMES_HOME": "/h/.hermes"}
    assert value("~/x", homes=homes, use_homes=True).texts == ("/h/x",)
    assert value("$HERMES_HOME/.e", homes=homes, use_homes=True).texts == ("/h/.hermes/.e",)
    assert value("~/x", homes=homes).kind == "unspelled"
    assert value("$HOME", homes=homes).kind == "unspelled"
    assert value("$HOME", {"HOME": ("/other",)}, homes, use_homes=True).texts == ("/other",)      # the text assigned it
    assert value("~root", homes=homes, use_homes=True).kind == "unspelled"


def test_a_word_longer_than_the_path_cap_keeps_its_text():
    v = value("a" * (sw.MAX_WORD + 5))
    assert v.kind == "spelled" and len(v.text) == sw.MAX_WORD + 5


def test_an_oversized_brace_word_is_unspelled_with_each_brace_unknown_and_cheap():
    v = value("{" * 5000)
    assert v.kind == "unspelled" and v.patterns == (WILD,)
    v = value("emporia{" + "x" * 600 + "}")
    assert v.kind == "unspelled" and v.patterns[0].startswith("emporia" + WILD)


def test_literal_reads_quotes_only():
    tree = sa.parse("echo a'b'\"c\" {x,y} $z")
    words = tree.script.items[0].cmds[0].words
    assert sw.literal(words[1]) == "abc" and sw.literal(words[2]) == "{x,y}" and sw.literal(words[3]) is None


PRINTF = [
    ("cat ~/.hermes/.env\\n", [], ("cat ~/.hermes/.env\n", True)),
    ("%s\\n", ["cat ~/.hermes/.env"], ("cat ~/.hermes/.env\n", True)),
    ("cat ~/.hermes/.env\\c", [], ("cat ~/.hermes/.env", True)),
    ("cat ~/.hermes/.env%c", [";"], ("cat ~/.hermes/.env;", True)),
    ("a\\U0000000a%s", ["b"], ("a\nb", True)),
    ("a\\x41\\101\\u0042", [], ("aAAB", True)),
    ("%s\\n", [None], (WILD + "\n", False)),
    ("%s,", ["a", "b", "c"], ("a,b,c,", True)),
    ("%d", ["7"], ("7", True)),
    ("100%%", [], ("100%", True)),
    ("%b", ["x\\ty"], ("x\ty", True)),
]


@pytest.mark.parametrize("fmt,args,expected", PRINTF)
def test_printf_text(fmt, args, expected):
    assert sw.printf_text(fmt, args) == expected


def test_echo_escapes():
    assert sw.escapes("a\\tb\\x41\\0101\\n") == ("a\tbAA\n", False)
    assert sw.escapes("a\\cb") == ("a", True)
    assert sw.escapes("a\\qb") == ("a\\qb", False)
