"""`rescore --coverage PATH` scores the named files on a coverage artifact the caller measured.

Plain `rescore` overlays the latest run's coverage, which holds nothing for a
function the branch added, so its `--gate` reads ccn alone, and a new ccn-5
function with an untested branch fails first at `verify`, after the full
coverage run. A run of part of the suite covers no more than the lane's whole
suite, so the CRAP scored on its artifact is at or above the CRAP verify
computes: under `--coverage`, `--gate` holds that CRAP to the ceiling, as
verify does, with the hook's selection and the hook's pardon.
"""
import json

import pytest
from cli_inproc_repo import commit_all, git, istanbul, repo, template_repo  # noqa: F401
from helpers.agent_fields import json_type_ok, printed

from crapkit.agent_fields import FIELDS
from crapkit.cli import main
from crapkit.cli._shared import _load_repo_config
from crapkit.cli.scoring import (_gate_breaches, _gate_changes, _rescore_analyze, _rescore_on_artifact,
                                 gate_exit)
from crapkit.config import Config, Scope
from crapkit.gate import judge
from crapkit.keys import MarkIndex
from crapkit.ratchet import RatchetEntry
from crapkit.score import ScoredRow

# ccn 5, one under the ceiling of 6: the ccn-only gate passes it at any coverage.
FORKED = """
export function forked(n: number): number {
  if (n > 1) { n = n + 1; }
  if (n > 2) { n = n + 1; }
  if (n > 3) { n = n + 1; }
  if (n > 4) { n = n + 1; }
  return n;
}
"""
HEAD_LINE = "export function forked(n: number): number {"


def add_forked(repo, covered: int) -> None:
    """Append `forked` to the working tree, and write the scoped artifact a
    caller's own run would: `covered` of its two branch arms walked."""
    path = repo / "src" / "app.ts"
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(FORKED)
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index(HEAD_LINE) + 1
    istanbul(repo, "scoped.json", "src/app.ts", {"forked": (start, len(lines), covered)})


def run(argv: list[str], repo, capsys) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def gate_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if "GATE" in line]


# --- the join, at its seam ------------------------------------------------------

def test_the_artifact_is_read_by_the_lane_parser_and_joined_by_span(repo):
    root = repo.resolve()
    add_forked(root, covered=1)
    cfg = _load_repo_config(root)
    rows, flat, _, _ = _rescore_analyze(root, cfg, ["src/app.ts"])

    scored = {r.long_name.split("(")[0].strip(): r
              for r in _rescore_on_artifact(root, cfg, rows, flat, root / "scoped.json")}

    forked = scored["forked"]
    assert (forked.ccn, forked.flag, forked.cov) == (5, "measured", 0.5)
    assert forked.crap == pytest.approx(8.125)
    assert (scored["dispatch"].cov, scored["dispatch"].flag) == (0.0, "untested"), \
        "a function the artifact never names reads uncovered"


# --- the gate on a known CRAP -----------------------------------------------------

CFG = Config(target=6, scopes=(Scope("src", ("src",), ("typescript",)),))


def row(name: str, ccn: int, cov: float, crap: float, start: int = 10) -> ScoredRow:
    return ScoredRow("src", "src/a.ts", name, start, start + 5, ccn, ccn, ccn,
                     12, 2, 1, cov, "measured", crap, "add-tests")


def gated(rows: list, measured: bool, marks=()):
    """The gate module's findings on `rows`, every file taken whole."""
    changes = _gate_changes(rows, {}, {r.path for r in rows}, {}, measured)
    return judge(changes, CFG.ceiling_of, lambda: MarkIndex(marks))


def test_on_a_measured_crap_the_gate_flags_a_function_the_ccn_only_gate_passes():
    rows = [row("forked( n )", 5, 0.5, 8.125), row("tidy( n )", 6, 1.0, 6.0, start=40)]

    assert gate_exit(gated(rows, measured=False)) == 0, "ccn alone passes both"
    measured = gated(rows, measured=True)

    assert [b.function.long_name for b in measured.over_ceiling] == ["forked( n )"]
    assert gate_exit(measured) == 6


@pytest.mark.parametrize("mark, kind", [(8.125, "pardoned"), (9.0, "pardoned"),
                                        (8.0, "marked_rise")])
def test_a_mark_pardons_a_measured_function_only_while_its_crap_sits_at_or_under_it(mark, kind):
    rows = [row("forked( n )", 5, 0.5, 8.125)]

    result = gated(rows, measured=True, marks=[RatchetEntry("src/a.ts", "forked( n )", mark)])

    assert [b.function.long_name for b in getattr(result, kind)] == ["forked( n )"]
    assert gate_exit(result) == (0 if kind == "pardoned" else 6)


