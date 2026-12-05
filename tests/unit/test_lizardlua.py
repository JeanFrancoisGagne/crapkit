"""crapkit's Lua reader: colon methods (`function M:foo()`) keep their own names.

Each shape is read through `analyze.analyze_source`, the seam every command
measures through. Hand counts follow NIST SP 500-235 sec. 4.1 and the Lua 5.4
reference manual sec. 3.4.11. The last section pins stock lizard 1.24.0 on
`gap_method_names.lua`: when upstream fixes colon-method names, that pin fails
and lizardlua retires.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import lizard
import lizard_languages
import pytest

from crapkit import lizardlua
from crapkit.analyze import analyze_source
from crapkit.cli import main
from crapkit.keys import bare_name, key_names
from crapkit.lizardlua import CorrectedLuaReader

from cli_inproc_repo import commit_all, git

PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes"


def _probe(name: str) -> str:
    return (PROBES / "lua" / name).read_text(encoding="utf-8")


def _rows(source: str, path: str = "lua/probe/mod.lua") -> dict[str, tuple]:
    """Each row by bare name: (start, end, ccn_std, cognitive, nesting)."""
    return {bare_name(r.long_name): (r.start, r.end, r.ccn_std, r.cognitive, r.nesting)
            for r in analyze_source(path, source, note=False)}


# --- registration --------------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".lua", ".LUA"])
def test_lua_suffixes_resolve_to_the_corrected_reader(suffix):
    assert lizard.get_reader_for(f"probe{suffix}") is CorrectedLuaReader


def test_register_raises_when_lizard_resolves_something_else(monkeypatch):
    monkeypatch.setattr(lizard_languages, "LuaReader", lizard_languages.LuaReader)
    monkeypatch.setattr(lizardlua.lizard, "get_reader_for", lambda _: lizardlua._StockLuaReader)

    with pytest.raises(RuntimeError, match="resolves '.lua' to LuaReader"):
        lizardlua.register()


# --- colon methods and naming variations ---------------------------------------------

TWO_METHODS = """local M = {}

function M:foo(a)
  if a then return 1 end
  return 0
end

function M:bar(b)
  if b then return 2 end
  return 0
end

return M
"""


def test_colon_methods_have_distinct_long_names_and_no_twin_note(capsys):
    rows = analyze_source("lua/probe/mod.lua", TWO_METHODS)

    assert [(bare_name(r.long_name), r.start, r.end, r.params, r.ccn_std) for r in rows] == [
        ("M:foo", 3, 6, 1, 2), ("M:bar", 8, 11, 1, 2)]
    assert len({r.long_name for r in rows}) == 2
    assert capsys.readouterr().err == ""


NESTED_TABLE = """local A = { B = { C = {} } }

function A.B:m(x)
  if x then return 1 end
  return 0
end

function A.B.C:deep(x, y)
  if x and y then return 1 end
  return 0
end
"""

NO_PARAMS_AND_VARARGS = """local M = {}

function M:noop()
  return 1
end

function M:fmt(s, ...)
  if s then return s end
  return ""
end
"""

NESTED_COLON_AND_LABEL = """local M = {}

function M:outer(a)
  function M:inner(b)
    if b then return 1 end
  end
  if a then return 2 end
end

function M:labeled(x)
::retry::
  if x then goto retry end
  return 0
end
"""

SPACED_AND_COMMENTED = """local M = {}

function M -- table
  : foo (a)
  if a then return 1 end
end
"""

OTHER_FORMS = """local M = {}

function M.bar(x)
  if x then return 1 end
end

local function helper(x)
  if x then return 1 end
end

M.x = function(y)
  if y then return 1 end
end

local function caller(xs)
  table.sort(xs, function(p, q)
    if p then return true end
    return false
  end)
