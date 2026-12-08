# The ratchet

The ratchet is a committed TSV of per-function high-water CRAP marks. It answers one
question: *has this function got worse than the day we agreed to live with it?*

**A mark only ever falls.** An improvement lowers it or drops it. A regression never raises
it; it fails the build instead. New debt enters only through `ratchet seed` or an audited
override, both of which are visible in a diff. `verify` also lists every mark the branch
added since its baseline commit (`MARKED ON THIS BRANCH`, an `added_mark` item in `--json`,
and `(marked on this branch)` in the pull-request comment), saying whether the baseline
commit's tree already held the function under the current languages and extensions
(`(held at the baseline commit)`) or the branch added it (`(new function)`). A mark that
only moved across a signature edit or rename is not listed, and the listing never changes
`verify`'s exit.

The pre-commit gate refuses a marked function once its ccn alone passes the mark;
`crapkit verify` fails any mark that rises. See [the commit-gate rule](#the-commit-gate-skips-marked-functions).
When upgrading, review [function identity](#same-line-function-identity) before
reseeding marks recorded by an older reader.

Default file: `crapkit-ratchet.tsv` at the repo root, settable with `[crapkit] ratchet_file`.
Commit it.

---

## What a mark is

```
# crapkit-stamp=2 lizard=1.24.0: crapkit-ratchet.tsv holds one stamp per scope, which crapkit 0.9.0 or later reads
# crapkit-keys=1
#scope	calc	analysis python=14; coverage coveragepy=2
#scope	web	analysis tsx=15 typescript=15; coverage istanbul=2
path	long_name	crap
calc/grade.py	classify( score , attempts , late , bonus )	66.0714
calc/report.py	render( rows , wide , totals , header )	56.0000
```

Comments carrying the metric and key-format stamps, a header, then one row per mark:
path, key name, CRAP to four decimals. Rows are sorted by that pair, so the file is
diffable and merge conflicts are local.

That is the form `ratchet seed` writes: each scope's stamp on a line of its own. The first
line names the file and the release that reads it, so crapkit 0.8.x, which cannot read this
form, refuses to judge or rewrite the file and names it. Each `#scope` line, sorted by scope
name, gives the analysis number of each of the scope's languages and its coverage mode:
`cc-only`, `no-lane`, or each coverage parser with its reader number.

crapkit 0.8.x wrote one stamp for the whole file, and crapkit still reads it; the next seed
rewrites it per scope. The header and the rows are the same in both forms:

```
# crapkit-analysis=13 lizard=1.24.0
# crapkit-keys=1
path	long_name	crap
calc/grade.py	classify( score , attempts , late , bonus )	66.0714
calc/report.py	render( rows , wide , totals , header )	56.0000
```

Rows containing delimiters use the shared [portable record encoding](portable-records.md).
Ordinary three-column rows retain their bytes.

Identity is `(path, key name)`, never the line number. Spans drift on every edit; names
survive.

### How the file is read

A shell can save the marks file in another encoding. PowerShell 5.1's `Out-File` with no
`-Encoding` writes UTF-16 behind a byte-order mark, `Out-File -Encoding utf8` puts a UTF-8
BOM in front, and an editor set to cp1252 saves `é` as the one byte 0xE9. Today's file, every
past revision `ratchet report` and `brief` read from git, and the three sides the merge driver
gets all read by one rule:

- UTF-16 when the file opens with a UTF-16 byte-order mark;
- else UTF-8, with a UTF-8 BOM dropped;
- each byte that fits neither reads as U+FFFD.

So `verify`, `ratchet report`, `brief` and the Claude Code advisory read such a file instead of
stopping. A name that held a replaced byte reads as `caf�( n )`, keys no function, and
costs that one mark only.

A command that rewrites the file (`ratchet seed`, `prune`, `move` and `merge`, `verify`'s
tighten, and both overrides) refuses at exit 3 when the read replaced a byte, because the
rewrite would save U+FFFD where the name was:

```
crapkit: crapkit-ratchet.tsv holds byte e9 at offset 120, which reads as U+FFFD, and rewriting the file would save U+FFFD in its place; save it as UTF-8 and rerun; file left unchanged
```

A command with nothing to change writes nothing and refuses nothing. A UTF-16 file is written
back as UTF-16, behind its own byte-order mark and in its own line ending, so the PowerShell
that saved it reads it the same way next time. `crapkit.toml` and `verify --baseline-tsv` keep
the strict rule and refuse a byte that is not UTF-8 by name: read as U+FFFD, it would be a
setting nobody wrote.

---

## Twins: one name, several functions

A file can give one name to more than one function. Python does it whenever a module holds
several dataclasses with a `__post_init__`, because a method's long name carries no class.
C does it whenever a platform shim forks on `#ifdef`, because both arms are textually
present. Neither is exotic; one repo reported three collisions.

**Each twin gets its own key.** The first keeps the bare name; the second is `name#2`, the
third `name#3`, counted in file order:

```
calc/iso_cost.py	__post_init__( self )	66.0714
calc/iso_cost.py	__post_init__( self )#2	30.0000
```

The ordinal, not the start line, because a line is invalidated by any edit above it and
would re-key marks nothing touched. Delete one twin and the rest renumber, which is honest:
they really are different functions now, and `prune` drops the key that no longer names one.

Before the ordinal, all of a file's twins shared `(path, long_name)`. One owned the key
and the rest were neither marked nor gated. For groups whose membership is unchanged,
twin #1 keeps the bare name and existing marks keep their meaning. Same-line callbacks
and callbacks recovered by a newer reader need the
[identity checks below](#same-line-function-identity) before their ordinals can be reused.

`analyze` prints one line per file naming the colliding names, so a `#2` in a marks diff
has an explanation:

```
crapkit: calc/iso_cost.py defines __post_init__( self ) more than once; each one takes its own ratchet key - the first as written, later ones suffixed #2, #3 in file order
```

One run names five such files at most, in path order, and counts the rest on one line:
`crapkit: ... and 1016 more file(s) define a name more than once`. The first run after
an analysis version change analyzes every file again, which on a large consumer repo
meant 1,021 notes before the cap.

To address one twin by hand, `brief` and `explain` take the same suffix:
`crapkit brief calc/iso_cost.py "__post_init__#2"`. A bare name still resolves, to the
worst twin: the one the queue ranks. `brief`, `explain` and the MCP tool
`get_function_history` all pick it, so the history and the mark each reports belong to
that twin, wherever it sits in the file. Twins whose CRAP is equal to 4 decimal places
resolve to the first in the file.

---

## A signature change keeps its mark

New in 0.9.0. A key holds the function's parameters, so a signature edit gives it a new key
that holds no mark. Before 0.9.0 the gates read that as new debt: `rescore --gate` exited 6
and the advisory said to mark the debt again. **A mark now follows its function through a
signature edit inside its file** when the old key has left the file and it is the one mark of
the function's bare name that did. Its CRAP is judged against that mark by the usual rule: at
or under it the function passes, above it the gates refuse it. Where a lane measures the scope,
`rescore --gate` reads that CRAP from the coverage the baseline run holds under the old key.

`ratchet seed` wrote `calc/grade.py classify( a , b ) 7.0000` in a cc-only scope at
ceiling 6, and the edit changed only the signature, to `def classify(a, b, c=None):`, at
ccn 7:

```
$ crapkit rescore calc/grade.py --gate
crapkit gate: calc/grade.py classify( a , b , c = None ) carries the mark 7.0000 recorded for classify( a , b ); a passing verify re-keys it, or run crapkit ratchet move --function calc/grade.py "classify( a , b )" "classify( a , b , c = None )"
rescore vs run 1 @ b3f1678eeff (coverage STALE, complexity fresh)
   ccn   cov     crap  remedy      function
     7     -      7.0  decompose   calc/grade.py:1  classify( a , b , c = None )  (coverage not measured)
gate: 1 changed function(s) judged, 0 over ceiling 6
$ crapkit verify
crapkit gate: calc/grade.py classify( a , b , c = None ) carries the mark 7.0000 recorded for classify( a , b ); a passing verify re-keys it, or run crapkit ratchet move --function calc/grade.py "classify( a , b )" "classify( a , b , c = None )"
verify OK @ 627b1606b2b vs baseline b3f1678eeff (2 changed files) ratchet: 0 dropped, 0 tightened, 1 re-keyed -> git add crapkit-ratchet.tsv
  changed files: calc/grade.py, crapkit-ratchet.tsv
  MARKED ON THIS BRANCH  calc/grade.py  classify( a , b ) 7.0 (held at the baseline commit)  [dirty]
  CHANGED  same     crap 7.0 -> 7.0  calc/grade.py:1  classify( a , b , c = None )  [dirty]
```

The line goes to stderr, once per carried function, and `check_gate`, `rescore --gate
--json` and `verify --json` list the function as a `carried` item
([agent JSON](agent-json.md#the-findings-list)). verify's `CHANGED` line pairs the edited
function with its baseline score under the old key, so the edit reads as one function at
7.0 before and after, not as one gone and one new. A second edit to ccn 8 passes the mark,
and every gate refuses it with no carried line.

**Twins never carry a mark, and neither does a name that several marks left or several
unmarked functions took.** The gate cannot say which function the mark belongs to, so it
pardons none, and the GATE line names every candidate key and the command that ends the
ambiguity:

```
crapkit ratchet move --function calc/grade.py "classify( a , b )" "classify( a , b , c = None )#2"
```

`ratchet move --function` ([Moving marks by hand](#moving-marks-by-hand)) writes the mark
under the key you name, and the carry is then an exact mark. Only a function over its
ceiling asks for a mark, so one at or under its ceiling prints no carried line.

---
<a id="the-commit-gate-skips-marked-functions"></a>
## The commit gate refuses a marked function whose ccn passed its mark

New in 0.4.0, and it decides which commits get refused. Read it before you seed a repo.

`hook-precommit` judges staged blobs. A blob carries no coverage, so the hook knows a staged
function's CRAP only as a range: from its ccn, the CRAP with every branch run, up to its CRAP
with none run, ccn^2 + ccn (ccn in a `coverage_optional` scope). For a function over its
ceiling that a `(path, key name)` mark covers, it holds that range against the mark at the
mark's 4 decimal places:

- The whole range at or under the mark: the function is not gated.
- The range across the mark: not gated either. Only coverage can say which side the CRAP
  sits on, and `verify` reads the coverage. When the function's ccn rose above its ccn at
  the diff base, or the base holds no function under its key, the hook names it in a warn
  block on stderr and still exits 0: the rise may have taken the CRAP past the mark. The
  diff base is HEAD, or with `--base REF` the merge base of REF and HEAD. A commit that
  adds a marked function, and a first commit, have no base ccn for it, so they warn too.
  Since 0.9.0.
- The ccn above the mark: CRAP is never under ccn, so the CRAP is past the mark at any
  coverage and the mark rose. The hook refuses the commit with exit 6. Since 0.9.0;
  through 0.8.1 it passed any marked function whatever its ccn.

The functions it passes without a warn are counted on one stderr line, never a list. A
comment edit leaves the ccn where the base had it, and a ccn that fell can only lower the
CRAP, so both stay on this line:

```
crapkit gate: 1 staged function(s) carry a ratchet mark and were not gated - `crapkit verify` fails a mark that rises
```

The three gates read the file differently:

| Gate | What it holds | What a mark does there |
|---|---|---|
| `hook-precommit` | a staged blob: ccn, no coverage | skips the function while its **ccn** sits at or under the mark, and warns on stderr when that ccn rose since the diff base; a ccn above the mark is **exit 6** |
| `rescore --gate` | a scored row: ccn and CRAP | skips the function **at or under** the recorded value |
| `verify` | a full run | skips a touched function **at or under** the mark, as `rescore --gate` does; above the mark it is **exit 6** when the diff touched the function and **exit 7** when it did not |

On the demo repo (`tools/demo` in the crapkit repo), seeded, with the hook installed:
`read_row` carries the mark 7.3333, at ccn 6 with 67% of its branches run. Two more
branches take it to ccn 8, so its CRAP is at least 8 however the tests run it:

```
$ crapkit ratchet seed
crapkit-ratchet.tsv: added 3, tightened 0 - 3 mark(s) vs run 1 (f9dd0c270ae)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`

$ git commit -m "read two more fields"
crapkit gate: 1 staged function(s) rose past their ratchet mark:
  ccn   8  calc/parse.py:16  read_row( line , cols )  mark 7.3333
bring each one's ccn back to its mark or under it (a mark only falls, so no commit raises it).
EXIT=1
```

The hook exits 6 and git reports 1. Each row names the function's ccn, its place, its
handle (`#2` for a second twin) and the mark at its 4 places. The fix is in the code: no
seed raises a mark, so take the ccn back to the mark or under it. Moving the three defaults
into a helper of their own takes `read_row` back to ccn 5, and the next commit goes through.

A rise whose ccn stays at or under the mark gets a warn instead. In another repo,
`classify` carries the mark 110.0000 at ccn 10, and no test reaches it, so the mark is its
untested CRAP, 10^2 + 10. Two more branches take it to ccn 12: its CRAP now sits somewhere
from 12 to 156, across the mark, and its ccn rose from 10. Edit, commit, read the warn,
run `verify`:

```
$ git commit -m "take ten more points off a fifth attempt"
crapkit gate: 1 staged marked function(s) rose in ccn and may pass their ratchet mark; `crapkit verify` judges them with coverage:
  ccn 10 -> 12  calc/grade.py:1  classify( score , attempts , late )  mark 110.0000
[main 9d3e094] take ten more points off a fifth attempt
 1 file changed, 4 insertions(+)
EXIT=0

$ crapkit verify
warning: 4 changed line(s) have no coverage
  uncovered calc/grade.py:11
  uncovered calc/grade.py:12
  uncovered calc/grade.py:13
  uncovered calc/grade.py:14
verify FAILED @ 9d3e0949f88 vs baseline 1ebf9a01311 (2 changed files)
  changed files: calc/grade.py, crapkit-ratchet.tsv
  GATE  crap    156.0  ccn  12 cov 0%  calc/grade.py:1  classify( score , attempts , late )  -> decompose
  RATCHET  calc/grade.py  classify( score , attempts , late ): 110.0 -> 156.0
  findings: 2 committed / 0 dirty (uncommitted edits and untracked files)
EXIT=6
```

The commit went through: the warn changes no exit code. Each row names the ccn at the base
(`new` where the base holds no function under the key), the staged ccn, the place, the
handle and the mark. A function the warn names leaves the count line. The warn is the
moment to add tests that run the new branches, or to decompose, before `verify` judges the
CRAP with coverage. Here no test runs `classify`, so its CRAP is 156 and `verify` refuses.

The ratchet check in `verify` is unchanged: it still compares the numbers, and it is still
where a real regression is caught. Its gate reads a mark the way `rescore --gate` does
(#29): an edit inside a marked function that leaves it at or under its mark is the debt
the repo signed for, not a new violation; push it past the mark and both checks fire.

Both halves, on a repo whose `classify` carries the mark 51.5698. A comment added inside
it moves nothing, so step 3 and step 5 both pass:

```
$ crapkit rescore calc/grade.py --gate
rescore vs run 2 @ 4a06338604a (coverage STALE, complexity fresh)
   ccn   cov     crap  remedy      function
    13   39%     51.6  decompose   calc/grade.py:1  classify( score , attempts , late , bonus )
     5   62%      6.3  add-tests   calc/grade.py:25  summarize( rows , wide , totals , header )
EXIT=0

$ crapkit verify
verify OK @ 4a06338604a vs baseline 4a06338604a (1 changed files)
  changed files: calc/grade.py
EXIT=0
```

Two more branches in the same function push it past 51.5698, and both refuse:

```
$ crapkit rescore calc/grade.py --gate
crapkit gate: 1 rescored function(s) exceed the CRAP ceiling of 6:
  GATE  crap     83.0  ccn  17 cov 39%  calc/grade.py:1  classify( score , attempts , late , bonus )  -> decompose
EXIT=6

$ crapkit verify
verify FAILED @ 4a06338604a vs baseline 4a06338604a (1 changed files)
  changed files: calc/grade.py
  GATE  crap     76.6  ccn  17 cov 41%  calc/grade.py:1  classify( score , attempts , late , bonus )  -> decompose  [dirty]
  RATCHET  calc/grade.py  classify( score , attempts , late , bonus ): 51.5698 -> 76.6293  [dirty]
  findings: 0 committed / 2 dirty (uncommitted edits and untracked files)
EXIT=6
```

Both findings are on one function and the verdict is **6**, because 6 beats 7. Exit 7 is
what is left for a function the diff never touched, which is the case further down under
[How `verify` uses the ratchet](#how-verify-uses-the-ratchet). `hook-precommit` lets that
commit through: ccn 17 sits under 51.5698, so the range 17 to 306 straddles the mark, and
only the coverage `verify` reads can settle it. Its ccn rose from 13, so the hook warns
about it, as it warned about the other `classify` above.

The pass on a straddling range is deliberate. Before 0.4.0, a comment added inside a marked function
refused the commit: on a repo carrying 40,303 marks a seeded tree could not be touched, while `rescore --gate`
on the same tree passed. The advisory hook `crapkit claude-hook` holds the edited file's range against the
mark by the same rule, its ccn read against HEAD's: a ccn past the mark draws its marked block, a ccn rise
across the mark its warn block, and the rest stays silent, so a session of green advisories no longer ends at a red commit.

A mark that carried through a signature edit ([A signature change keeps its
mark](#a-signature-change-keeps-its-mark)) pardons on both hooks the way an exact mark does,
since 0.9.0. `hook-precommit` prints the carried line once on stderr, beside the count line
that still counts the function, and `claude-hook` stays silent. The probe from that section,
committed after the signature edit:

```
$ git commit -m "classify takes an optional c"
crapkit gate: calc/grade.py classify( a , b , c = None ) carries the mark 7.0000 recorded for classify( a , b ); a passing verify re-keys it, or run crapkit ratchet move --function calc/grade.py "classify( a , b )" "classify( a , b , c = None )"
crapkit gate: 1 staged function(s) carry a ratchet mark and were not gated - `crapkit verify` fails a mark that rises
```

A carried function whose ccn rose is held to the carried mark, and its base ccn is read
under the key the mark was recorded under. A refusal or a warn row names that key after the
mark, on both hooks:

```
  ccn   8  calc/grade.py:1  classify( a , b , c = None )  mark 7.0000 (carried from classify( a , b ))
```

`CRAPKIT_OVERRIDE_REASON` on that refusal keeps the mark under its old key and value, and
adds no mark under the new key. Twins, or several candidates for one bare name, carry
nothing: `hook-precommit` exits 6 and `claude-hook` exits 2, and under the function's row
each prints the sentence that names every candidate key and the `ratchet move --function`
command that ends the ambiguity. Run that command, and the next commit judges the function
under its own mark.

---

## Seeding

Seeding is how a legacy repo gets a ratchet. It records today's over-target functions as
accepted debt, so from then on the gate judges your edit instead of the repo's history.

```
$ crapkit coverage
run 1 @ 549e0ccdcdf: 3 functions scored: 2 measured / 1 untested, 2 over ceiling 6, CRAP load 124.07, grade F
-> next: crapkit worklist

$ crapkit ratchet seed
crapkit-ratchet.tsv: added 2, tightened 0 - 2 mark(s) vs run 1 (549e0ccdcdf)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`
```

`seed` marks every function over its scope ceiling from the latest full run, at its current
score. It is idempotent, and it can only lower: rerunning after an improvement reports
`tightened`, never `added`. Its last line names the next two steps: commit the marks file,
then run `crapkit verify`, whose pass is the repo's first passing verdict. Because that
baseline commit predates the marks file, the first `verify` after a seed lists each seeded
mark as added with `(held at the baseline commit)`, meaning the baseline commit's tree
already held the function under the current languages and extensions (for example legacy
debt seeded at adoption or exposed by a new scope extension). A seed from a run
another crapkit version measured prints no such line, because verify refuses the stamp it
signed; its own line names the run that restamps the marks
([the metric stamp](#the-metric-stamp)).

**A carried function counts as marked.** After a signature edit
([A signature change keeps its mark](#a-signature-change-keeps-its-mark)), seed reads the mark
the function carries as its own and adds no second one: the probe prints `added 0, tightened 0`.
At or over the mark nothing moves. Under it, seed moves the mark to the function's key at the
lower value, and the line adds `, re-keyed 1` only then:

```
$ crapkit ratchet seed
crapkit-ratchet.tsv: added 0, tightened 1, re-keyed 1 - 1 mark(s) vs run 2 (e34265226a3)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`
```

A function whose carry keys refused gets no mark, outside a coverage flip: a new one at today's
CRAP would let seed and prune swap signed debt for a mark that rose. seed prints the kept-marks
line [prune prints](#pruning-and-renames); `ratchet move --function`, then seed, ends it.

**New functions require `--reason TEXT`.** Once a marks file has been committed, `ratchet
seed` checks every mark it would add against the **reference commit**: the marks file's
newest commit. With no committed marks file (the first seed at adoption) every function
counts as held, so the 60-second start and quickstarts still run `crapkit ratchet seed` with
no flag. Functions the reference commit already held under the current languages and
extensions (legacy debt exposed by a new scope or extension), and functions `keys` carries
across a signature edit, also count as held and need no reason. For any added mark on a
function the reference commit did not hold, `ratchet seed` never prompts and refuses with
exit 3, listing one `path key_name mark` line per function and the `--reason TEXT` flag,
leaving both files unchanged. `--reason` is accepted by `seed` only (other ratchet actions
exit 3 naming `seed`); a blank reason or one containing a tab or newline exits 3 before any
write. Passing `crapkit ratchet seed --reason TEXT` writes the marks and appends one row per
new-function mark (never for held functions) to `crapkit-reasons.tsv` beside the marks file:
tab-separated with header `path`, `long_name`, `crap`, `reason`, `date` (UTC `YYYY-MM-DD`),
UTF-8 with LF line endings, sorted by `(path, long_name)`. Existing rows stay, rewriting
with no change leaves the file byte-identical, and a sidecar saved with CRLF or a UTF-16 BOM
reads and is rewritten as UTF-8 with LF on the next write. `verify`'s `MARKED ON THIS
BRANCH` line, `verify --json`'s `added_mark.reason` field and the pull-request comment then
quote that reason.

**Seed once, early.** Skipping it means a legacy repo's existing debt carries no marks, so
the ratchet check has nothing to compare and coverage rot on untouched code goes unnoticed.
`verify` still gates the diff, but the standing debt is unprotected. Since 0.5.1 every
verify counts that gap: `warning: N function(s) over the ceiling carry no ratchet mark
(<first three, each as path and function>), so a rise on them (coverage loss included) passes
unseen; record them with `crapkit ratchet seed`` on stderr, and `unmarked_over_target` in
`--json`. Since 0.8.1 the line names the first three functions and counts the rest as `and N
more`. It fires no exit code and is
silent at zero, which is the state of a repo with no debt and of one seeded in full: a
header-only marks file is not a mistake, it says nothing is over the ceiling.

`ratchet seed` needs a **trusted** run in the store:

```
$ crapkit ratchet seed            # no store at all
crapkit: no snapshot in /repo - run `crapkit coverage` first
EXIT=1

$ crapkit ratchet seed            # inventory ran, but no lanes ever did
crapkit: no trusted full run to work from - run `crapkit coverage` first (failed verifies and hook runs never serve as baselines)
EXIT=1
```

### Repairing one scope: `--scope`

`seed` signs each scope with the stamp the run it read recorded for that scope, so the first
seed after an upgrade rewrites a single-number file in the per-scope form. When verify names
one scope whose rules moved, `ratchet seed --scope NAME` repairs that scope alone. It rewrites
the marks whose paths the config places in NAME and NAME's `#scope` line, and leaves every
other scope's line and marks byte for byte as they were. After `crapkit coverage` wrote run 9:

```
$ crapkit ratchet seed --scope web
crapkit-ratchet.tsv: scope web: added 0, tightened 1 - 6 mark(s) vs run 9 (4f1c2a7b9d0)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`
```

A mark rises only on one move: the scope's coverage flips from `cc-only` or `no-lane` to a
coverage reader. Its marks, refused twins' too, then take the run's values, and the line counts the rises:

```
$ crapkit ratchet seed --scope web
crapkit-ratchet.tsv: scope web: added 0, tightened 0, raised 2 (first web/ui.ts render 12.0000 -> 18.5000) - 6 mark(s) vs run 9 (4f1c2a7b9d0)
```

Any other move (an analysis or reader number, lizard, a renamed scope, another coverage
change) keeps "marks only fall": the seed leaves a mark the run scores higher where it was,
and verify fails that function with exit 7. Accept that rise the way [Overrides and the audit
trail](#overrides-and-the-audit-trail) says: `crapkit verify --override` grants no ratchet
regression and names the escape, so raise the mark by hand to the value verify prints and
commit it where a reviewer sees it. A seed that moves no stamp raises nothing either.

`--scope` is seed's alone; prune, merge, move and report refuse it. seed refuses, with exit 3:
a scope name the config does not declare (the refusal lists the configured scopes); a run
that recorded no stamp per scope, or none for NAME (run `crapkit coverage` first); a run
that measured NAME under other rules than this crapkit runs, since verify would refuse the
line it signs (the refusal names a run this crapkit measured); and a marks file whose lizard
version this crapkit does not run. The file records one lizard version for every scope and a
scoped seed keeps it, so for a lizard move verify names the plain `crapkit ratchet seed`,
which signs every scope, and `--scope` refuses and names that seed:

```
$ crapkit ratchet seed --scope web
crapkit: ratchet seed --scope web refused: crapkit-ratchet.tsv records lizard 1.24.3 and this crapkit runs lizard 1.24.0; one lizard version signs every scope and a scoped seed keeps the file's, so verify would refuse the marks again; run `crapkit ratchet seed`, which signs every scope
EXIT=3
```

`--scope web --baseline 7` seeds web from run 7.

### Seed and prune pick the run verify picks

Since 0.4.5 both actions run `verify`'s own baseline rule, not a weaker one that agrees with
it most of the time. Two clauses, in order, and since 0.9.0 a third about dirty runs.

**Trusted** means what it means for `verify`: a `coverage` run, or a `verify` run whose
verdict passed. A failed verify can carry the scores of a red tree, and a `partial` run
measured a fraction of the suite, so seeding from either would sign debt at values `verify`
refuses as a comparison point.

**A trusted run a failed verify stands in front of is refused too.** That failure recorded
findings against a tree; signing marks off anything newer moves the comparison point past
them, and no verify looks at them again. Only a passing verify clears it.

That second clause is the one that changed. A `coverage` run taken after a failed verify is
trusted, and seed used to take it. Here run 1 is a `coverage`, run 2 a verify that failed,
run 3 the fresh `coverage` somebody ran to move on. Both actions walk back to run 1:

```
$ crapkit ratchet seed
crapkit-ratchet.tsv: added 0, tightened 0 - 2 mark(s) vs run 1 (964eaf2ad80), skipped failed verify run 2 and the newer run 3 (pass `--baseline 3` to read it)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`

$ crapkit ratchet prune
crapkit-ratchet.tsv: pruned 0, followed 0 rename(s) - 2 mark(s) vs run 1 (964eaf2ad80), skipped failed verify run 2 and the newer run 3 (pass `--baseline 3` to read it)
```

The clause names the failed verifies and the newest run they stand in front of, with the flag
that reads it. The ordinary line is unchanged when nothing was skipped. `crapkit verify` on
that store lands on run 1 too, and says so on stderr:

```
$ crapkit verify
warning: run 3 is not the baseline: verify run 2 FAILED with 1 finding(s) and no passing verify has cleared it since - measuring against run 1 @ 964eaf2ad80 instead, so those findings stay visible. Fix them, or pass `--baseline 3` to accept the newer run deliberately.
verify OK @ 964eaf2ad80 vs baseline 964eaf2ad80 (0 changed files)
```

Three commands, one run ([the trusted baseline](../README.md#the-trusted-baseline)).

When the failure stands in front of every trusted run there is, both refuse rather than
signing anything:

```
$ crapkit ratchet seed
crapkit: no run to work from: verify run 1 FAILED with 1 finding(s), nothing older is left to work from, and a fresh `crapkit coverage` would only be refused the same way - fix the findings and let a verify pass
EXIT=1
```

The line says why a fresh `coverage` is not the escape: the new run would be refused by the
same rule. Fix the findings, or accept a newer run by name with `crapkit verify --baseline
ID` and let that verify pass. A store whose only run is the failed verify, such as a fresh
clone whose first `verify --baseline-tsv` failed, gets the same line before any `coverage`
has run, since that run would stand behind the same failure.

**A run that measured uncommitted edits is passed over too.** A `coverage` or `verify` run
records `dirty` when a file it scored held other bytes than HEAD: an uncommitted edit, or a
new file staged but not committed. Its commit is HEAD's sha, so without the flag its numbers
read as HEAD's, and seed would sign marks for bytes no commit holds. verify, seed and prune
pass a dirty run over, read the newest clean one, and print one warning that names it. Here
run 1 measured HEAD and run 2 measured an uncommitted edit on top of it:

```
$ crapkit ratchet seed
warning: run 2 measured uncommitted edits, so it is not the baseline - using run 1 @ 549e0ccdcdf instead. Commit and run `crapkit coverage` for a run of the commit, or pass `--baseline 2` to use run 2 deliberately.
crapkit-ratchet.tsv: added 2, tightened 0 - 2 mark(s) vs run 1 (549e0ccdcdf)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`
```

To use the dirty run on purpose, name it: `crapkit ratchet seed --baseline 2`, `crapkit ratchet
prune --baseline 2` or `crapkit verify --baseline 2` read it with no warning
([naming the run](#naming-the-run-to-seed-from)). When every trusted run behind HEAD is dirty,
all three refuse with the same line, which ends `no clean run is left to use` and names the
same two ways out. The flag compares git blob ids, so a touched file and a CRLF checkout
under `core.autocrlf` hold HEAD's blob and leave a run clean, and so do uncommitted files no
scope scores, such as the crapkit.toml and .gitignore that `init` writes. A file git does not
track is not scored, so it leaves a run clean too.

The taint rule comes first: a dirty run behind a failed verify gets both warnings, this one
and the one above that names the failure. A dirty `verify` that passed still answers the
failures before it, as any passing verify does.

### Naming the run to seed from

`crapkit ratchet seed --baseline ID` and `crapkit ratchet prune --baseline ID` read run ID
instead of the run verify would pick. It is the same audited act as `crapkit verify
--baseline ID`, admitted by the same rule, so a failed verify, a hook run, a partial run or an
inventory run is refused in the same words:

```
$ crapkit ratchet seed --baseline 2
crapkit: run 2 is a failed verify and cannot serve as a baseline; trusted runs: 1, 3; pass `--baseline 3` for the newest
EXIT=1
```

A named run skips nothing, so its line carries no clause. The other ratchet actions read no
run and refuse the flag.

Naming matters most when the pinned run cannot be read at all. A run stored before crapkit
recorded where same-line functions sit holds twins no key can tell apart, and seed and prune
refuse it. The refusal names that run, the failed verify that pins it, and the command that
leaves it:

```
$ crapkit ratchet seed
crapkit: ambiguous legacy function identity in src/a.ts: (anonymous) in run 1; seed reads run 1 because verify run 2 FAILED after it and no verify has passed since, so a fresh `crapkit coverage` alone changes nothing; pass `--baseline 3` to read run 3
EXIT=5
```

On the newest run, which a fresh `coverage` run does replace, the refusal keeps its old
advice: `refresh analysis before selecting or comparing these functions`. When the marks also
carry an older metric stamp, the way out is the same name; see
[the metric stamp](#the-metric-stamp).

The named run can then meet a marks file written before the key stamp. That file keeps the
start-only key format while any of its marks names a function the run lacks, and the format
cannot key two functions that start on one line. So seed refuses to add a mark for either
and names the prune that drops the marks the run lacks:

```
$ crapkit ratchet seed --baseline 3
crapkit: crapkit-ratchet.tsv: 1 mark(s) name functions run 3 does not hold, first src/gone.ts: gone( ), so the file keeps the start-only key format, which cannot key the same-line twins in 1 group(s) this seed would mark, first src/a.ts: (anonymous); run `crapkit ratchet prune --baseline 3` first, then seed again: prune drops those marks and seed then writes the positioned keys
EXIT=3
```

After the prune every mark names a function run 3 holds, and the seed writes
`# crapkit-keys=1`; see [same-line function identity](#same-line-function-identity).

---

## The metric stamp

Scores measured under different rules are not comparable. The file's first lines record the
rules behind the numbers: the lizard version, and for each scope the analysis number of each
of its languages and its coverage mode (cc-only, no lane, or the reader number of each parser
its lanes use). crapkit writes only this form; a file 0.8.x wrote holds one analysis number.
Before any lane runs, verify places each mark in the scope the config gives its path and
compares each scope that holds marks with what this crapkit runs. It refuses naming only the
scopes whose rules moved, so a raise in one language's analysis or in one coverage reader
leaves the marks of every scope that does not use it alone. A mark no scope claims counts
toward no scope.

| What moved in a scope that holds marks | Behavior |
|---|---|
| Nothing | Compare normally. A scope with no marks never refuses. |
| `analysis`: one of its languages' numbers | **Refused**, exit 3: names the scope and the language, old number to new; run `coverage`, then `ratchet prune`, then `ratchet seed --scope NAME`. |
| `reader`: the reader number of one of its lanes' parsers | **Refused**, exit 3, the same way, naming the parser. |
| `lizard`: the lizard version | **Refused**, exit 3: every scope that holds marks is named. |
| `coverage`: its mode, from cc-only or no lane to a parser, back, or to another set of parsers | **Refused**, exit 3: names the old mode and the new one. |
| `unstamped`: the scope has no recorded stamp, which is how a renamed scope reads | **Refused**, exit 3: names the new name. The old name, gone from the config, refuses nothing. |
| A language the scope added or dropped | Compare normally. Functions in an added language show as unmarked until the next seed. |
| Newer: a newer crapkit wrote the marks (a higher number than this one runs) | **Refused**, exit 3: upgrade this install. `ratchet seed` and `ratchet prune` refuse these marks too. |

A file 0.8.x wrote holds one number and no coverage mode. Each scope that holds marks reads
that number for each of its languages, and its mode is inferred from its lanes now: a
coveragepy or istanbul lane counts as measured by that reader, the only two 0.8.x read; a
scope whose lanes all use another parser counts as cc-only, so it reads as the move to
measured; a scope with no lane counts as cc-only. verify then warns once, on stderr, naming
the scopes whose mode it inferred. There is nothing to do: the next seed or passing verify
records each scope's mode. A file with one number and no marks at all compares as one value,
and the first passing verify converts it too. A file with no stamp at all warns, then applies
the function-identity checks below; anonymous JavaScript/TypeScript marks need reader proof. A cc-only scope that gains a lane takes the steps in [Turning a cc-only scope into a measured one](upgrading.md#turning-a-cc-only-scope-into-a-measured-one).

A repo with an `api` scope in Python and a `web` scope in TypeScript, after a release raises
Python's analysis number:

```
$ crapkit verify
crapkit: ratchet marks were recorded under [crapkit-stamp=2 lizard=1.24.0] in crapkit-ratchet.tsv, and the rules have moved since in 1 scope(s): api (python analysis 13 to 14) - CRAP scores are not comparable across metric versions; run `crapkit coverage`, then `crapkit ratchet prune`, then re-baseline with `crapkit ratchet seed --scope api`
EXIT=3
```

A team upgrades one member at a time, so the other direction is the common one. A teammate
on the newer release re-seeded and committed the marks, and your crapkit, the Action pinned
one tag behind, or a pre-commit `rev` left at the old tag, runs the older analysis numbers:

```
$ crapkit verify
crapkit: ratchet marks were recorded under [crapkit-stamp=2 lizard=1.24.0] in crapkit-ratchet.tsv, and the rules have moved since in 1 scope(s): api (python analysis 15 to 14) - the marks come from a newer crapkit than this install; upgrade it to the version that wrote them (the CLI, the Action's `uses:` pin and the pre-commit `rev` alike) rather than re-seed, which would restamp the team's marks backwards and make every upgraded teammate's verify refuse them
EXIT=3
```

crapkit asks for that upgrade from 0.8.1 on. A 0.8.0 reader meeting 0.8.1's marks prints the
older line, which asks for a seed; upgrade that reader instead. 0.8.x refuses a per-scope file
by name, as [Upgrading](upgrading.md#the-first-seed-writes-one-stamp-per-scope) shows.

The versions compare as numbers, so lizard 1.9.0 is older than 1.24.0. Only an analysis or a
reader number marks a newer release. crapkit pins lizard exactly, so marks a newer lizard stamped, which a
release that let lizard float (0.8.1 and earlier) writes, ask for `coverage`, `ratchet prune`
and `ratchet seed` like older marks. Seed and prune refuse marks a newer crapkit stamped: a seed
would restamp them backwards, and a prune would drop every mark whose function the older reader
names differently. A team going back to an older release restores its marks from git history.

```
$ crapkit verify
warning: crapkit-ratchet.tsv carries no metric stamp (written before stamping) - run `crapkit coverage`, then `crapkit ratchet prune`, then re-baseline with `crapkit ratchet seed` to stamp it
verify OK @ 525a3276065 vs baseline 525a3276065 (1 changed files) ratchet: restamped -> git add crapkit-ratchet.tsv
  changed files: crapkit-ratchet.tsv
EXIT=0
```

Every write to the marks file sets the stamp by where its numbers came from, and none builds a new single-number line. A write of numbers this crapkit measured signs one stamp per scope, so the first passing verify under 0.9.0 converts a 0.8.1 marks file with no reseed:

| Write | Stamp it leaves |
|---|---|
| `ratchet seed` | The stamps the run it read recorded, or with `--scope NAME` that scope's alone. The only write that signs a run's stamps. |
| `verify`'s tighten, `verify --override` | The running per-scope stamp. A file with no stamp, and a single-number file whose number this crapkit runs, convert: verify prints `restamped` when no mark moved. A marked scope whose rules moved, or a single-number file with an older number, refuses before the lanes run, and an override refuses before its alert and audit row. The tighten creates no file; an override's grant creates one under the running per-scope stamp. |
| The pre-commit hook's override, `ratchet prune` | Every recorded stamp line, verbatim: neither adds a measured number, so a single-number file keeps its one line and a file with no stamp stays without one. A marks file either one creates takes the running per-scope stamp; prune's holds no mark. |
| `ratchet move`, the merge driver | `move` keeps every recorded line, and refuses a marks file that is not there. The merge driver merges the three sides' stamps scope by scope, as [the git merge driver](#the-git-merge-driver) says. |

Seed and prune run their identity checks first. An upgrade that changes which functions a
reader finds needs a reviewed mapping first; fresh coverage alone cannot supply it. See
[same-line function identity](#same-line-function-identity). The merge driver writes the
stamps both sides already shared, so two legacy sides stay legacy.

Upgrading lizard or the analysis version changes the running metric, so the next comparison
refuses existing marks. Run `crapkit coverage` first, then `ratchet seed`: a seed from a run
the older version measured signs the older metric, and verify keeps refusing. The seed line
says so, and prune's line names the run's metric the same way:

```
$ crapkit ratchet seed
crapkit-ratchet.tsv: added 0, tightened 0 - 2 mark(s) vs run 9 (4a06338604a); run 9 measured scope src under [lizard=1.24.0 analysis python=9; coverage coveragepy=1], not this crapkit's [lizard=1.24.0 analysis python=10; coverage coveragepy=1], so verify refuses these marks until a fresh `crapkit coverage` and another seed
```

A run that recorded no metric per scope, as every run 0.8.x stored, vouches for none, and seed refuses it:

```
$ crapkit ratchet seed
crapkit: ratchet seed: run 3 recorded no metric per scope (its analysis, lizard and coverage rules), so the marks it measured cannot be stamped; run `crapkit coverage` and seed again
EXIT=3
```

A failed verify can leave that remedy with nothing to work on. Seed reads the run verify would
pick, and after a failed verify that is the run before the failure until a verify passes
([seed and prune pick the run verify picks](#seed-and-prune-pick-the-run-verify-picks)). A
fresh `coverage` run sits behind the failure too, so seed reads the old run again and keeps
its old stamp. Name the newer run instead. A plain `crapkit verify` on such a store says so
at the end of its refusal: `a failed verify in this store pins a plain seed to an older run,
and seed's line then names the newer run to read instead`. The taint warning printed above
the refusal names that run and the flag that reads it. The refusal leaves the id out on
purpose: the Action quotes the refusal in a pull request comment, where a run id from the
runner's store names nothing, and on a runner that keeps its workspace that run was the pull
request's own head, whose seed would sign the failed verify's findings as the new ceiling.
`crapkit verify --baseline ID` names run ID, since you named it and verify reads
`--baseline` before it checks the stamp:

```
$ crapkit verify --baseline 12
crapkit: ratchet marks were recorded under [crapkit-analysis=9 lizard=1.24.0] in crapkit-ratchet.tsv, and the rules have moved since in 1 scope(s): src (python analysis 9 to 10) - CRAP scores are not comparable across metric versions; re-baseline from run 12 with `crapkit ratchet seed --scope src --baseline 12`
EXIT=3
```

`crapkit ratchet seed --baseline 12` stamps run 12's metric, and the next verify runs. When
the named run was measured under another metric too, the refusal asks for a `coverage` run
first and a seed from the run it writes. A plain seed on the pinned run says the same at the
end of its line: it names the newer run this crapkit measured to pass to `--baseline`, or asks
for a `coverage` run and its id, instead of a fresh `coverage` and another seed. Once the
marks carry a newer stamp than the pinned run, a plain seed or prune refuses them and writes
nothing: the seed would restamp them under the older metric, and the prune would drop every
mark whose function the older reader names differently. The refusal names the same run:

```
$ crapkit ratchet prune
crapkit: ratchet prune refused: crapkit-ratchet.tsv was recorded under [crapkit-analysis=11 lizard=1.24.0] and run 1 under the older [crapkit-analysis=10 lizard=1.24.0]; this prune would drop every mark whose function the older reader names differently, as if its code were gone; pass `--baseline 3` to read run 3
EXIT=3
```

Reseeding from a fresh run can update compatible marks; changed function membership needs
the identity review below first.

### Analysis version 8: a re-seed that only restamps

This historical transition changed analysis version 7 to 8. The verify refusal quoted
above belongs to that upgrade; the current reader uses version 17, and a 0.9.0 crapkit
reads the file below as a single-number file. Follow [Upgrading](upgrading.md) for current
saved-state checks. In the older transition, reseeding from a fresh coverage run updated the stamp as follows:

```
$ crapkit ratchet seed
crapkit-ratchet.tsv: added 0, tightened 0 - 2 mark(s) vs run 9 (4a06338604a)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`

$ head -1 crapkit-ratchet.tsv
# crapkit-analysis=8 lizard=1.24.0
```

What version 8 changed is one rule: shell cognitive complexity now nests, because `fi`,
`done` and `esac` close a level. A 4-deep `if` in a `.sh` file reads 10, the way it does in
every other language crapkit scans, instead of 4. So **cognitive numbers move in shell
files and nowhere else, and ccn does not move at all.** CRAP is built from ccn and coverage,
so the marks themselves land where they landed before; the re-seed from a run measured under
version 8 is the stamp catching up, not a repricing of the debt.

A repo with no shell in it still has to re-seed. The stamp records the rules the numbers
were measured under, not which of them a given file exercised.

---

## Pruning, and renames

`prune` drops marks whose function left the latest run, and nothing else drops
them. Absence alone is not proof the code left: an exclude glob or a lane outage removes rows
too, and the per-verify update keeps stale entries rather than erasing an audited override's
only diff-visible record. Running `prune` is you confirming.

```
$ crapkit ratchet prune
crapkit-ratchet.tsv: pruned 0, followed 2 rename(s) (calc/grade.py -> calc/grading.py) - 2 mark(s) vs run 11 (7d09097ea8a)
```

**A signature edit re-keys instead of dropping.** A mark whose key no function holds is not
code that left when a signature edit carried it
([A signature change keeps its mark](#a-signature-change-keeps-its-mark)): prune moves it to the
function's key at its recorded value. After the probe's edit and `crapkit coverage`:

```
$ crapkit ratchet prune
crapkit-ratchet.tsv: pruned 0, followed 0 rename(s), re-keyed 1 - 1 mark(s) vs run 2 (e34265226a3)
```

The file then holds `calc/grade.py classify( a , b , c = None ) 7.0000`; 0.8.1 printed
`pruned 1` here and dropped the signed debt. `, re-keyed N` prints only when N is above 0.

**A mark no single function carries stays.** Twins, or a name that several marks left or
several unmarked functions took, leave the carry unable to say which function a mark belongs
to. prune keeps those marks and prints one line per file, and seed prints the same line:

```
crapkit-ratchet.tsv: kept 2 mark(s) in calc/grade.py that no single function carries: classify( a , b ), classify( a , c ); run crapkit ratchet move --function calc/grade.py OLD NEW
```

Run that command with a kept mark as OLD and the function it belongs to as NEW
([Moving marks by hand](#moving-marks-by-hand)); the next prune prints no such line. A mark
with no unmarked function of its bare name left in its file is code that left, and prune
drops it.

**A rename follows instead of dropping.** Before pruning, crapkit asks git for renames since
the store's first run and re-paths any mark that meets all three conditions:

1. The function is gone from its recorded path.
2. git calls that path renamed.
3. At the destination its key name names a function, or a function of its bare name could
   carry it: a carry prune then re-keys, or an ambiguous one prune keeps.

A *copy* fails condition 1 (the source survives), so a copy never moves a mark. Before and
after `git mv calc/grade.py calc/grading.py`:

```
calc/grade.py	audit( rows , strict , cap , floor , verbose )	132.0000
calc/grading.py	audit( rows , strict , cap , floor , verbose )	132.0000
```

The count is marks, and the parenthesis names the renames they followed, `old -> new`, up
to three and then `and N more`. A rename plus a signature edit follows, then re-keys, in one
run: `pruned 0, followed 1 rename(s), re-keyed 1 (calc/grade.py -> calc/grading.py)`. A heavy
edit that git no longer calls a rename leaves the mark at its old path, and prune drops it.
A marks file with no `# crapkit-keys=1` line proves no carry, so prune follows and keeps only
the marks whose own key a function holds, as 0.8.1 did.

When `crapkit-reasons.tsv` sits beside the marks file, `prune` keeps it in step: dropping a
mark drops its reason row, and following a file rename re-paths the row to the new path. A
passing `verify` tighten updates `crapkit-reasons.tsv` the same way, re-keying a carried
mark's row and dropping the row of a repaid mark. Neither creates `crapkit-reasons.tsv` when
it is absent.

### When the first run's commit is gone

The rename diff starts at the store's first run, so git has to hold that commit. A clone
can lack it: a depth-1 CI checkout with `.crapkit` restored from a cache, a `rebase -f
--root` followed by gc, or a first run taken on a feature branch that was squash-merged,
deleted and collected. prune then reads renames from the oldest run whose commit the clone
does hold, and says so on stderr:

```
note: run 1's commit 35f524b3f89 is not in this clone, so renames were followed from run 2 (647bfd3173c), the oldest run whose commit it holds
```

A marked file that left the checkout before that run is one git cannot account for: it
may have been renamed or deleted. prune refuses with exit 4 and writes nothing, naming the
commit, the files and the fetch:

```
$ crapkit ratchet prune
crapkit: ratchet prune: run 1's commit 35f524b3f89 is not in this clone, so git cannot say whether src/old.py was renamed or deleted, and prune would drop the marks there as repaid debt; this shallow clone does not hold it: set fetch-depth: 0 on the checkout or run git fetch --unshallow, then prune again; nothing was written
EXIT=4
```

In a full clone the fix is `git fetch origin <commit>`. When no remote holds the commit any
more, follow each rename with `crapkit ratchet move OLD NEW` ([below](#moving-marks-by-hand))
and delete a deleted file's marks from the marks file by hand. Before 0.8.1 prune read the
missing commit as "nothing was renamed" and dropped the renamed file's marks as repaid debt,
with `followed 0 rename(s)` and no word about why.

### A crapkit root below the git top

Marks are keyed on paths relative to the crapkit root, and since 0.4.5 every git spawn asks
git for that same spelling (`diff.relative=true`). A root below the repository top follows
renames like any other. Here the top holds `pkg/`, crapkit runs in `pkg`, and the rename is
`git mv pkg/calc/grade.py pkg/calc/grading.py`:

```
$ crapkit ratchet prune
crapkit-ratchet.tsv: pruned 0, followed 1 rename(s) (calc/grade.py -> calc/grading.py) - 2 mark(s) vs run 2 (db28702d61c)
```

The marks file says `calc/grade.py` before and `calc/grading.py` after, and carries the
`pkg/` prefix at neither end. Before 0.4.5 git answered these diffs top-relative, so the
rename `pkg/calc/grade.py` matched no mark and the mark dropped instead of moving. The rest
of that story is in
[AGENTS.md](../AGENTS.md#when-crapkits-root-sits-below-the-git-top).

### Moving marks by hand

When git cannot see the rename (a vendored tree, a rewritten history), state it:

```
$ crapkit ratchet move calc/grade.py calc/grading.py
crapkit-ratchet.tsv: moved 2 mark(s) from calc/grade.py to calc/grading.py
```

A trailing `/` on the old path moves a whole directory:

```
$ crapkit ratchet move calc/ scoring/
crapkit-ratchet.tsv: moved 2 mark(s) from calc/ to scoring/
```

Values never change. A move that matches nothing is a config error rather than a silent
no-op:

```
$ crapkit ratchet move nope/x.py y.py
crapkit: ratchet move: no mark under nope/x.py in crapkit-ratchet.tsv (a directory must end in '/')
EXIT=3
```

`move` needs no run and no store; it reads the file and rewrites it.

Both paths are read like every other path argument, so the marks land under the key a
scored row carries. `./calc/grading.py` and, on Windows, `calc\grading.py` name
`calc/grading.py`. Typed from a directory below the root, a path is read from there: in
`calc/`, `crapkit ratchet move grade.py grading.py` is the first example above. Under
`--repo` the paths stay root-relative. The line names the paths as the marks file spells them.

A mark's key holds its function's whole signature, so adding a parameter re-keys the
function: after `def classify(a, b):` becomes `def classify(a, b, c=None):`, the mark
under `classify( a , b )` keys no function. `--function PATH OLD NEW` moves that one mark
to the function NEW names in PATH, at its recorded value:

```
$ crapkit ratchet move --function calc/grade.py "classify( a , b )" classify
crapkit-ratchet.tsv: re-keyed 1 mark in calc/grade.py from classify( a , b ) to classify( a , b , c = None )
```

The row before and after, with every other byte of the file kept:

```
calc/grade.py	classify( a , b )	7.0000
calc/grade.py	classify( a , b , c = None )	7.0000
```

Then `git add crapkit-ratchet.tsv` and commit it with the edit. OLD names a mark in PATH by
its key name, or by a function name with `#N` for the Nth twin. NEW names a function the
working tree's PATH holds by its key name, or as `brief` reads a name: a name, a handle such
as `classify#2` or `(anonymous)#1`, or a start line. The command reads PATH and the marks
file only: one lizard parse and no run, so it works right after an edit nothing measured.
To move the second twin's mark, name both twins by their ordinal:
`crapkit ratchet move --function calc/grade.py "classify( a )#2" "classify#2"`. When the
commit gate cannot say which function a mark carries to, its refusal prints the
`ratchet move --function` line that settles it.

Each refusal exits 3, names PATH and its fix, and leaves the marks file as it was: OLD
names no mark in PATH, or several; NEW names no function, or several (a bare name twins
share names each twin, so it lists their handles); NEW's key already holds a mark; or
PATH ends in `/`:

```
$ crapkit ratchet move --function calc/grade.py "classify( z )" classify
crapkit: ratchet move --function: no mark named classify( z ) in calc/grade.py; its marks are "classify( a , b )"; name one of them as OLD
EXIT=3
```

When `crapkit-reasons.tsv` is present, `ratchet move OLD NEW` re-paths each moved mark's
reason row and `ratchet move --function` re-keys its reason row, preserving the original
reason and date. Neither form creates `crapkit-reasons.tsv` when it is absent.

---

## The git merge driver

Two branches that both burn down debt produce two different ratchet files, and git's default
text merge will conflict on adjacent lines. Hand-resolving a conflict is exactly where
somebody accidentally raises a mark, which the whole design forbids.

Install the driver. Two steps, both required.

**1. `.gitattributes`, committed:**

```
crapkit-ratchet.tsv merge=crapkit-ratchet
```

`crapkit init` also adds `crapkit-reasons.tsv merge=union` to `.gitattributes` (a repo
adopted before 0.9.0 gets the line by running `crapkit init` again). That line merges the
seed-reason sidecar line by line when two branches both seed with `--reason`, without a
custom merge driver, and the next marks write sorts it.

**2. `git config`, run once per clone** (git will not take a driver command from a committed
file, by design, so this cannot be automated away):

```
git config merge.crapkit-ratchet.driver "crapkit ratchet merge %O %A %B"
git config merge.crapkit-ratchet.name "crapkit ratchet 3-way merge"
```

The `.driver` line is the one that matters; `.name` is only a description git shows. Put
both in your CONTRIBUTING setup steps.

A clone that skipped step 2 merges the marks file as text, because git falls back without a
word when no driver by that name is defined. `crapkit doctor` asks `git check-attr` which
driver the attributes name for the marks file and WARNs when this clone's git config defines
none, with the line that defines it:

```
WARN crapkit-ratchet.tsv has merge=crapkit-ratchet in its git attributes, but merge.crapkit-ratchet.driver is not set in this clone, so git merges the marks file as text and leaves its conflicts to be resolved by hand; run `git config merge.crapkit-ratchet.driver "crapkit ratchet merge %O %A %B"` (docs/ratchet.md#the-git-merge-driver)
```

git runs the driver through a shell with the PATH `git merge` has, so `crapkit` has to
resolve there. uvx puts no `crapkit` on PATH, so a clone that runs crapkit as `uvx crapkit`
sets the driver through uvx:

```
git config merge.crapkit-ratchet.driver "uvx crapkit ratchet merge %O %A %B"
```

A driver git cannot start fails every marks-file merge, and the file it leaves is easy to
commit by mistake:

```
$ git merge feature -m merge
crapkit ratchet merge .merge_file_gnwGYk .merge_file_DvJ0hn .merge_file_ObrhTO: 1: crapkit: not found
Auto-merging crapkit-ratchet.tsv
CONFLICT (content): Merge conflict in crapkit-ratchet.tsv
```

crapkit-ratchet.tsv then holds your side unchanged, with no conflict markers, and the
other branch's lowered marks are gone from it. Do not `git add` it. Run
`git merge --abort`, set the driver to a command that resolves, and merge again.

`%O %A %B` are base, ours, theirs. The driver writes the merged result **in place over
`%A`** and exits 0, which is what git requires of a merge driver.

Live, merging a branch that added a mark into a branch that tightened another:

```
$ git merge feature -m "merge feature"
ratchet merge: 2 mark(s)
Auto-merging crapkit-ratchet.tsv
Merge made by the 'ort' strategy.
```

```
# crapkit-analysis=13 lizard=1.24.0
# crapkit-keys=1
path	long_name	crap
app/a.py	foo( x )	31.5000
app/b.py	bar( y )	22.0000
```

`foo` kept main's tightened 31.5 and `bar` arrived from the feature branch. Per key, the
side that changed wins over the side that did not; when both changed the **lower** value
wins, because a mark can only fall and `prune` is re-runnable.

Two branches that each created the marks file, such as two first seeds, meet in an add/add
merge, and git hands the driver an empty base. The driver reads an empty or blank base as no
common ancestor and merges the two files as a union, each mark both sides hold at the lower
value. OURS and THEIRS must still share one key format, and their stamps merge as below
against a base that records none. Before 0.8.1 the driver read that base as a legacy file and
refused with `ratchet key identity versions differ`.

Per key means per twin. One branch tightening `__post_init__` and the other tightening
`__post_init__#2` in the same file is not a conflict, because those are two keys; the driver
needs no ordinal knowledge to get that right. The `#` sits in the name field, so a marks line
never opens with the `#` that introduces the metric stamp.

The stamps merge scope by scope, from the three files alone. Each side's `#scope` line is
compared with BASE's, and the side that moved wins, as it does for a mark:

| A scope's stamp on OURS and THEIRS | The merged file |
|---|---|
| Equal to BASE's on both sides | keeps it |
| Moved on one side only | takes that side's line |
| Moved the same way on both sides | keeps it |
| Moved differently on both sides | **refused**, naming the scope |
| On one side only, which added it | carries it |
| Removed on one side, unchanged on the other | drops it |
| Removed on one side, moved on the other | keeps the moved line |

A renamed scope is one drop and one add. A scope the config no longer has refuses nothing in
verify, and the next plain seed drops its line. The lizard version on the first line merges by
the same rule, and when both sides moved it differently the refusal names every scope. A
single-number side (`crapkit-analysis=N lizard=X.Y.Z`) stands for every scope at its one
analysis number and records no coverage mode. A scope compares on that number alone, its
lizard merges as the first line's does, and the result is per scope. Three single-number sides
merge their one stamp by the same rule. An unstamped side merges only with an unstamped one.

Without the config the driver cannot tell which scope a mark sits in. So when a scope's stamp
came from one side and the other side changed any mark, it prints a line on stderr naming the
scope and the seed to run if verify names it. The line never prints when the other side changed
no mark.

```
$ git merge feature -m "merge feature"
ratchet merge: 3 mark(s)
ratchet merge: scope web's stamp came from OURS and THEIRS changed 2 mark(s); if verify names web, run crapkit ratchet seed --scope web
Auto-merging crapkit-ratchet.tsv
Merge made by the 'ort' strategy.
```

A mark the other side tightened under the old rules now sits under the new stamp. The per-key
merge never loosens it, so when the new rules score that function higher, verify fails it at
exit 7 and names it; it never passes in silence.

When both sides moved one scope's stamp differently, the driver refuses at exit 3 and leaves
OURS unchanged, and git falls back to a text conflict. The refusal names each scope, what each
side recorded for it, and the fix:

```
$ git merge feature
crapkit: ratchet merge refused: OURS and THEIRS moved a stamp differently - scope web: OURS records [lizard=1.24.0 analysis typescript=14; coverage istanbul=1] and THEIRS records [lizard=1.24.0 analysis typescript=15; coverage istanbul=1] - run `crapkit coverage` and `crapkit ratchet seed --scope web` on one branch, then merge again; OURS was left unchanged
Auto-merging crapkit-ratchet.tsv
CONFLICT (content): Merge conflict in crapkit-ratchet.tsv
Automatic merge failed; fix conflicts and then commit the result.
```

Three single-number sides that each moved the stamp refuse the same way. When one side's stamp
is newer, the refusal names that side and the metric to re-seed under, because a seed under the
older release stamps its own older metric and the next merge refuses again:

```
$ git merge main
crapkit: ratchet merge refused: OURS records [crapkit-analysis=11 lizard=1.24.0] and THEIRS records [crapkit-analysis=13 lizard=1.24.0], and each side moved the stamp away from BASE's; THEIRS is newer, so on this branch, with a crapkit that measures [crapkit-analysis=13 lizard=1.24.0], run `crapkit coverage`, then `crapkit ratchet prune`, then re-baseline with `crapkit ratchet seed`, then merge again; OURS was left unchanged
```

When the stamps do not compare, as with an unstamped side, it asks you to re-seed one branch:

```
$ git merge legacy
crapkit: ratchet merge refused: OURS records [crapkit-analysis=8 lizard=1.24.0] and THEIRS records [unstamped], and the two stamps do not compare; on one branch, run `crapkit coverage`, then `crapkit ratchet prune`, then re-baseline with `crapkit ratchet seed`, then merge again; OURS was left unchanged
Auto-merging crapkit-ratchet.tsv
CONFLICT (content): Merge conflict in crapkit-ratchet.tsv
Automatic merge failed; fix conflicts and then commit the result.
```

The historical example joins stamps from different reader versions. Bring both
branches through the [upgrade checks](upgrading.md#measure-before-changing-marks)
and review function identity before restamping. The merge driver also refuses
different key-format versions; stamps that merge are not enough.

`ratchet merge` runs with no `crapkit.toml` in sight, because git invokes it from a temp
directory. It is the one ratchet subcommand that needs no config.

`crapkit-reasons.tsv` does not use the marks merge driver. `crapkit init` adds
`crapkit-reasons.tsv merge=union` to `.gitattributes` (and running `crapkit init` again
adds only that missing line to a repo adopted before 0.9.0) so git keeps reason rows added
on both branches, and the next marks write (`prune`, `move`, tighten or override) sorts
the sidecar and keeps its rows in step with `crapkit-ratchet.tsv`.

### A signature change on one branch, a tighten on the other

On main, a verify tightened `classify( a , b )` in `calc/grade.py` from 7.0000 to 6.0000. On
the feature branch, `classify` gained a parameter, and a passing verify re-keyed its mark to
`classify( a , b , c = None )` at 7.0000. Merging the feature branch keeps one line, under the
new key, at main's tightened value:

```
$ git merge feature -m "merge feature"
ratchet merge: 1 mark(s)
Auto-merging crapkit-ratchet.tsv
Merge made by the 'ort' strategy.
```

```
# crapkit-analysis=13 lizard=1.24.0
# crapkit-keys=1
path	long_name	crap
calc/grade.py	classify( a , b , c = None )	6.0000
```

The driver compares each branch with the base before it merges. The feature branch dropped
one key from `calc/grade.py` and added one under the same bare name, `classify`, and no other
key of that name left or arrived in the file, so the two keys are one mark. Twins never pair,
and two drops or two adds under one bare name do not pair: those merge key by key. A merge by
exact key would keep the old key at 6.0000 beside the new one at 7.0000, and the function's
mark would loosen back to 7.0000.

A path move on one branch, by [`ratchet move`](#moving-marks-by-hand) or by `prune` after a
`git mv`, and a tighten on the other merge the same way: a key that left one path and a key
that arrived at another, under the same key name at the same value, are one mark when exactly
one of each did.

When both branches re-keyed one mark to different keys, the merged file keeps it under both
keys at the merged value, and the driver exits 0 with one more line on stderr. Here main
re-keyed it to `classify( a , b , d = 1 )` and tightened it to 6.0000:

```
$ git merge feature -m "merge feature"
ratchet merge: 2 mark(s)
ratchet merge: OURS and THEIRS moved one mark to different keys, so it stays under both: calc/grade.py "classify( a , b , c = None )" and calc/grade.py "classify( a , b , d = 1 )"; the next crapkit ratchet prune drops the one no function holds
Auto-merging crapkit-ratchet.tsv
Merge made by the 'ort' strategy.
```

---

## Reporting the burn-down

`ratchet report` answers two questions: how much debt is still open, and how fast it is being
repaid.

```
$ crapkit ratchet report
ratchet burn-down: 2 open mark(s), 0 repaid (0 in the last 30d, 0 in 90d)
      0d  calc/grade.py  classify( score , attempts , late , bonus )
      0d  calc/report.py  render( rows , wide , totals , header )
```

Ages and repayment velocity come from the ratchet file's **own git history**, replayed patch
by patch. No timestamp lives in the TSV, so a fixed history reports the same numbers forever.
Everything anchors on the newest commit in that history, never the wall clock.

Which marks are *open* is a question about now, so that reads the working tree. A seed you
have not committed yet is still debt somebody owes, and the report says so:

```
$ crapkit ratchet seed
crapkit-ratchet.tsv: added 1, tightened 0 - 1 mark(s) vs run 2 (d9cdcfdcb1a)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`

$ crapkit ratchet report
ratchet burn-down: 1 open mark(s), 0 repaid (0 in the last 30d, 0 in 90d)
  1 uncommitted mark(s) in crapkit-ratchet.tsv: open reads the working tree, ages and repayment read committed history
      0d  calc/grade.py  classify( score , attempts , late , bonus )
```

A mark with no commit behind it reports `0d`. The burn-down clock starts when you commit the file.
A move keeps the clock: a re-key (verify's, after a signature edit) or a path move (`ratchet move`, or `ratchet prune` following a `git mv`) carries the mark's age to its new key and repays nothing, so `dropped_total` does not grow. A move still on disk counts once in `uncommitted` and keeps the committed key's age.

### A history the checkout does not hold

The ages and repayments are only as long as the history git holds. A shallow clone, which is
what `actions/checkout` makes unless you set `fetch-depth: 0`, holds one commit: every open
mark reads `0d` and no repayment shows. The report keeps those numbers, adds `"shallow": true`
to `--json`, and prints one line on stderr:

    warning: mark ages and repayments read only the commits this clone holds; this shallow clone does not hold every commit: set fetch-depth: 0 on the checkout or run git fetch --unshallow

`--enforce` refuses to judge the policy there; see [the debt policy](#the-debt-policy).
`brief` reads `gate_rule.mark_age_days` off the same history, so its packet carries
`shallow` and prints the same kind of line.

A marks file renamed with `git mv crapkit-ratchet.tsv debt.tsv` (then
`ratchet_file = "debt.tsv"`) keeps its history. The log itself walks no renames, since
`--follow` cost 0.6 s of a 1.14 s report on a 72k-commit history; instead, when the first
commit that touched `debt.tsv` renamed it, the report reads the log of
`crapkit-ratchet.tsv` from that commit's parent, and so on back through every rename.
Every age and repayment counts across the rename, and `--enforce` judges the same history
it judged before it. The rename commit reads as what it changed: a pure rename changes no
mark and only moves the clock, as any commit to the file does, and a rename that also
repaid a mark counts that repayment. `brief` reads its mark age the same way.

git pairs the two names only when the new file keeps at least half of the old one, as a
`git mv` does. A marks file rewritten under a new name in one commit reads as a file
created there, and its history starts at that commit.

---

## The debt policy

Two optional `[crapkit]` keys turn the report into a gate:

| Key | Flags |
|---|---|
| `debt_max_age_months` | Open marks older than this, counted at 30 days per month. A re-key or a path move keeps a mark's age. |
| `repayment_min_per_30d` | A burn-down that repaid fewer marks than this in the last 30 days, while debt is open. A re-key or a path move is not a repayment. |

`--enforce` evaluates them and exits 1 on a violation:

```
$ crapkit ratchet report --enforce
ratchet burn-down: 2 open mark(s), 1 repaid (1 in the last 30d, 1 in 90d)
  POLICY repayment stalled: 1 mark(s) repaid in 30d (policy wants 5)
      0d  calc/grade.py  audit( rows , strict , cap , floor , verbose )
      0d  calc/grade.py  classify( score , attempts , late , bonus )
EXIT=1
```

With neither key set, `--enforce` can never fire. In `--json`, `policy_violations`
distinguishes the three states honestly:

| `policy_violations` | Means |
|---|---|
| `null` | No policy was evaluated: `--enforce` was absent, or no debt knobs are configured. |
| `[]` | The policy ran and found nothing. |
| `["..."]` | Violations, and the exit code is 1. |

Do not read `[]` off a call without `--enforce`. There is none to read.

A suppression is not repayment. `# pragma: no cover` on a function's untested branches
takes those lines out of coverage's count, so its coverage rises, its CRAP falls and the
mark can drop, while the branches still run under no test. The risk the mark recorded is
still in the code. That is why `verify` lists every suppression comment a change adds as a
`SUPPRESSION` line: the drop shows beside its cause, and the reviewer decides whether the
lines are unreachable or untested. A listing fails nothing, since some are legitimate.

In a shallow clone, `--enforce` with a debt key set exits 4 before it judges anything:

    crapkit: ratchet report --enforce judges mark ages and repayments by the git history of crapkit-ratchet.tsv; this shallow clone does not hold every commit: set fetch-depth: 0 on the checkout or run git fetch --unshallow

Every mark there reads `0d` and no repayment shows, so an age limit would pass and a
repayment quota would fail on history the clone never fetched. With neither key set there is
nothing to judge, and `--enforce` reports what the plain report does, the stderr line
included. Under `--json` the refusal is the error object every command prints, with `exit`
4 and `kind` `git`.

---

## How `verify` uses the ratchet

A clean pass tightens it automatically. After a green `verify`:

- A marked function now at or under its ceiling loses its mark entirely.
- A marked function still over its ceiling keeps the **lower** of its mark and its fresh
  score.
- A marked function absent from the run keeps its mark untouched. Absence is not proof the
  code is gone; that is what `prune` is for.
- A mark a signature edit carried ([A signature change keeps its mark](#a-signature-change-keeps-its-mark))
  moves to the function's key at the lower of its mark and its fresh score, or leaves the
  file when the function is at or under its ceiling. A twin or an ambiguous name carries
  nothing, so its line keeps its bytes, and a marks file whose key identity is unproved
  re-keys nothing.

The marks file is written only when its text would change, and never created to hold zero
marks: a clean checkout with no marks file stays clean, and a stamped file whose marks all
held stays byte-identical. When the run did rewrite it, the OK line says what moved and what
to do about it:

```
$ crapkit verify
verify OK @ 8c780bb18da vs baseline 8c780bb18da (3 changed files) ratchet: 6 dropped, 1 tightened -> git add crapkit-ratchet.tsv
  changed files: app/m.py, app/n.py, tests/test_m.py
```

`dropped` counts marks whose function is now at or under its ceiling; `tightened` counts
marks that fell. A carried mark that moved to its function's key counts as re-keyed, and as
tightened too when it fell; the OK line adds `, 1 re-keyed` only when a mark moved, so
`ratchet: 0 dropped, 0 tightened, 1 re-keyed -> git add crapkit-ratchet.tsv` follows the
signature edit above, and a second verify writes nothing. The JSON receipt carries the
same numbers as `ratchet_changes`, `null`
when the tighten wrote nothing ([agent-json.md](agent-json.md#verify)). One rewrite moves no
mark: a file written before stamping (the one `verify` warns about on stderr) is rewritten
once to gain its stamp line, and the OK line says `ratchet: restamped -> git add
crapkit-ratchet.tsv` instead of two zero counts.

A run that passed **because of an `--override`** does not tighten anything. The override
already wrote the debt it granted, and letting the same run also rewrite every other mark
would mix a granted override into a routine tightening.

A function scoring worse than its mark is a ratchet regression, whether or not the diff
touched it. That is the point: coverage rot regresses functions nobody edited.

```
$ crapkit verify
verify FAILED @ 8c780bb18da vs baseline 8c780bb18da (1 changed files)
  changed files: tests/test_m.py
  RATCHET  app/m.py  pick( a , b , c ): 10.75 -> 20.0
  findings: 1 committed / 0 dirty (uncommitted edits and untracked files)
EXIT=7
```

That run changed only a test file. The source function was untouched; deleting its coverage
was enough.

While a mark is still carried, the check reads the function that carries it. A carried
`classify` that rose from 7 to 8 in a commit whose diff never touched it fails at exit 7,
and the RATCHET line names both keys:

```
  RATCHET  calc/grade.py  classify( a , b , c = None ): 7.0 -> 8.0 (mark recorded for classify( a , b ))
```

The `ratchet_regression` item in `verify --json` carries `carried_from`, the mark's key,
or `null` for a mark under the function's own key.

A marks file that is missing, or holds nothing but blank lines, is not a repo that never
marked any debt. `verify` then reads the newest marks the history from the baseline's commit
to HEAD committed, judges against those and says which commit held them, so deleting or
emptying the file cannot let a rise through:

```
$ crapkit verify
warning: crapkit-ratchet.tsv is missing, but commit 8c780bb18da, the newest since the baseline to hold it, has 1 mark(s); verify judged against those and left crapkit-ratchet.tsv as it is. Restore it with `git checkout 8c780bb18da -- crapkit-ratchet.tsv`, or drop the marks of code that is gone with `crapkit ratchet prune`
verify FAILED @ 3a45b8a9b6c vs baseline 8c780bb18da (1 changed files)
  changed files: tests/test_m.py
  RATCHET  app/m.py  pick( a , b , c ): 10.75 -> 20.0
  findings: 1 committed / 0 dirty (uncommitted edits and untracked files)
EXIT=7
```

verify never writes those marks back. A pass leaves a missing file missing and an emptied
file empty; before this, an emptied file was restamped into a header with no rows, and the
`git add` the OK line asked for committed the lost marks away. The JSON receipt keeps
`ratchet_sha256` for the file on the tree (`null` when it is gone), and says
`"ratchet_source": "committed"` with the commit in `ratchet_source_commit` and the committed
marks' digest in `ratchet_source_sha256`. When the clone does not hold the history since the
baseline, verify refuses with exit 4 rather than judge against no marks.

The `changed files:` line under the verdict names the files behind the count, the files
verify scored first and the rest by name: the first three, then `and N more`. `--json`
lists them all as `changed_paths` beside the
`changed_files` count. verify judges git-tracked files only, so a new source file inside a
scope that nobody has `git add`ed is not judged, and verify says so on stderr instead of
reading it as no change:

```
warning: 1 untracked file(s) in a scope were not judged (src/added.ts): verify scores git-tracked files only; `git add` them to have them judged
```

`--json` carries those paths as `untracked_in_scope`. A file no scope would score (a note, a
file outside every scope) is not named.

Which files changed is git's answer, and git reads it from its stat cache: a same-size edit
whose old modification time was put back (two writes inside one clock tick, or a copy that
keeps times) reads as unchanged to verify's changed files and its committed/dirty split, to
`rescore --gate`, to the commit hook's re-stage note and to the files `mutate` copies into its
workers, the same way `git status` and `git add` miss it until the file's mtime moves again.
This holds on Windows, where the change time is the creation time, and under
`core.trustctime=false`. On Linux and macOS git's default stat check also compares the change
time, which no copy puts back, so git sees the edit once the change time moves a second past
the one it recorded.

Comparison happens at the precision the mark is stored at (four decimals). `cov` is a
division, so long decimals are routine and an unrounded compare would wedge an unchanged
tree against its own mark.

The gates read the same file and ask it a looser question, `verify`'s own gate included
since #29. See [The commit gate skips marked functions](#the-commit-gate-skips-marked-functions).

### Damping a measurement that bounces

Tightening a mark claims the code improved, and one commit measured twice cannot have
improved. So `verify` compares each marked function against what the same commit's previous
**trusted** run measured, and refuses to tighten a mark whose CRAP moved by more than
`[crapkit] tighten_max_jump` (default `2.0`) between those two runs. The mark stays where it
is and one line goes to stderr:

```
  NO TIGHTEN  app/hook.py  _judge( raw ): measurement moved 20.0 -> 72.0 on the same commit; not tightening
```

Without this, a coverage input that measures the same bytes two ways makes the gate a coin
flip: the lucky run pulls the mark down to 20.0, the unlucky one fails it at exit 7, and the
marks file churns 20 -> 72 -> 20 in commits. Real work moves a score by less than a
measurement race does, so a stable improvement still tightens in full. A first run of a
commit has nothing to compare against and tightens as it always did. `verify --no-tighten`
is the blunt version: the verdict stands and the marks file is not rewritten at all.

**Trusted** is the same word `ratchet seed` uses, and the same test: a failed verify and a
`partial` run are invisible here too. Both carry numbers no other reader accepts: a failed
verify's can come off a red tree, and a `partial` run measured a fraction of the suite, so
its coverage is low and its CRAP is high to match. Damping against either would hold a mark
at a value nothing vouches for.

Seeding narrows it once more, and damping does not: `seed` and `prune` also refuse a trusted
run a failed verify stands in front of ([above](#seed-and-prune-pick-the-run-verify-picks)),
because they are choosing what to sign. Damping signs nothing. It asks whether one number
moved between two measurements of one commit, and the older measurement only has to be one
`verify` would have accepted.

The comparison is per ratchet key, so a file's second
`__post_init__` is compared against `__post_init__#2`'s earlier score and not against its
twin's ([Twins: one name, several functions](#twins-one-name-several-functions)).

### A function that crosses its ceiling untouched

A ratchet regression needs a mark, and the gate needs a touched line. A commit that only
deletes tests reaches neither: the function it uncovers holds no mark and no diff span
touches it. `verify` closes that gap with one more check over the baseline run's rows. A
function that sat at or under its ceiling in the baseline, is over it now, carries no mark
and has no changed line is a **crossing**, and verify fails it at exit 7, after any
ratchet regression:

```
$ crapkit verify
verify FAILED @ 3a45b8a9b6c vs baseline 8c780bb18da (1 changed files)
  changed files: tests/test_core.py
  CROSSED crap 4.0 -> 13.3 ccn 4 cov 17% pkg/core.py:3 band( x ) (untouched; lane 'py' runs 3 fewer tests)
  findings: 1 committed / 0 dirty (uncommitted edits and untracked files)
EXIT=7
```

The baseline row pairs with the function by its ratchet key, a twin's ordinal included, or
by the key a signature edit carried it to, so a renamed parameter never reads as a function
that left. The test clause names the lane covering the function's scope and how many fewer
tests it ran than the baseline; it is left out when either run counted none. A function
already over its ceiling at the baseline is standing debt: it gets the
`warning: N function(s) over the ceiling carry no ratchet mark` line and no crossing.

Restore the deleted tests first. When the drop is on purpose, `verify --override REASON`
grants the crossing like a gate violation and marks the function at its fresh CRAP, and
`ratchet seed` on a passing run signs the same debt. A ratchet regression beside the
crossing refuses the override, as it always does.

A score that bounces is not a crossing. When any earlier **trusted** run of the fresh commit
or of the baseline's commit measured the function over its ceiling, the would-be crossing
becomes one stderr line and fails nothing, by the rule
[NO TIGHTEN](#damping-a-measurement-that-bounces) applies to marks:

```
  NO CROSSING  pkg/core.py  band( x ): crap 5.9 -> 6.1, but run 4 @ 8c780bb18da measured it over its ceiling; a score that bounces is not a crossing
```

A function that measured 5.9 on the baseline's commit and 6.1 on the next, with no earlier
run of either over 6, still fails: two commits are two measurements of different code.

---

## Overrides and the audit trail

An override is a human granting audited debt, not a bypass. **Three records or nothing**:

1. An alert line through `[crapkit] alert_command` on stdin. It fires first, because it is
   the step most likely to fail.
2. A row in the snapshot store's override log.
3. An entry in the committed ratchet, staged into the pending commit, so the debt is
   diff-visible.

A failure between step 2 and step 3 leaves an audit trail with no grant, never a grant with
no trail. Without `alert_command` the override is refused outright, before anything happens:

```
$ crapkit verify --override "shipping the hotfix, ticket 412"
crapkit: no alert_command configured - the override requires a visible alert line; set [crapkit] alert_command in crapkit.toml, for example alert_command = "cat >> .crapkit/alerts.log"
EXIT=3
```

The line it prints appends each alert to `.crapkit/alerts.log`:

```toml
[crapkit]
alert_command = "cat >> .crapkit/alerts.log"
```

On Windows the command runs under cmd.exe, which has no `cat`, and the refusal prints
`alert_command = 'findstr "^" >> .crapkit/alerts.log'`, which appends the same line
there. Point it at a chat webhook or a mail command instead when a person should see the
alert as it fires; the command gets the alert on stdin.

With it configured:

```
$ crapkit verify --override "shipping the hotfix, ticket 412"
verify OK @ 8c780bb18da vs baseline 8c780bb18da (2 changed files) ratchet: 1 mark granted -> git add crapkit-ratchet.tsv
  changed files: app/m.py, tests/test_m.py
  OVERRIDDEN  app/m.py:9  route( a , b , c , d )
EXIT=0
```

The grant is the override's own write to the marks file, so the OK line ends with the same
`git add` a tighten's does; `ratchet_changes` stays `null` in the JSON receipt, the grant
being an `overridden` item in `findings`.

```
$ crapkit overrides
run  10 @ 8c780bb18da 2026-08-23T01:36:42Z  crap 56.0  app/m.py  route( a , b , c , d )  (shipping the hotfix, ticket 412)
```

An override grants gate violations and nothing else. A ratchet regression, a new test
failure or an unread file in the same run refuses it, and the refusal is one stderr line
naming the cause and the escape; the exit code stays the verdict's:

```
$ crapkit verify --override "hotfix INV-412 ships tonight; decompose next sprint"
verify FAILED @ 8c780bb18da vs baseline 8c780bb18da (1 changed files)
  changed files: app/billing/invoice.py
  GATE  crap    380.0  ccn  19 cov 0%  app/billing/invoice.py:88  check_band( r , t )  -> decompose
  RATCHET  app/billing/invoice.py  check_band( r , t ): 240.0 -> 380.0
  findings: 1 committed / 0 dirty (uncommitted edits and untracked files)
override refused: 1 ratchet regression (app/billing/invoice.py check_band( r , t ) 240.0 -> 380.0) never qualifies for an override; raise the mark by hand and commit it
EXIT=6
```

The rule, stated once: **a mark never rises through `verify`.** A marked function the edit
pushed past its mark carries a gate violation and a regression in one payload
([agent-json.md](agent-json.md#verify)), so the override path never reaches it, and the only
way to accept that debt is to raise the mark in `crapkit-ratchet.tsv` by hand and commit the
change where a reviewer sees it. A new test failure is refused from the other side: the
override records debt in the marks file, and a failing test is not debt a mark can carry;
fix the test first. An unread file, a changed file no reader could read, is refused from a
third side: no function in it was judged, so there is no debt to sign, and granting the
functions beside it would sign debt while the gate still refuses the file. Its escape is the
one the `UNREAD` line gives: change what the reason names, or list the file under
`[exclude]`. A run holding several causes is refused once, every cause on the line. A refused
override writes no alert line, no store row and no mark. Under `--json` the line is on
stderr and stdout stays one object.

The pre-commit hook takes the same path through `CRAPKIT_OVERRIDE_REASON`:

```
$ CRAPKIT_OVERRIDE_REASON="hotfix 412, decompose in the follow-up" git commit -m "add route"
crapkit gate: 1 staged function(s) exceed the CRAP ceiling of 6 (with no coverage known, CRAP is at least ccn):
  ccn   7  app/m.py:9  route( a , b , c , d )
crapkit: override granted with full audit (hotfix 412, decompose in the follow-up).
crapkit: clear CRAPKIT_OVERRIDE_REASON now (`unset CRAPKIT_OVERRIDE_REASON`) - while set it grants again on every commit.
crapkit: a CI job or a launcher that exported it is not cleared by any command here - clear it where it was set.
```

That first line is spelled for the platform you are on. On Windows the receipt names all
three shells git runs from there: `unset CRAPKIT_OVERRIDE_REASON` for Git Bash,
`$env:CRAPKIT_OVERRIDE_REASON = $null` for PowerShell and `set CRAPKIT_OVERRIDE_REASON=`
for cmd.exe. The hook cannot tell which one you typed into: git for Windows sets `MSYSTEM`
and `SHELL` for the hook whichever shell started the commit.

The hook path never raises an existing mark. It has no coverage data, so it synthesizes a
worst-case score, and letting that overwrite a real measurement would blind the ratchet to a
later coverage collapse. A prior tighter mark stays, and the next `verify` still demands
repayment. The worst case is the CRAP the function's scope scores with no coverage: ccn^2 +
ccn where a lane measures the scope, and ccn in a `coverage_optional` scope, which scores
CRAP = ccn. Before 0.8.1 the hook wrote ccn^2 + ccn there too, 72 for a ccn-8 function, and
verify let the function grow to ccn 72 before its mark failed.

The reason also passes a marked refusal: a marked function whose ccn passed its mark (see
[the commit gate](#the-commit-gate-refuses-a-marked-function-whose-ccn-passed-its-mark)).
The commit goes through with the same three records, the alert line names the function, and
the override row carries the high end of its CRAP range, as for any hook grant. The mark keeps
its value byte for byte: **marks only fall**. A grant that adds no new mark leaves
`crapkit-ratchet.tsv` unwritten and out of the commit, and the receipt names each mark it
kept. On the demo repo, with `read_row` marked 7.3333 and taken to ccn 8 as above:

```
$ CRAPKIT_OVERRIDE_REASON="hotfix 412, decompose in the follow-up" git commit -m "read two more fields"
crapkit gate: 1 staged function(s) rose past their ratchet mark:
  ccn   8  calc/parse.py:16  read_row( line , cols )  mark 7.3333
crapkit: override granted with full audit (hotfix 412, decompose in the follow-up).
crapkit: 1 ratchet mark kept as it was (a mark only falls): calc/parse.py read_row( line , cols ) 7.3333
crapkit: clear CRAPKIT_OVERRIDE_REASON now (`unset CRAPKIT_OVERRIDE_REASON`) - while set it grants again on every commit.
crapkit: a CI job or a launcher that exported it is not cleared by any command here - clear it where it was set.
[main e1d11b8] read two more fields
 1 file changed, 2 insertions(+)
EXIT=0
```

The mark did not move, so the next `verify` reports the rise as a ratchet regression, and no
override grants a ratchet regression:

```
$ crapkit verify
warning: 1 changed line(s) have no coverage
  uncovered calc/parse.py:27
verify FAILED @ e1d11b8668b vs baseline 79b4063dbfb (2 changed files)
  changed files: calc/parse.py, crapkit-ratchet.tsv
  GATE  crap     11.4  ccn   8 cov 62%  calc/parse.py:16  read_row( line , cols )  -> decompose
  RATCHET  calc/parse.py  read_row( line , cols ): 7.3333 -> 11.375
  findings: 2 committed / 0 dirty (uncommitted edits and untracked files)
EXIT=6

$ crapkit verify --override "hotfix 412, decompose in the follow-up"
...
override refused: 1 ratchet regression (calc/parse.py read_row( line , cols ) 7.3333 -> 11.375) never qualifies for an override; raise the mark by hand and commit it
EXIT=6
```

The override let one commit through and paid nothing back. The ways out are the two a
ratchet regression always has: bring the function back under its mark, or raise the mark in
`crapkit-ratchet.tsv` by hand in a commit a reviewer sees.

The hook refuses the override before it writes anything when a staged file went unread,
with the same `override refused` line verify prints; the commit fails on the file either
way, so a grant there would only sign debt for a commit that never lands.

The hook path leaves the metric stamp alone too. Its score comes from ccn alone and it compares
no mark, so a marks file stamped under an older metric keeps that stamp, and the next `verify`
still refuses it until a fresh `crapkit coverage` and `crapkit ratchet seed` re-baseline the
marks. A marks file the grant creates takes the stamp of the crapkit that ran it. A
`verify --override` grant is measured, so marks another metric recorded refuse it the way they
refuse `verify` itself.

The kept stamp also decides whether the hook can grant an anonymous JavaScript or TypeScript
callback. Under a stamp older than analysis version 10, the `(anonymous)` mark the grant adds
has no reader proof, and every later reader would refuse the file (see
[same-line function identity](#same-line-function-identity)). So the hook refuses that grant
and writes no alert line, no store row and no mark. The grant is refused until
`crapkit coverage` and `crapkit ratchet seed` restamp the file.

An override that adds marks (`verify --override REASON` or the hook's
`CRAPKIT_OVERRIDE_REASON`) writes one row per added mark with the override's reason to
`crapkit-reasons.tsv`, creating the sidecar when it is absent, and keeps existing rows in
step with the marks file. The hook's grant stages `crapkit-reasons.tsv` beside
`crapkit-ratchet.tsv`. A marked refusal's grant adds no mark, so it writes no reason row and
leaves both files untouched and unstaged.

An empty or blank reason is refused with exit 3 before any lane runs, so it records no run.
Runs an override names are pinned in the store: `runs prune`
never deletes them.

---

## Adoption checklist

```
crapkit init                # scopes, a lane, .gitignore
crapkit doctor              # the config still describes the repo
crapkit coverage            # a scored run exists
crapkit ratchet seed        # existing debt gets marks
git add crapkit.toml crapkit-ratchet.tsv .gitignore
git commit -m "adopt crapkit"
crapkit verify              # should be green on the tree you just committed
```

Then install the gate ([README](../README.md#the-gate)) and the merge driver above.

## Same-line function identity

Several callbacks can start on one source line. New records include `occurrence`,
their creation order within that line. Canonical marks still use the raw name and
`#N` ordinal, now ordered by `(start, occurrence)`.

The two stamps answer different questions:

| Stamp | What it records |
| --- | --- |
| `# crapkit-stamp=2 lizard=1.24.0: ...` and one `#scope` line per scope | The reader and metric rules, scope by scope, that produced the function set and scores. A file 0.8.x wrote holds one `# crapkit-analysis=N lizard=X.Y.Z` line instead. |
| `# crapkit-keys=1` | Ordinals ordered by `(start, occurrence)`. |

A missing key-version comment means the old start-only rule. For unchanged groups
whose reader identity is proved, seed, prune and a successful tightening can keep
the keys and values and add the new key marker. Marks for absent names retain the
old key format until their mapping can be checked. While they do, seed refuses to add
a mark for a function that shares its start line with another, since the old format
cannot key it, and names `ratchet prune`, which drops those marks, as the way on; see
[naming the run to seed from](#naming-the-run-to-seed-from). Named functions and functions
in other languages keep compatible reseed behavior when their groups have no
unresolved collision. An explicit move preserves both stamps; a merge refuses
different key versions without rewriting OURS.

### Same-line collisions and recovered callbacks

If a legacy marked name has two functions starting on the same line, its entire
name group needs review. A collision also shifts later ordinals: two callbacks on
line 1 can move the old second callback on line 10 from `#2` to `#3`. Available
historical runs participate in this check. Their commit IDs alone cannot prove
source identity because a run may have measured uncommitted code.

Analysis reader 10 also recovers JavaScript and TypeScript expression callbacks
that older readers missed, including siblings on different lines. For example,
old anonymous functions at lines 2 and 6 become functions at lines 2, 3 and 6.
The old `#2` belongs to line 6; the new `#2` belongs to line 3. Neither function
set has a same-start collision, so the key-format marker alone cannot prove the
mapping.

For anonymous groups in `.js`, `.cjs`, `.mjs`, `.ts`, `.tsx` and `.jsx` files,
missing, malformed or pre-10 reader proof refuses comparisons, seed, prune and
override, even when `# crapkit-keys=1` is already present. The refusal leaves marks
unchanged; an override emits no alert or audit record. An old stored run also
cannot supply anonymous marks that seed labels as reader 10. New runs record
their analysis version in `tool_versions.analysis_version`.

### Reconcile saved marks

Fresh coverage describes the current functions. It cannot establish which
original function owned an old mark. Reconcile the mapping before restamping:

1. Run `crapkit coverage --export .crapkit/current-functions.tsv` to inspect current
   rows, including `start` and `occurrence`, without applying the ratchet.
2. Compare each affected old key with the source that its mark measured. Review
   the group's whole ordinal sequence, including functions on later lines and
   siblings the old reader missed. Keep a copy of the original ratchet.
3. Edit only the affected keys in the ratchet. Carry each existing value to the
   function it belongs to and retain unrelated marks. Review any mark whose
   original function cannot be established before assigning or removing it.
4. After every affected group has a reviewed mapping, record the current run's
   analysis/lizard stamp and add `# crapkit-keys=1`. If only the key format changed
   and the metric stamp already matches, retain that metric stamp. Changing either
   comment without proving the mapping does not reconcile the marks.
5. Run `crapkit ratchet seed` against the fresh run to record remaining measured
   debt, review the diff, commit the focused change, then run `crapkit verify`.

If an original function cannot be established, leave its mark and stamps intact
until that mapping is resolved. A blanket seed cannot perform this review.

### Claims and coverage

Old claims without position proof, and anonymous claims taken from runs without
current reader proof, hold the whole raw-name group. They remain held until
released, expired by an explicit `runs prune` under its existing age rule, or all
functions in the group become healthy. The existing commit-history release rule
also applies. See the [claim lifecycle](agent-json.md#claims). Release uses the
saved handle and leaves unrelated claims intact. Claims from current runs can
still reserve individual callbacks.

`occurrence` distinguishes parsed functions. Line-only coverage artifacts still
cannot distinguish callbacks whose source spans are identical; it does not add
coverage columns that the artifact did not provide.

---

## Per-scope `ccn_max` and `coverage_min` limits

When `[crapkit]` or a `[[scope]]` sets `ccn_max` or `coverage_min`, the gate
enforces them alongside the CRAP ceiling (`target`), with exit 6 and
function-level refusal lines:

- **`ccn_max`**: refuses any touched function whose `ccn` exceeds the scope's
  `ccn_max` in `hook-precommit`, `rescore --gate`, `verify` (finding kind
  `ccn_limit`, SARIF rule `crapkit/ccn-limit`) and `claude-hook` (exit 2
  advisory). Untouched functions are never refused.
- **`coverage_min`**: refuses any touched measured function whose coverage
  percentage is below the scope's `coverage_min` in `verify` (finding kind
  `coverage_limit`, SARIF rule `crapkit/coverage-limit`) and `rescore --gate`
  (when baseline coverage is present on the row). `hook-precommit` and
  `claude-hook` have no coverage and do not enforce `coverage_min`; `cc-only`
  and `excluded` functions are never judged by `coverage_min`.

**Interaction with ratchet marks and overrides.** A ratchet mark pardons CRAP
ceiling (`target`) breaches only; it does not pardon `ccn_max` or
`coverage_min`. Both `ccn_limit` and `coverage_limit` are overridable:
`verify --override REASON` and `CRAPKIT_OVERRIDE_REASON` on `hook-precommit`
grant them through the same audited path as `gate_violation`. Repos that leave
both keys unset behave unchanged.

### Limits vs goals

crapkit separates enforceable **limits** from non-blocking steering **goals**:

- **Limits** (`target`, `ccn_max`, `coverage_min`) fail the gate at exit 6 when
  a touched function breaches them (`hook-precommit` and `claude-hook` enforce
  `target` and `ccn_max`; `rescore --gate` and `verify` enforce all three where
  measured coverage exists).
- **Goals** (`crap_goal`, `ccn_goal`, `coverage_goal`) never fail any gate and
  never change the exit code of `hook-precommit`, `claude-hook`, `rescore
  --gate`, or `verify`. Instead, they steer `worklist`, `next-item`, `brief`,
  `digest`, and `report`: `worklist` and `next-item` tag each item with `tier`
  (`limit` ranked strictly ahead of `goal`) and `tier_reason`, `brief` shows
  active limits and goals in `gate_rule` and text output, and `digest` and
  `report` surface per-scope `coverage_pct` and `coverage_goal_met`.