def test_measured_breaches_are_listed_worst_crap_first_as_verify_lists_them():
    rows = [row("mild( n )", 5, 0.6, 6.6), row("worst( n )", 4, 0.0, 20.0, start=40)]

    breaches = _gate_breaches(gated(rows, measured=True), rows, measured=True)

    assert [b.long_name for b in breaches] == ["worst( n )", "mild( n )"]


# --- the command ----------------------------------------------------------------
#
# The template repo carries no store: the artifact is the whole of the
# coverage, so the command needs no run behind it.

def test_the_gate_fails_a_changed_function_whose_crap_the_artifact_puts_over(repo, capsys):
    add_forked(repo, covered=1)

    code, _, err = run(["rescore", "src/app.ts", "--coverage", "scoped.json", "--gate"],
                       repo, capsys)

    assert code == 6, err
    (line,) = gate_lines(err)
    assert "forked" in line and "ccn   5" in line and "cov 50%" in line, line


def test_the_gate_passes_once_the_artifact_covers_every_branch_and_writes_no_run(repo, capsys):
    add_forked(repo, covered=2)

    code, out, err = run(["rescore", "src/app.ts", "--coverage", "scoped.json", "--gate"],
                         repo, capsys)

    assert (code, err) == (0, "")
    last = out.splitlines()[-1]
    assert last.startswith("gate: ") and last.endswith(" changed function(s) judged, 0 over ceiling 6")
    assert not (repo / ".crapkit" / "crap.sqlite").exists(), "a rescore writes no run"


def test_a_changed_file_with_no_functions_is_judged_as_plain_rescore_judges_it(repo, capsys):
    """The lane is the one that measures the scope the config gives each named
    file. A module of constants yields no function rows, and still has one."""
    (repo / "src" / "limits.ts").write_text("export const LIMIT = 6;\n", encoding="utf-8",
                                            newline="\n")
    istanbul(repo, "scoped.json", "src/app.ts", {"plain": (13, 18, 2)})

    code, out, err = run(["rescore", "src/limits.ts", "--coverage", "scoped.json", "--gate"],
                         repo, capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[-1] == "gate: 0 changed function(s) judged, 0 over ceiling 6"


# A Python def cut off at its signature, which the Python reader refuses.
TRUNCATED = "def cut(a,\n        b"


def test_a_changed_file_no_reader_could_read_fails_the_gate_as_the_hook_fails_it(repo, capsys):
    toml = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        toml.replace('languages = ["typescript"]', 'languages = ["typescript", "python"]', 1),
        encoding="utf-8", newline="\n")
    (repo / "src" / "cut.py").write_text(TRUNCATED, encoding="utf-8", newline="\n")
    istanbul(repo, "scoped.json", "src/app.ts", {"plain": (13, 18, 2)})

    code, _, err = run(["rescore", "src/cut.py", "--coverage", "scoped.json", "--gate"],
                       repo, capsys)

    assert code == 6, err
    assert "  UNREAD  src/cut.py: " in err and "no lane measures" not in err, err


def test_without_the_gate_the_table_names_the_artifact_it_joined(repo, capsys):
    add_forked(repo, covered=1)

    code, out, err = run(["rescore", "src/app.ts", "--coverage", "scoped.json"], repo, capsys)

    assert (code, err) == (0, "")
    first = out.splitlines()[0]
    assert first == f"rescore vs {repo.resolve() / 'scoped.json'} (coverage from the artifact, complexity fresh)"
    assert "forked" in out


def test_the_payload_names_the_artifact_and_calls_no_coverage_stale(repo, capsys):
    add_forked(repo, covered=1)

    code, out, _ = run(["rescore", "src/app.ts", "--coverage", "scoped.json", "--json"],
                       repo, capsys)
    payload = json.loads(out)

    assert code == 0
    assert payload["coverage_artifact"] == str(repo.resolve() / "scoped.json")
    assert "baseline_run" not in payload and "baseline_commit" not in payload, "no run was read"
    assert [f["stale_coverage"] for f in payload["functions"]] == [False] * 3
    (forked,) = [f for f in payload["functions"] if f["function"].startswith("forked")]
    assert (forked["cov"], forked["crap"], forked["unmeasured"]) == (0.5, 8.125, False)


@pytest.mark.parametrize("flags, payload", [((), "rescore --json"),
                                            (("--gate",), "rescore --gate --json")])
