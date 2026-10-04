"""The grammar probes of the languages and suffixes 0.9.0 adds (mission-2-04):
cs, kt, kts, rb, php, scala, lua, hh, hxx and ipp, read by the tree-sitter
counters, and mts and cts, read by the TypeScript compiler.

Each probes/<dir>/oracle.tsv row states one hand value for one function:

    id  file  function  metric  expected  lizard  source  gap

- `function` is the bare name, or `name@line` where a file holds twins;
- `metric` is start, end, ccn_std, ccn_mod, cognitive, nesting, or rows (how
  many functions carry the name);
- `expected` was worked by hand from `source` before any tool ran, and the
  grammar oracle must give it;
- `lizard` is stock lizard 1.24.0's reading of the same function today, or
  empty where the row records none. A row without a `gap` must read
  `expected` there too, so oracle, hand and lizard agree three ways;
- `gap` names a shape stock lizard reads another way (an LZ- id). The ticket
  that admits the language turns each into a rulings.tsv row or a correction.

A probe directory that holds an oracle.tsv and no probes.tsv is pending:
crapkit does not read its suffix yet, so nothing compares crapkit's rows on
its files (pending() and admitted()). The ticket that admits the language
adds the probes.tsv.

No crapkit import.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from accuracy.analysis_oracles import analysis_inventory, analysis_tables
from accuracy.analysis_oracles.oracles import treesitter_cognitive as cognitive
from accuracy.analysis_oracles.oracles import treesitter_counters as counters
from accuracy.analysis_oracles.oracles import treesitter_depth as depth

TABLE = "oracle.tsv"
METRICS = ("start", "end", "ccn_std", "ccn_mod", "cognitive", "nesting", "rows")
# The suffixes the TypeScript compiler lists (oracles/ts_functions.cjs), not tree-sitter.
COMPILER_SUFFIXES = (".mts", ".cts")


@dataclass(frozen=True)
class Row:
    dir: str
    id: str
    file: str
    function: str
    metric: str
    expected: str
    lizard: str
    source: str
    gap: str

    @property
    def path(self) -> str:
        return f"{self.dir}/{self.file}"

    @property
    def key(self) -> str:
        return f"{self.dir}:{self.id}:{self.function}:{self.metric}"


def _row(folder: str, row: dict) -> Row:
    if row["metric"] not in METRICS:
        raise ValueError(f"probes/{folder}/{TABLE}: {row['id']} names no metric {row['metric']!r}")
    return Row(folder, row["id"], row["file"], row["function"], row["metric"], row["expected"],
               row.get("lizard", "").strip(), row["source"], row.get("gap", "").strip())


def rows(root: Path = analysis_tables.PROBES) -> list[Row]:
    """Every row of every probes/<dir>/oracle.tsv."""
    tables = sorted(root.glob(f"*/{TABLE}"))
    return [_row(table.parent.name, row) for table in tables for row in analysis_tables.tsv(table)]


def pending(root: Path = analysis_tables.PROBES) -> set[str]:
    """The probe directories crapkit does not read yet: an oracle.tsv, no probes.tsv."""
    return {table.parent.name for table in root.glob(f"*/{TABLE}")
            if not (table.parent / "probes.tsv").is_file()}


def admitted(files: dict, root: Path = analysis_tables.PROBES) -> dict:
    """`files` ({<dir>/<file>: bytes}) less those under a pending directory."""
    waiting = pending(root)
    return {path: data for path, data in files.items() if path.split("/")[0] not in waiting}


# --- one reading per function ----------------------------------------------------------------

def lookup(listed: list[dict], function: str) -> list[dict]:
    """The rows of `listed` (each with long_name and start) a `function` names."""
    name, _, line = function.partition("@")
    return [row for row in listed if analysis_inventory.bare(row["long_name"]) == name
            and (not line or row["start"] == int(line))]


def value(found: list[dict], metric: str) -> str:
    """One metric of the one row found, as a string: `missing` when none is,
    `N rows` when more are; for `rows`, how many were found."""
    if metric == "rows":
        return str(len(found))
    if len(found) != 1:
        return "missing" if not found else f"{len(found)} rows"
    return str(found[0][metric])


def treesitter_rows(path: str, data: bytes) -> list[dict]:
    """Every function the tree-sitter counters list in one file, with each column
    oracle.tsv names."""
    language = counters.language_of(path)
    spec, tree = counters.SPECS[language], counters.parse(language, data)
    return [{"long_name": counters.name(fn, data), "start": counters.start_line(fn),
             "end": counters.end_line(fn), "ccn_std": counters.ccn(fn, spec, data),
             "ccn_mod": counters.ccn(fn, spec, data, mod=True),
             "cognitive": cognitive.cognitive(fn, spec, data), "nesting": depth.depth(fn, spec)}
            for fn in counters.functions(tree, spec)]
