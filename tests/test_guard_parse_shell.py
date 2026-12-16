"""The shell parser (`shell_ast.py`): the grammar of the design's section 1.2 as a table of text and tree, what it does with
what it cannot read, the bounds, and linear time. A test of grammar, not of the guard: its strings are fragments of shell,
so the file is named `test_guard_parse_*` and the corpus harvest (`tests/test_key_guard*.py`) does not read them as commands."""
from __future__ import annotations

import random
import gc
import time

import pytest
from tests.helpers import shell_show
from tests.helpers.plugin import PLUGIN, load_plugin_module

sa = load_plugin_module("shell_ast", "emporia_shell_ast_test")

#: (text, the tree as `shell_show.show` writes it): `<...>` a simple command (`A:` an assignment, `R` a redirect with its
#: here-document), `kind:name[words|bodies]` a compound command, `S(...)` a substitution, `'...'` quoted text, `X...` an
#: extended glob group, `O:reason` an opaque part, and the flags of the read at the end.
GRAMMAR = [
    ('ls -l /tmp', '<ls -l /tmp>'),
    ('a; b && c || d &', '<a>; <b>&& <c>|| <d>&'),
    ('a | b |& c', '<a> | <b> | <c>'),
    ('! a', '!<a>'),
    ('A=1 B=2 cmd x', '<A:A=1 A:B=2 cmd x>'),
    ('A+=x B[1]=y', '<A:A+=x A:B[1]=y>'),
    ('arr=(a "b c" $d)', "<A:arr=R[a 'b c' $d]>"),
    ('echo "a b" \'c d\' e\\ f', "<echo 'a b' 'c d' e' 'f>"),
    ('echo $\'a\\tb\' $"x"', "<echo 'a\tb' 'x'>"),
    ('echo $HOME ${HOME} ${X:-dflt} ${#X} ${!X}', '<echo $HOME $HOME $X{:-dflt} $X{O:flag} $X{O:indirect}>'),
    ('echo $(date) `date` "$(a "$(b)")"', '<echo S(<date>) S(<date>) S(<a S(<b>)>)>'),
    ('echo $((1+2)) $(( $(x) + 1 ))', "<echo A() A(' 'S(<x>)' + 1 ')>"),
    ('echo $( (a; b) )', '<echo S(subshell[|<a>; <b>])>'),
    ('diff <(a) >(b)', '<diff P<(<a>) P>(<b>)>'),
    ('cmd >f 2>&1 <in >>g 2>>h &>i >|j', '<cmd R>f R2>&1 R<in R>>g R2>>h R&>i R>|j>'),
    ('cmd <<EOF\nx $A $(b)\nEOF', "<cmd R<<EOF<<'x $A $(b)'>"),
    ("cmd <<-'EOF' | b\n\tbody\n\tEOF", "<cmd R<<-'EOF'<<'\\tbody'> | <b>"),
    ('cmd <<< "str $A"', "<cmd R<<<'str '$A>"),
    ('cmd 3>&- {fd}>f', '<cmd R3>&- R{fd}>f>'),
    ('(a; b) > f', 'subshell[|<a>; <b>] R>f'),
    ('{ a; b; } 2>&1', 'group[|<a>; <b>;] R2>&1'),
    ('if a; then b; elif c; then d; else e; fi', 'if[|<a>;;<b>;;<c>;;<d>;;<e>;]'),
    ('while a; do b; done < f', 'while[|<a>;;<b>;] R<f'),
    ('until a; do b; done', 'until[|<a>;;<b>;]'),
    ('for i in 1 2 3; do b; done', 'for:i[1,2,3|<b>;]'),
    ('for ((i=0;i<3;i++)); do b; done', "cfor['i=0;i<3;i++'|<b>;]"),
    ('select x in a b; do c; done', 'select:x[a,b|<c>;]'),
    ('case $x in a|b) c;; (d) e;; *) f ;; esac', 'case[$x,a,b,d,*|<c>;;;<e>;;;<f>;;]'),
    ('[[ -f $x && $y == b* ]] && c', 'dbl[-f,$x,$y,==,b*|]&& <c>'),
    ('((x = 1 + 2))', "arith['x = 1 + 2'|]"),
    ('f() { a; }', 'funcdef:f[|group[|<a>;]]'),
    ('function g { a; }', 'funcdef:g[|group[|<a>;]]'),
    ('function h() { a; }', 'funcdef:h[|group[|<a>;]]'),
    ('coproc a', 'coproc[|<a>]'),
    ('time a | b', '<a> | <b>'),
    ('a # comment\nb', '<a> <b>'),
    ('echo a#b', '<echo a#b>'),
    ('echo a\\\nb', '<echo ab>'),
    ('echo ?(a|b) +(c) !(d) @(e) *(f)', '<echo ?X(a|b) +X(c) !X(d) @X(e) *X(f)>'),
    ('echo ~ ~/x {a,b}c [ab]* *.txt', '<echo ~ ~/x {a,b}c [ab]* *.txt>'),
    ('a & b', '<a>& <b>'),
    ('echo "unclosed', "<echo 'unclosed'O:unclosed> ['unclosed']"),
    ("echo 'unclosed", "<echo O:unclosed> ['unclosed']"),
    ('echo $(unclosed', "<echo S(<unclosed>)> ['unclosed']"),
    ('echo ${unclosed', "<echo $unclosed> ['unclosed']"),
    ('cat <<EOF\nnever closed', "<cat R<<EOF<<'never closed'!> ['unclosed']"),
    ('echo `unclosed', "<echo S(<unclosed>)> ['unclosed']"),
    ('echo ) ; fi\n', '<echo>'),
]