def test_the_coverage_payloads_print_only_declared_fields_of_declared_types(repo, capsys, flags,
                                                                            payload):
    """test_agent_fields prints rescore over the latest run; these are the
    payloads --coverage prints, held to the same declarations."""
    add_forked(repo, covered=1)
    declared = {f.key: f.types for f in FIELDS if f.payload == payload}

    _, out, _ = run(["rescore", "src/app.ts", "--coverage", "scoped.json", *flags, "--json"],
                    repo, capsys)

    maps = {key for key in declared if key.endswith(".*")}
    wrong = [(key, value) for key, value in printed(json.loads(out), maps)
             if key not in declared or not json_type_ok(value, declared[key])]
    assert wrong == []
    assert "coverage_artifact" in declared


def test_a_path_that_names_no_file_is_refused_as_an_argument(repo, capsys):
    code, _, err = run(["rescore", "src/app.ts", "--coverage", "nowhere.json"], repo, capsys)

    assert code == 3
    assert "--coverage nowhere.json: no such file" in err, err


def test_an_artifact_the_lane_parser_cannot_read_is_refused_with_its_refusal(repo, capsys):
    (repo / "scoped.json").write_text("not json", encoding="utf-8")

    code, _, err = run(["rescore", "src/app.ts", "--coverage", "scoped.json"], repo, capsys)

    assert code == 5
    assert "unparseable istanbul artifact" in err, err


