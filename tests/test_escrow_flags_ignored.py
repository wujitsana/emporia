"""--escrow / --no-escrow were options of `setup relay` and `relay` in 2.1.2. Scripts written for it still pass
them: they parse, say once on stderr that they do nothing, and change nothing else."""
import pytest

from emporia.cli.parser import build_parser

COMMANDS = [["setup", "relay"], ["relay", "host", "--domain", "x.example"], ["relay", "modules", "list"]]
FLAGS = ["--escrow", "--no-escrow"]


def _ns(argv):
    return {k: v for k, v in vars(build_parser().parse_args(argv)).items() if k != "_escrow_ignored"}


@pytest.mark.parametrize("flag", FLAGS)
@pytest.mark.parametrize("command", COMMANDS)
def test_the_removed_escrow_flags_parse_and_do_nothing(command, flag, capsys):
    plain = _ns(command)
    capsys.readouterr()
    assert _ns([*command, flag]) == plain
    err = capsys.readouterr().err
    assert err.count("escrow was removed") == 1
    assert "enable" not in err.lower()


def test_both_flags_together_still_give_one_notice(capsys):
    _ns(["relay", "host", "--escrow", "--no-escrow", "--domain", "x.example"])
    assert capsys.readouterr().err.count("escrow was removed") == 1


def test_the_flags_stay_out_of_help(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["setup", "relay", "--help"])
    assert "escrow" not in capsys.readouterr().out
