"""`crapkit step-coverage --help` says what the command writes, what it reads
and what each exit means. The suite's colour and COLUMNS fixture
(tests/conftest.py) fixes the width the help wraps at; the phrases are read
with every run of whitespace as one space."""
import pytest

from crapkit.cli import main


def _help(capsys) -> str:
    with pytest.raises(SystemExit) as stop:
        main(["step-coverage", "--help"])
    assert stop.value.code == 0
    return " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("phrase", [
    "advisory, writes no run",
    "[crapkit.step_coverage]",
    "Exit 0 answered;",
    "1 a scope's runner exited nonzero",
    "3 an input refusal;",
    "5 the template exited 0 and wrote no artifact",
    "--json",
    "--last",
    "--deadline SECONDS",
    "else 300",
    "FILE a changed file to measure (repo-relative; without --repo, read from the working directory)",
])
def test_the_help_names_the_mode_the_table_the_exits_and_where_file_is_read(capsys, phrase):
    assert phrase in _help(capsys)


def test_the_help_is_ascii(capsys):
    assert _help(capsys).isascii()


def test_the_command_list_names_step_coverage_as_advisory(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])

    listed = " ".join(capsys.readouterr().out.split())
    assert "step-coverage advisory, writes no run:" in listed