def test_an_artifact_that_measured_another_checkout_is_refused_and_named(repo, capsys):
    """Every path in it resolves outside this repo, so the join would match
    nothing and the gate would fail `forked` as untested: a verdict built on
    the wrong tree. The lane run's own check refuses it instead, naming PATH."""
    with open(repo / "src" / "app.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(FORKED)
    other = repo.parent / "other-checkout"
    istanbul(other, "scoped.json", "src/app.ts", {"forked": (20, 26, 2)})
    artifact = other / "scoped.json"

    code, _, err = run(["rescore", "src/app.ts", "--coverage", str(artifact), "--gate"],
                       repo, capsys)

    assert code == 5, err
    assert f"{artifact} describes a different tree" in err, err


@pytest.mark.parametrize("old, new, ui", [
    ('parser = "istanbul"', 'parser = "coveragepy"', "ui (coveragepy)"),
    ('parser = "istanbul"', 'parser = "istanbul"\npath_prefix = "web"',
     "ui (istanbul, path_prefix 'web')")], ids=["two-parsers", "two-path-prefixes"])
def test_files_whose_lanes_read_an_artifact_two_ways_are_refused_naming_each_lane(repo, capsys,
                                                                                  old, new, ui):
    toml = repo / "crapkit.toml"
    text = toml.read_text(encoding="utf-8")
    ui_lane = text.index('name = "ui"')
    toml.write_text(text[:ui_lane] + text[ui_lane:].replace(old, new), encoding="utf-8")
    istanbul(repo, "scoped.json", "src/app.ts", {"plain": (13, 18, 2)})

    code, _, err = run(["rescore", "src/app.ts", "web/ui.ts", "--coverage", "scoped.json"],
                       repo, capsys)

    assert code == 3
    assert "unit (istanbul)" in err and ui in err, err


def test_files_no_lane_measures_are_refused_and_sent_to_a_plain_rescore(repo, capsys):
    toml = repo / "crapkit.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text[:text.rindex("[[lane]]")], encoding="utf-8")
    istanbul(repo, "scoped.json", "web/ui.ts", {"render": (1, 3, 2)})

    code, _, err = run(["rescore", "web/ui.ts", "--coverage", "scoped.json"], repo, capsys)

    assert code == 3
    assert "no lane measures web" in err and "rescore without --coverage" in err, err


@pytest.mark.parametrize("flags", [(), ("--gate",)], ids=["plain", "gate"])
def test_mixed_measured_and_unmeasured_scopes_are_refused_naming_unmeasured(repo, capsys, flags):
    """Passing a measured scope beside an unmeasured scope must still exit 3
    naming the unmeasured scope rather than scoring it uncovered (exit 6)."""
    toml = repo / "crapkit.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text[:text.rindex("[[lane]]")], encoding="utf-8")
    with open(repo / "web" / "ui.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(FORKED)
    istanbul(repo, "scoped.json", "src/app.ts", {"plain": (13, 18, 2)})

    code, _, err = run(["rescore", "src/app.ts", "web/ui.ts", "--coverage", "scoped.json", *flags],
                       repo, capsys)

    assert code == 3, err
    assert "no lane measures web" in err and "rescore without --coverage" in err, err


def test_two_same_parser_lanes_covering_two_scopes_emit_no_spurious_warning(repo, capsys):
    """When two same-parser lanes cover the requested scopes, read_artifact
    checks scope overlap across both lanes rather than only the first lane."""
    istanbul(repo, "scoped.json", "web/ui.ts", {"render": (1, 3, 2)})

    code, out, err = run(["rescore", "src/app.ts", "web/ui.ts", "--coverage", "scoped.json", "--json"],
                         repo, capsys)

    assert (code, err) == (0, ""), err
    payload = json.loads(out)
    (render,) = [f for f in payload["functions"] if f["path"] == "web/ui.ts"]
    assert (render["cov"], render["unmeasured"]) == (1.0, False)


def test_two_same_parser_lanes_score_both_scopes_from_one_artifact_cleanly(repo, capsys):
    """One artifact covering both same-parser scopes scores both without warning."""
    istanbul(repo, "part_src.json", "src/app.ts", {"plain": (13, 18, 2)})
    istanbul(repo, "part_web.json", "web/ui.ts", {"render": (1, 3, 2)})
    merged = {
        **json.loads((repo / "part_src.json").read_text(encoding="utf-8")),
        **json.loads((repo / "part_web.json").read_text(encoding="utf-8")),
    }
    (repo / "scoped.json").write_text(json.dumps(merged), encoding="utf-8")

    code, out, err = run(["rescore", "src/app.ts", "web/ui.ts", "--coverage", "scoped.json", "--json"],
                         repo, capsys)

    assert (code, err) == (0, ""), err
    by_fn = {(f["path"], f["function"].split("(")[0].strip()): f
             for f in json.loads(out)["functions"]}
    assert (by_fn[("src/app.ts", "plain")]["cov"], by_fn[("src/app.ts", "plain")]["unmeasured"]) == (1.0, False)
    assert (by_fn[("web/ui.ts", "render")]["cov"], by_fn[("web/ui.ts", "render")]["unmeasured"]) == (1.0, False)


# --- --base REF on rescore --gate -----------------------------------------------

def test_gate_base_judges_branch_commits_against_merge_base(repo, capsys):
    """After committing on a branch, working-tree diff vs HEAD is empty, so
    plain --gate judges 0 functions; --base <base-ref> judges what changed
    since merge-base(REF, HEAD) on the artifact's CRAP."""
    base_sha = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "feature")
    add_forked(repo, covered=1)
    commit_all(repo, "add forked")
    # Re-write the coverage artifact on disk (gitignored) after commit.
    lines = (repo / "src" / "app.ts").read_text(encoding="utf-8").splitlines()
    start = lines.index(HEAD_LINE) + 1
    istanbul(repo, "scoped.json", "src/app.ts", {"forked": (start, len(lines), 1)})

    clean_code, clean_out, clean_err = run(
        ["rescore", "src/app.ts", "--coverage", "scoped.json", "--gate"], repo, capsys)
    assert (clean_code, clean_err) == (0, "")
    assert clean_out.splitlines()[-1] == "gate: 0 changed function(s) judged, 0 over ceiling 6"

    red_code, _, red_err = run(
        ["rescore", "src/app.ts", "--coverage", "scoped.json", "--gate", "--base", base_sha],
        repo, capsys)
    assert red_code == 6, red_err
    (line,) = gate_lines(red_err)
    assert "forked" in line and "ccn   5" in line and "cov 50%" in line, line

    istanbul(repo, "scoped.json", "src/app.ts", {"forked": (start, len(lines), 2)})
    green_code, green_out, green_err = run(
        ["rescore", "src/app.ts", "--coverage", "scoped.json", "--gate", "--base", base_sha],
        repo, capsys)
    assert (green_code, green_err) == (0, "")
    assert green_out.splitlines()[-1] == "gate: 1 changed function(s) judged, 0 over ceiling 6"


def test_base_without_gate_is_refused_with_exit_3(repo, capsys):
    code, _, err = run(["rescore", "src/app.ts", "--base", "HEAD"], repo, capsys)

    assert code == 3
    assert "--base requires --gate" in err, err


def test_unknown_base_ref_is_refused_with_exit_4(repo, capsys):
    add_forked(repo, covered=1)

    code, _, err = run(
        ["rescore", "src/app.ts", "--coverage", "scoped.json", "--gate", "--base", "no-such-ref-76"],
        repo, capsys)

    assert code == 4, err
    assert "no-such-ref-76" in err, err
