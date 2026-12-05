"""Each lane's line verdict in `coverage --json` and `verify --json`, through the CLI.

stale_tree's one-lane repo, measured by `crapkit coverage`, then one thing done
to it, then both payloads. Each lane object carries `fresh`, `changed`,
`git_error` and `state`, the record the stderr reuse warning renders, so the
JSON and the warning name the same files. Three checks stand apart from
crapkit's own reads: `git hash-object` per scope file against the stamp's blob
ids, `git diff --name-only` from the stamp commit, and the warning's count and
names.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1] / "unit"))

import stale_tree  # noqa: E402
from stale_tree import EVENTS, REL  # noqa: E402

from conftest import run_cli  # noqa: E402

ARTIFACT = "coverage/coverage-final.json"
KEYS = {"fresh", "changed", "git_error", "state"}
FRESH = {"fresh": True, "changed": [], "git_error": None, "state": "fresh"}


def _measured(tmp_path: Path, name: str = "", **build) -> Path:
    """The repo measured by coverage, then the event `name` names."""
    event = EVENTS[name] if name else None
    if event is not None:
        build = {"gitcfg": event.gitcfg, "attrs": event.attrs, "app": event.app, **build}
    root = stale_tree.build(tmp_path / "repo", **build)
    done = run_cli(root, "coverage")
    assert done.returncode == 0, done.stderr
    if event is not None:
        event.act(root)
    return root


def _payload(root: Path, *argv: str) -> tuple[dict, str]:
    """A command's --json payload and its stderr. verify may fail its gate on
    the edited file and still prints its payload."""
    done = run_cli(root, *argv, "--json")
    assert done.stdout.strip(), done.stderr
    return json.loads(done.stdout), done.stderr


def _both(root: Path, *flags: str) -> list[tuple[dict, str]]:
    """unit's verdict in coverage --json, then in verify --json, each with its stderr."""
    out = []
    for command in ("coverage", "verify"):
        payload, stderr = _payload(root, command, *flags)
        out.append(({key: payload["lanes"]["unit"][key] for key in KEYS}, stderr))
    return out


def _warned(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "lane 'unit' reuses" in line]


def _hash_object_moved(root: Path) -> list[str]:
    """Scope files whose `git hash-object` differs from the blob id the stamp recorded."""
    blobs = stale_tree.stamp(root)[ARTIFACT]["blobs"]
    now = {path: stale_tree.git(root, "hash-object", path).strip()
           for path in blobs if (root / path).is_file()}
    return sorted(path for path, blob in blobs.items() if now.get(path) != blob)


def test_a_lane_that_just_ran_is_fresh_in_both_payloads(tmp_path):
    root = _measured(tmp_path)

    for verdict, stderr in _both(root):
        assert verdict == FRESH
        assert _warned(stderr) == []


def test_reuse_after_an_edit_names_the_edited_file_the_way_the_warning_does(tmp_path):
    root = _measured(tmp_path, "content-change")
    truth = _hash_object_moved(root)

    for verdict, stderr in _both(root, "--reuse-artifacts"):
        assert verdict == {"fresh": False, "changed": [REL], "git_error": None,
                           "state": "changed"}
        assert verdict["changed"] == truth
        (line,) = _warned(stderr)
        assert f"{len(verdict['changed'])} file(s) in its scopes changed" in line
        assert all(path in line for path in verdict["changed"])


@pytest.mark.parametrize("name", ["touch", "crlf-autocrlf-true"])
def test_same_bytes_read_fresh(name, tmp_path):
    """A same-bytes touch, and an untouched CRLF checkout under
    core.autocrlf=true: git compares content through its filters."""
    root = _measured(tmp_path, name)

    assert _hash_object_moved(root) == []
    for verdict, stderr in _both(root, "--reuse-artifacts"):
        assert verdict == FRESH
        assert _warned(stderr) == []


def _legacy(root: Path) -> str:
    """The stamp as crapkit 0.8.0 wrote it: a commit and no blob ids."""
    path = root / ".crapkit" / "artifacts.json"
    stamps = json.loads(path.read_text(encoding="utf-8"))
    stamps[ARTIFACT].pop("blobs")
    path.write_text(json.dumps(stamps), encoding="utf-8")
    return stamps[ARTIFACT]["commit"]


def test_a_legacy_stamp_after_a_committed_edit_names_git_s_diff(tmp_path):
    root = _measured(tmp_path)
    commit = _legacy(root)
    (root / REL).write_text(stale_tree.APP_TS + "// edited\n", encoding="utf-8")
    stale_tree.git(root, "commit", "-qam", "edit")
    truth = sorted(stale_tree.git(root, "diff", "--name-only", commit, "--", "src").split())

    for verdict, stderr in _both(root, "--reuse-artifacts"):
        assert verdict == {"fresh": False, "changed": truth, "git_error": None,
                           "state": "legacy_changed"}
        (line,) = _warned(stderr)
        assert f"{len(truth)} file(s) in its scopes changed since {commit[:11]}" in line