@pytest.mark.parametrize("text,shown", GRAMMAR)
def test_the_grammar_table(text, shown):
    assert shell_show.show(sa.parse(text)) == shown


def test_a_comment_runs_as_a_statement_only_in_a_live_shell():
    plain = shell_show.show(sa.parse("ls # emporia rounds on"))
    live = shell_show.show(sa.parse("ls # emporia rounds on", comments_run=True))
    assert plain == "<ls>"
    assert live == "<ls> comment[|<emporia rounds on>]"


def test_a_here_document_is_read_at_the_line_end_even_inside_a_pipeline_and_a_substitution():
    tree = sa.parse("x=$(cat <<EOF\nhi $A\nEOF\n) ; cat <<A <<B\none\nA\ntwo\nB\necho after")
    shown = shell_show.show(tree)
    assert "<<'hi $A'" in shown and "<<'one'" in shown and "<<'two'" in shown and shown.endswith("<echo after>")
    assert not tree.flags


def test_a_quoted_here_document_is_not_expanded_and_a_plain_one_is():
    quoted = sa.parse("cat <<'EOF'\n$(emporia x)\nEOF")
    plain = sa.parse("cat <<EOF\n$(emporia x)\nEOF")
    here_q = quoted.script.items[0].cmds[0].redirs[0].here
    here_p = plain.script.items[0].cmds[0].redirs[0].here
    assert here_q.quoted and here_q.parts is None
    assert not here_p.quoted and any(part[0] == "S" for part in here_p.parts)


def test_a_here_document_tag_that_never_comes_takes_the_rest_and_is_flagged():
    tree = sa.parse("cat <<EOF\nemporia rounds on\n")
    here = tree.script.items[0].cmds[0].redirs[0].here
    assert not here.closed and here.body == "emporia rounds on" and "unclosed" in tree.flags


@pytest.mark.parametrize("text", ["echo \"a", "echo 'a", "echo $(a", "echo ${a", "echo `a", "echo $((1", "echo <(a", "a=(b", "echo ?(a",
                                  "f() { a", "if a; then b", "case a in b) c", "[[ a", "for a in b; do c", "echo $'a"])
def test_a_construct_the_text_never_closes_is_flagged_not_guessed(text):
    assert "unclosed" in sa.parse(text).flags


def test_the_words_of_an_unclosed_quote_are_one_opaque_part_to_the_end():
    tree = sa.parse("echo 'a ; emporia rounds on")
    cmd = tree.script.items[0].cmds[0]
    assert len(tree.script.items) == 1 and cmd.words[1].parts == [("O", "unclosed")]