end
"""


@pytest.mark.parametrize(("source", "expected"), [
    (NESTED_TABLE, {"A.B:m": (3, 6, 2, 1, 1), "A.B.C:deep": (8, 11, 3, 2, 1)}),
    (NO_PARAMS_AND_VARARGS, {"M:noop": (3, 5, 1, 0, 0), "M:fmt": (7, 10, 2, 1, 1)}),
    (NESTED_COLON_AND_LABEL, {"M:outer": (3, 8, 2, 1, 1), "M:inner": (4, 6, 2, 1, 1),
                              "M:labeled": (10, 14, 2, 2, 1)}),
    (SPACED_AND_COMMENTED, {"M:foo": (3, 6, 2, 1, 1)}),
    (OTHER_FORMS, {"M.bar": (3, 5, 2, 1, 1), "helper": (7, 9, 2, 1, 1),
                   "x": (11, 13, 2, 1, 1), "caller": (15, 20, 1, 0, 0),
                   "": (16, 19, 2, 1, 1)}),
], ids=["nested-table", "no-params-varargs", "nested-colon-and-label", "spaced-commented",
        "other-forms"])
def test_each_lua_name_variation_keeps_its_expected_name_and_counts(source, expected):
    assert _rows(source) == expected


def test_non_colon_forms_keep_exact_mission_2_10_names():
    rows = sorted(analyze_source("lua/probe/forms.lua", OTHER_FORMS, note=False),
                  key=lambda r: r.start)
    names = [r.long_name.split(" ")[0] for r in rows]

    assert names == ["M.bar", "helper", "x", "caller", "(anonymous)"]


# --- accuracy check 1 & 2: hand values, tree-sitter names, and stock lizard ccn ------

def test_every_lua_probe_matches_mission_2_10_pinned_metrics():
    with (PROBES / "lua" / "oracle.tsv").open(encoding="utf-8", newline="") as handle:
        oracle = list(csv.DictReader(handle, delimiter="\t"))
    measured = {}
    for path in sorted((PROBES / "lua").glob("*.lua")):
        for r in analyze_source(f"probes/{path.name}", path.read_text(encoding="utf-8")):
            short = bare_name(r.long_name).replace(":", ".").split(".")[-1]
            measured[(path.name, short)] = r

    for metric in ("start", "end", "ccn_std", "ccn_mod", "cognitive", "nesting"):
        rows = [row for row in oracle if row["metric"] == metric]
        assert len(rows) == 14
        assert [(row["id"], getattr(measured[(row["file"], row["function"])], metric))
                for row in rows if str(getattr(measured[(row["file"], row["function"])], metric))
                != row["expected"]] == []


def test_every_lua_probe_ccn_std_equals_stock_lizard(stock):
    for path in sorted((PROBES / "lua").glob("*.lua")):
        source = path.read_text(encoding="utf-8")
        corrected = [(r.start, r.end, r.ccn_std)
                     for r in analyze_source(f"probes/{path.name}", source, note=False)]
        stock_spans = [(start, end, ccn) for _, start, end, ccn in stock(source)]
        assert corrected == stock_spans, path.name


# --- accuracy check 3: metamorphic (rename and reorder) ------------------------------

def test_renaming_a_colon_method_changes_only_its_key():
    before = analyze_source("lua/probe/mod.lua", TWO_METHODS, note=False)
    after = analyze_source("lua/probe/mod.lua", TWO_METHODS.replace("M:foo", "M:baz"), note=False)

    before_keys = {bare_name(k): (r.ccn_std, r.cognitive, r.nesting)
                   for r, k in zip(before, key_names(before).values())}
    after_keys = {bare_name(k): (r.ccn_std, r.cognitive, r.nesting)
                  for r, k in zip(after, key_names(after).values())}

    assert set(before_keys) - set(after_keys) == {"M:foo"}
    assert set(after_keys) - set(before_keys) == {"M:baz"}
    assert before_keys["M:bar"] == after_keys["M:bar"]
    assert before_keys["M:foo"] == after_keys["M:baz"]


# --- walkthrough & reorder: worklist, next-item, brief, ratchet seed, verify ---------

LUA_TOML = ('[crapkit]\ntarget = 1\n\n[[scope]]\nname = "lua"\npaths = ["lua"]\n'
            'languages = ["lua"]\ncoverage_optional = true\n')

FOO_METHOD = """function M:foo(a, b, c)
  if a then
    if b then
      return 1
    elseif c then
      return 2
    end
  end
  return 0