def test_git_failing_prints_null_and_the_message_the_warning_quotes(tmp_path, monkeypatch,
                                                                   capsys):
    """git's failure is raised at the read the verdict makes; everything else
    is the real command."""
    from crapkit import lane_freshness
    from crapkit.cli import main
    from crapkit.errors import GitError

    root = _measured(tmp_path, "content-change")

    def failing(*_args, **_kwargs):
        raise GitError("fatal: index file corrupt")

    monkeypatch.setattr(lane_freshness, "moved", failing)
    for command in ("coverage", "verify"):
        main([command, "--reuse-artifacts", "--json", "--repo", str(root)])
        out = capsys.readouterr()
        lane = json.loads(out.out)["lanes"]["unit"]
        assert {key: lane[key] for key in KEYS} == {
            "fresh": None, "changed": None, "git_error": "fatal: index file corrupt",
            "state": "git_error"}
        (line,) = _warned(out.err)
        assert f"({lane['git_error']})" in line


def _verdict(root: Path) -> dict:
    from crapkit.lane_freshness import Freshness

    cfg = stale_tree.config(root)
    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        return fresh.line_verdict(cfg.lanes[0]).fields()


def test_no_artifact_and_a_refused_leftover_name_their_state(tmp_path):
    """Neither payload carries a lane in these states: coverage --json lists
    the lanes that succeeded (a failed one is in lane_failures, and with every
    lane failed it prints the error object) and verify refuses to conclude on a
    failed lane. The fields are the record's."""
    root = _measured(tmp_path)
    (root / "make_cov.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    stale_tree.git(root, "commit", "-qam", "the lane fails")

    failed = run_cli(root, "coverage", "--json")
    assert failed.returncode == 5 and "lanes" not in json.loads(failed.stdout), failed.stdout
    assert _verdict(root) == {"fresh": False, "changed": None, "git_error": None,
                              "state": "refused"}
    (root / ARTIFACT).unlink()
    assert _verdict(root) == {"fresh": False, "changed": None, "git_error": None,
                              "state": "no_artifact"}


def test_a_branch_switch_over_2000_files_lists_every_path_sorted(tmp_path):
    root = stale_tree.build(tmp_path / "repo")
    stale_tree.git(root, "checkout", "-q", "-b", "wide")
    for n in range(2000):
        stale_tree.write(root / "src" / "data" / f"{n:04}.txt", f"{n}\n")
    stale_tree.git(root, "add", "-A")
    stale_tree.git(root, "commit", "-qm", "wide")
    stale_tree.git(root, "checkout", "-q", "main")
    assert run_cli(root, "coverage").returncode == 0
    stale_tree.git(root, "checkout", "-q", "wide")
    expected = [f"src/data/{n:04}.txt" for n in range(2000)]

    for verdict, stderr in _both(root, "--reuse-artifacts"):
        assert verdict["changed"] == expected and verdict["state"] == "changed"
        (line,) = _warned(stderr)
        assert "2000 file(s) in its scopes changed" in line


HIDDEN = """
[[lane]]
name = "hidden"
role = "held_out"
command = '{python} make_cov.py'
artifact = "coverage/coverage-final.json"
parser = "istanbul"
scopes = ["src"]
"""


def test_a_held_out_lane_prints_its_verdict_and_verify_lists_visible_lanes_only(tmp_path):
    root = stale_tree.build(tmp_path / "repo")
    hidden = HIDDEN.replace("{python}", f'"{Path(sys.executable).as_posix()}"')
    with (root / "crapkit.toml").open("a", encoding="utf-8") as config:
        config.write(hidden.replace("coverage-final.json", "hidden.json"))
    (root / "make_cov.py").write_text(
        stale_tree.MAKE_COV + "import shutil; shutil.copy(\"coverage/coverage-final.json\", "
        "\"coverage/hidden.json\")\n", encoding="utf-8")
    stale_tree.git(root, "commit", "-qam", "a held-out lane")
    assert run_cli(root, "coverage").returncode == 0

    held, _ = _payload(root, "coverage", "--lane", "hidden")
    verified, _ = _payload(root, "verify", "--reuse-artifacts")

    assert {key: held["lanes"]["hidden"][key] for key in KEYS} == FRESH
    assert set(verified["lanes"]) == {"unit"}


def test_one_freshness_judges_each_lane_once_and_the_warning_reads_it(tmp_path, monkeypatch,
                                                                     capsys):
    """A legacy stamp is judged through the command's GitFacts: one read set
    per lane, though the warning and the payload both print the answer."""
    from crapkit import gitio
    from crapkit.cli import main

    root = _measured(tmp_path)
    _legacy(root)
    (root / REL).write_text(stale_tree.APP_TS + "// edited\n", encoding="utf-8")
    calls: list[str] = []
    for name in ("ancestry", "diff_names_since"):
        real = getattr(gitio.GitFacts, name)
        monkeypatch.setattr(gitio.GitFacts, name,
                            lambda self, *a, real=real, name=name, **k: (calls.append(name),
                                                                         real(self, *a, **k))[1])

    main(["coverage", "--reuse-artifacts", "--json", "--repo", str(root)])
    out = capsys.readouterr()

    assert json.loads(out.out)["lanes"]["unit"]["changed"] == [REL]
    assert len(_warned(out.err)) == 1
    assert sorted(calls) == ["ancestry", "diff_names_since"]


def test_the_stamp_s_blob_ids_are_git_s(tmp_path):
    """The independent read the checks above lean on: the stamp records
    `git hash-object`'s id for every tracked scope file."""
    root = _measured(tmp_path)
    tracked = subprocess.run(["git", "ls-files", "src"], cwd=root, capture_output=True,
                             text=True, check=True).stdout.split()

    assert sorted(stale_tree.stamp(root)[ARTIFACT]["blobs"]) == sorted(tracked)
    assert _hash_object_moved(root) == []


# --- the ranked payloads: worklist --json, next-item and brief --json (lanes-visible-09) ---
#
# worklist --json and next-item carry a top-level `lanes` map, by visible lane
# name, and brief --json's `lane` object carries the same four keys for the
# lane that measures the function's scope. QUEUED's dispatch is an if chain of
# ccn 8 over target 6, on the lines stale_tree's artifact names, so it is the
# queue's item and line 9 is its dark line.

QUEUED = stale_tree.APP_TS.replace(stale_tree.APP_TS.split("\n\n")[0], "\n".join((
    "export function dispatch(kind: string): number {",
    '  if (kind === "z") { return 9; }',
    *(f'  if (kind === "{k}") {{ return {n}; }}' for n, k in enumerate("abcdef", 1)),
    "  return 0;",
    "  // the end",
    "}")))


def _queued(tmp_path: Path, name: str = "", **build) -> Path:
    """_measured over QUEUED."""
    return _measured(tmp_path, name, app=QUEUED, **build)


def _ranked(root: Path) -> dict[str, dict]:
    """worklist --json, next-item and brief --json on dispatch, each its payload."""
    return {"worklist": _payload(root, "worklist")[0],
            "next-item": json.loads(run_cli(root, "next-item").stdout),
            "brief": _payload(root, "brief", REL, "dispatch")[0]}


def _lane_verdicts(ranked: dict[str, dict]) -> list[dict]:
    """unit's four keys in each ranked payload: worklist's and next-item's
    `lanes.unit`, then brief's `lane`."""
    return [{key: ranked[name]["lanes"]["unit"][key] for key in KEYS}
            for name in ("worklist", "next-item")] + [
        {key: ranked["brief"]["lane"][key] for key in KEYS}]


def _run_freshness(root: Path) -> dict:
    """`stale` and `scored_changes` as RunFreshness answers them for this tree."""
    from crapkit.cli.queue import _scored_store, run_freshness
    from crapkit.gitio import head_commit

    store, latest = _scored_store(root)
    return run_freshness(root, store, latest, head_commit(root)).fields()


def test_a_fresh_lane_reads_fresh_in_every_ranked_payload(tmp_path):
    ranked = _ranked(_queued(tmp_path))

    assert _lane_verdicts(ranked) == [FRESH] * 3
    assert ranked["brief"]["lane"]["name"] == "unit"
    assert ranked["next-item"]["item"]["uncovered_lines"] == [9]


def test_an_edit_reads_changed_beside_the_run_s_own_freshness(tmp_path):
    """`stale` and `scored_changes` stay what RunFreshness answers for the same
    tree; the lane verdict sits beside them and moves neither."""
    root = _queued(tmp_path, "content-change")
    truth = _hash_object_moved(root)
    run = _run_freshness(root)

    ranked = _ranked(root)

    assert truth == [REL] and run["scored_changes"] == 1
    assert _lane_verdicts(ranked) == [{"fresh": False, "changed": truth, "git_error": None,
                                       "state": "changed"}] * 3
    assert [{key: payload[key] for key in run} for payload in ranked.values()] == [run] * 3


def test_a_legacy_stamp_names_git_s_diff_in_every_ranked_payload(tmp_path):
    root = _queued(tmp_path)
    commit = _legacy(root)
    (root / REL).write_text(stale_tree.APP_TS + "// edited\n", encoding="utf-8")
    stale_tree.git(root, "commit", "-qam", "edit")
    truth = sorted(stale_tree.git(root, "diff", "--name-only", commit, "--", "src").split())

    assert _lane_verdicts(_ranked(root)) == [{"fresh": False, "changed": truth, "git_error": None,
                                              "state": "legacy_changed"}] * 3


def test_the_ranked_payloads_name_the_files_the_reuse_warning_names(tmp_path):
    root = _queued(tmp_path, "content-change")
    verdicts = _lane_verdicts(_ranked(root))

    (line,) = _warned(_payload(root, "coverage", "--reuse-artifacts")[1])

    assert f"{len(verdicts[0]['changed'])} file(s) in its scopes changed" in line
    assert all(path in line for verdict in verdicts for path in verdict["changed"])


def test_git_failing_reads_null_in_every_ranked_payload(tmp_path, monkeypatch, capsys):
    from crapkit import lane_freshness
    from crapkit.cli import main
    from crapkit.errors import GitError

    root = _queued(tmp_path, "content-change")

    def failing(*_args, **_kwargs):
        raise GitError("fatal: index file corrupt")

    monkeypatch.setattr(lane_freshness, "moved", failing)
    printed = []
    for argv in (("worklist", "--json"), ("next-item",), ("brief", REL, "dispatch", "--json")):
        main([*argv, "--repo", str(root)])
        printed.append(json.loads(capsys.readouterr().out))
    ranked = dict(zip(("worklist", "next-item", "brief"), printed))

    assert _lane_verdicts(ranked) == [{"fresh": None, "changed": None,
                                       "git_error": "fatal: index file corrupt",
                                       "state": "git_error"}] * 3


# `other` claims lib/ and only the held-out lane `hidden` measures it.
OTHER = """
[[scope]]
name = "other"
paths = ["lib"]
languages = ["typescript"]
"""


def test_a_scope_no_visible_lane_measures_reads_no_lane_and_no_held_out_lane_is_listed(tmp_path):
    root = stale_tree.build(tmp_path / "repo", extra={"lib/other.ts": stale_tree.APP_TS})
    hidden = HIDDEN.replace("{python}", f'"{Path(sys.executable).as_posix()}"')
    with (root / "crapkit.toml").open("a", encoding="utf-8") as config:
        config.write(OTHER + hidden.replace("coverage-final.json", "hidden.json")
                     .replace('scopes = ["src"]', 'scopes = ["other"]'))
    stale_tree.git(root, "commit", "-qam", "a scope only a held-out lane measures")
    assert run_cli(root, "coverage").returncode == 0

    ranked = _ranked(root)
    other, _ = _payload(root, "brief", "lib/other.ts", "dispatch")

    assert set(ranked["worklist"]["lanes"]) == set(ranked["next-item"]["lanes"]) == {"unit"}
    assert other["lane"] is None
    assert "hidden" not in json.dumps([ranked, other])


def _moved_note_paths(root: Path, paths: list[str]) -> list[str]:
    """The scored files whose dark lines brief withholds as moved since the lane measured them."""
    withheld = []
    for path in paths:
        brief, _ = _payload(root, "brief", path, "dispatch")
        if "changed since" in (brief.get("uncovered_lines_note") or ""):
            withheld.append(path)
    return withheld


@pytest.mark.parametrize("edited", ["src/app.ts", "src/util.ts"])
def test_changed_names_exactly_the_files_whose_lines_the_note_withholds(edited, tmp_path):
    """Two scored files under one lane; one edited. The lane's `changed` and
    the files brief withholds lines for are the same set."""
    root = _queued(tmp_path, extra={"src/util.ts": stale_tree.APP_TS})
    (root / edited).write_text(stale_tree.APP_TS + "// edited\n", encoding="utf-8")

    changed = _ranked(root)["next-item"]["lanes"]["unit"]["changed"]

    assert changed == [edited]
    assert _moved_note_paths(root, ["src/app.ts", "src/util.ts"]) == changed


def test_one_freshness_serves_the_dark_lines_and_the_lane_fields(tmp_path, monkeypatch, capsys):
    """next-item, brief and worklist each open one Freshness: a counting fake
    sees one stamp read per command, though next-item and brief print the
    dark-line note and the lane fields from it."""
    from crapkit import lane_freshness
    from crapkit.cli import main

    root = _queued(tmp_path, "content-change")
    reads: list[Path] = []
    real = lane_freshness.read
    monkeypatch.setattr(lane_freshness, "read", lambda where: (reads.append(where), real(where))[1])
    counts = []
    for argv in (("next-item",), ("brief", REL, "dispatch", "--json"), ("worklist", "--json")):
        reads.clear()
        main([*argv, "--repo", str(root)])
        payload = json.loads(capsys.readouterr().out)
        counts.append(len(reads))
        assert "changed since" in json.dumps(payload) or argv[0] == "worklist"

    assert counts == [1, 1, 1]