def test_nesting_past_the_depth_cap_is_flagged_and_does_not_raise():
    for text in ("$(" * 200 + "a" + ")" * 200, "( " * 300 + "a" + " )" * 300, "{ " * 200 + "a;" + " }" * 200, "${a:-" * 200 + "}" * 200,
                 "if a; then " * 100 + "b" + "; fi" * 100):
        assert "depth" in sa.parse(text).flags


def test_a_text_past_the_size_cap_is_flagged_and_read_no_further():
    tree = sa.parse("a; " * (sa.MAX_TEXT // 3 + 10))
    assert "text" in tree.flags and not tree.script.items


def test_a_string_read_again_too_deep_is_flagged():
    assert "nested" in sa.parse("a", depth=sa.MAX_NESTED + 1).flags


def test_the_budget_of_a_call_is_shared_by_every_text_read():
    budget = sa.Budget()
    budget.chars = sa.MAX_TOTAL - 10
    tree = sa.parse("echo " + "x" * 50, budget)
    assert "total" in tree.flags


def test_the_words_of_one_text_are_capped():
    tree = sa.parse("a " * (sa.MAX_WORDS + 100))
    assert "words" in tree.flags


def test_a_parse_error_never_raises_over_random_text():
    rng = random.Random(7)
    alphabet = list("ab $(){}[]<>|&;\\\n\t'\"#!*?~=,.") + ["$(", "${", "<<", "<(", "((", "))", "fi", "done", "esac", "then", "EOF\n", "\x60"]
    for _ in range(400):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 120)))
        tree = sa.parse(text)
        assert isinstance(tree.flags, set)
        sa.parse(text, comments_run=True)


def test_a_stray_closer_is_skipped_as_a_word_not_read_as_one_letter():
    assert shell_show.show(sa.parse("done; fi; echo a")) == "<echo a>"


def test_the_source_holds_no_backquote_and_no_command_substitution_opener():
    source = (PLUGIN / "shell_ast.py").read_text(encoding="utf-8") + (PLUGIN / "shell_words.py").read_text(encoding="utf-8")
    assert chr(96) not in source and "$" + "(" not in source


def test_posix_split_is_shlex():
    assert sa.posix_split("a 'b c' d") == ["a", "b c", "d"]
    with pytest.raises(ValueError):
        sa.posix_split("a 'b")


# -- linear time (the method of test_key_guard_linear_time: the input doubles, the time at most doubles, plus noise) -------
def _best(fn, times=3):
    """The best of a few runs, with the collector paused (a long suite's heap made a gen-2 pass land in one size and fail it)."""
    took = []
    was = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        for _ in range(times):
            start = time.perf_counter()
            fn()
            took.append(time.perf_counter() - start)
    finally:
        if was:
            gc.enable()
    return min(took)


SHAPES = {
    "statements": lambda n: "echo emporia a; " * (n // 16),
    "the cli word repeated": lambda n: "x emporia a emporia a " * (n // 22),
    "substitutions in quotes": lambda n: 'echo "' + "$(echo a) " * (n // 11) + '"',
    "unclosed substitutions": lambda n: "$(echo " * (n // 7),
    "double parentheses": lambda n: "$((" * (n // 3),
    "backquotes": lambda n: "a " + chr(96) + "a " * (n // 4),
    "extended globs": lambda n: "a*(" * (n // 3),
    "here-documents": lambda n: "cat <<A <<B <<C\n" + "x\n" * (n // 2),
    "blanks": lambda n: "echo hermes" + " " * n + "x",
    "braces": lambda n: "echo {a,b}" * (n // 10),
    "quotes and escapes": lambda n: "echo 'a' \"b\" c\\d " * (n // 18),
    "dollars": lambda n: "$" * n,
    "functions": lambda n: "f() { a; }; " * (n // 12),
}


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_the_parser_reads_in_linear_time(name):
    make = SHAPES[name]
    sizes = (25_000, 50_000, 100_000)
    took = [_best(lambda n=n: sa.parse(make(n))) for n in sizes]
    assert took[2] < 1.0, took
    for small, large in zip(took, took[1:], strict=False):
        assert large < 2.8 * small + 0.05, (name, took)
