"""`--json` prints one error envelope on stdout even when the command dies.

A crapkit error prints `{"error": {"kind", "message"}, "exit": N, "schema": 2,
"status": "error"}` on stdout; `exit` sits at the top level and never inside
`error`. The stderr line and the exit code are unchanged, and without `--json`
stdout stays empty.
"""
import json

from cli_inproc_repo import repo, seed_artifacts, template_repo  # noqa: F401

from crapkit.cli import main


def run(argv: list[str], repo, capsys) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_a_tool_error_under_json_is_one_object_on_stdout(repo, capsys):
    """Every lane failing is the platform engineer's case: nothing was scored,
    and the comment renderer still gets the sentence that names the fix."""
    code, out, err = run(["coverage", "--reuse-artifacts", "--json"], repo, capsys)

    assert code == 5
    assert "crapkit: every lane failed (2 of 2)" in err, err
    payload = json.loads(out)
    assert payload == {"error": {"kind": "tool",
                                 "message": "every lane failed (2 of 2); the errors are above"},
                       "exit": 5, "schema": 2, "status": "error"}


def test_the_error_kind_names_the_class_behind_the_exit_code(repo, capsys):
    """exit 1 is a state the store lacks; exit 3 a configuration refusal."""
    code, out, _ = run(["rescore", "src/app.ts", "--json"], repo, capsys)
    doc = json.loads(out)
    assert (code, doc["schema"], doc["status"], doc["exit"], doc["error"]["kind"]) == (
        1, 2, "error", 1, "state")
    assert "exit" not in doc["error"]
    assert doc["error"]["message"].startswith("no snapshot in ")

    code, out, _ = run(["coverage", "--lane", "nope", "--json"], repo, capsys)
    doc = json.loads(out)
    assert (code, doc["schema"], doc["status"], doc["exit"], doc["error"]["kind"]) == (
        3, 2, "error", 3, "config")
    assert "exit" not in doc["error"]
    assert doc["error"]["message"] == "no lane named 'nope'"


def test_without_json_a_refusal_leaves_stdout_empty(repo, capsys):
    code, out, err = run(["coverage", "--reuse-artifacts"], repo, capsys)

    assert code == 5
    assert out == "", out
    assert "every lane failed" in err
