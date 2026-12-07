# Portable records

Inventory exports, scored exports, portable baselines and ratchets use the same
row encoding. Ordinary rows keep their existing tab-separated bytes and column
counts. Fields preserve literal backslashes; readers never treat them as escapes.

Use these records for `inventory --export`, `coverage --export`,
`verify --emit-baseline` and the configured ratchet file. JSON command payloads
use the separate [JSON field contract](agent-json.md#the-schema-field).

A row containing a tab or line separator, or starting with `#`, uses two fields:
`@crapkit-record-v1`, a tab, then a JSON array of string fields. For example:

```text
@crapkit-record-v1	["src/a\nb.py","f( )","12.0000"]
```

The separator between the marker and JSON is a literal tab. The `\n` inside JSON
represents a newline in the filename. Each encoded row describes itself, so Git
history can decode an isolated added or removed row without its file header.

Readers split physical rows at LF or CRLF. Unicode line separators inside legacy
raw rows remain field data. A raw three-column ratchet row starting with `#` is
data; a `#` line without tab fields is a comment. Existing metric and key stamps,
headers, 16/17-column scored exports and three-column ratchets remain readable.
Unknown encoding versions and malformed encoded fields are refused. Read-only
ratchet salvage reports a complaint for each unreadable row.

## The portable baseline's stamp line

A `verify --emit-baseline` file starts with one stamp line before the scored export:
`# commit=<sha> run_kind=<kind>`, then, when the run recorded test results,
` results=` and a JSON object of each lane's `tests_total`, `tests_skipped` and `failures`,
plus `retried_passes` when a test passed its flake retry. The JSON's punctuation stays as written and every other character a test
id can hold, a space, `=` or `%` among them, is percent-encoded, so the stamp stays one line
of space-separated `key=value` fields. A reader older than the `results` field reads
`commit` and `run_kind` and ignores the rest; `--baseline-tsv` reads a file without it as a
baseline that recorded no test results, and says so.

## Scored export shapes

`coverage --export` and `verify --emit-baseline` write 18 columns: the 17 base columns
(`scope` through `occurrence`, in the same positions as 0.8.x) followed by an 18th column,
`criterion`, naming the counter behind each row's coverage (`branch`, `statement`, or
`invoked`) or empty when nothing measured the row (`untested`, `no-lane`, `cc-only`,
`excluded`, or a coverage floor). When a run stored extender record fields, named tail
columns follow `criterion` (and follow `occurrence` on `inventory --export`); without stored
fields, exports remain byte-identical with no tail columns.

## Tail columns

When an extender registered under `crapkit.record_fields`
([Public Python API](public-api.md#record-fields)) stored values for a run:

- `coverage --export` and `verify --emit-baseline` append one column per stored field after
  `criterion`, sorted alphabetically by header name (`namespace.name`).
- `inventory --export` appends the same sorted `namespace.name` columns after `occurrence`.
- Values are formatted by kind (`int` and `float` in decimal, `bool` as `true` or `false`,
  `str` verbatim, and `null` as an empty cell). A row whose string value holds a tab or line
  separator uses `@crapkit-record-v1` encoding like any other cell.
- Readers identify tail columns by header name, never by position. `verify --baseline-tsv`
  reads tail columns back into `PortableBaseline.fields`, and `verify --emit-baseline`
  re-emits them byte-for-byte without needing the extender installed.
- Without stored record fields, no tail column is written and the base 18 columns (13 for
  inventory) stay byte-identical.

`verify --baseline-tsv`, `score.parse_scored_export`, `score.parse_scored_tsv` and
`verify.parse_baseline_tsv` accept these scored-export shapes:

- **16 columns** (`scope` through `cognitive`), with or without the header.
  Each row reads with `occurrence` `0`, `cov_reason` `None` and `cov_floor` `None`.
- **17 columns** (`scope` through `occurrence`), with or without the header.
  Each row reads with `cov_reason` `None` (not recorded, never a default) and `cov_floor` `None`.
- **18 columns** (`scope` through `occurrence`, then `criterion`), with or without the header.
  `criterion` is `branch`, `statement`, `invoked`, or empty for not recorded; a row's
  `cov_reason` reads as that criterion or `None`, and its `cov_floor` as `None`.
- **18 columns plus named extension columns**, after a header only. Each tail column after
  `criterion` is named `namespace.name`: two words joined by one dot, each starting with a
  lowercase ASCII letter and holding only lowercase ASCII letters, digits and underscores
  (`[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*`). The `crapkit` namespace is reserved and every tail
  name in a file is unique.
- **`@crapkit-record-v1` encoded rows** of 16, 17, 18, or 18-plus-tail fields.

`score.parse_scored_export(text)` returns `ScoredExport(rows, fields)`, where `fields` maps
each row's `keys.lookup(row)` to a `{name: value}` dict of its extension columns (or `{}` when
the file has none). `score.parse_scored_tsv(text)` returns `rows` only, and
`verify.parse_baseline_tsv(text)` returns `PortableBaseline(..., fields=...)`.

`verify --baseline-tsv FILE` refuses a malformed file with exit 3 and no traceback, naming the
file, line, column, what it found and the fix:

- a missing or malformed `# commit=<sha> run_kind=<kind>` stamp line on line 1;
- a header whose 17th column is not `occurrence` or whose 18th column is not `criterion`;
- a header and a data row whose column counts disagree;
- a `criterion` value other than `branch`, `statement`, `invoked` or empty;
- an extension column name that is not two lowercase ASCII words joined by one dot, each
  starting with a letter;
- an extension column in the reserved `crapkit` namespace;
- a duplicate extension column name;
- extension columns (more than 18 fields) on a file with no header, or a headerless row with
  fewer than 16 fields;
- a non-numeric value in a numeric column, a negative `occurrence`, or an unknown or malformed
  `@crapkit-record-*` row.

## Reading exports in another tool

Split the file at LF, remove one trailing CR from each physical row, and recognize
the version marker before interpreting its columns. Decode the marked JSON array
as strings, then apply the file's column types. A generic `splitlines()` can split
Unicode separators inside a legacy filename and corrupt its identity. A plain
TSV reader cannot decode marked rows.

The writer encodes tabs, LF, CR, vertical tab, form feed, U+001C through U+001E,
U+0085, U+2028 and U+2029, plus a leading `#` in the first field. Legacy raw
backslashes remain literal; decoding `\\n` in an ordinary row would change the
filename. Encoding preserves fields, but it cannot make a filename valid on a
filesystem that rejects it.

Older crapkit versions cannot read encoded rows. Upgrade readers before sharing
exports containing these filenames. JSON payloads use `schema: 2` ([The `schema` field](agent-json.md#the-schema-field)).