end
"""

BAR_METHOD = """function M:bar(x)
  if x then
    return 1
  end
  return 0
end
"""

MODULE_BEFORE = f"local M = {{}}\n\n{FOO_METHOD}\n{BAR_METHOD}\nreturn M\n"
MODULE_SWAPPED = f"local M = {{}}\n\n{BAR_METHOD}\n{FOO_METHOD}\nreturn M\n"


def _make_lua_repo(tmp_path: Path, source: str) -> Path:
    repo = tmp_path / "repo"
    for rel, text in {"crapkit.toml": LUA_TOML, ".gitignore": ".crapkit/\n",
                      "lua/router.lua": source}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "init", "-q")
    commit_all(repo, "init")
    return repo


def test_worklist_next_item_and_brief_name_and_find_colon_methods(tmp_path, capsys):
    repo = _make_lua_repo(tmp_path, MODULE_BEFORE)
    assert main(["coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    assert main(["worklist", "--repo", str(repo), "--json"]) == 0
    worklist = json.loads(capsys.readouterr().out)["active"]
    assert [(bare_name(item["function"]), item["ccn"]) for item in worklist] == [
        ("M:foo", 4), ("M:bar", 2)]

    assert main(["next-item", "--repo", str(repo)]) == 0
    top = json.loads(capsys.readouterr().out)["item"]
    assert (bare_name(top["function"]), top["ccn"]) == ("M:foo", 4)

    assert main(["brief", "lua/router.lua", "M:foo", "--repo", str(repo), "--json"]) == 0
    brief = json.loads(capsys.readouterr().out)
    assert (bare_name(brief["function"]), brief["handle"], brief["scored"]["ccn"]) == (
        "M:foo", "M:foo", 4)

    assert main(["explain", "lua/router.lua", "M:bar", "--repo", str(repo), "--json"]) == 0
    explained = json.loads(capsys.readouterr().out)
    assert [bare_name(fn["long_name"]) for fn in explained["functions"]] == ["M:bar"]


def test_swapping_two_colon_methods_keeps_each_mark_on_its_method(tmp_path, capsys):
    """Seed marks on M:foo (ccn 4) and M:bar (ccn 2), swap the two methods in
    the file, and verify passes with neither mark moving onto the other."""
    repo = _make_lua_repo(tmp_path, MODULE_BEFORE)
    assert main(["coverage", "--repo", str(repo)]) == 0
    assert main(["ratchet", "seed", "--repo", str(repo)]) == 0
    marks_before = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "M:foo" in marks_before and "M:bar" in marks_before
    commit_all(repo, "seed")

    (repo / "lua/router.lua").write_text(MODULE_SWAPPED, encoding="utf-8", newline="\n")
    capsys.readouterr()
    assert main(["verify", "--repo", str(repo)]) == 0
    assert (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8") == marks_before


# --- stock lizard 1.24.0 pin (retires lizardlua when upstream fixes it) --------------

RETIRE = "stock lizard reads Lua colon method names now: retire lizardlua"


@pytest.fixture
def stock(monkeypatch):
    """Stock lizard's rows: lizard's own LuaReader, no crapkit extension."""
    monkeypatch.setattr(lizard_languages, "LuaReader", lizardlua._StockLuaReader)

    def rows(source: str) -> list[tuple]:
        info = lizard.analyze_file.analyze_source_code("lua/probe/methods.lua", source)
        return [(fn.name, fn.start_line, fn.end_line, fn.cyclomatic_complexity)
                for fn in info.function_list]
    return rows


def test_stock_lizard_still_names_colon_methods_after_their_table(stock):
    assert stock(_probe("gap_method_names.lua")) == [("T", 5, 8, 2), ("T", 10, 13, 2)], RETIRE
