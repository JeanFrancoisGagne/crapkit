"""The verdict side of crapkit, written from its docs and nothing else.

Every rule here restates a cited doc range; the header below pins each range by
sha256, so a docs edit that moves or rewrites one fails the kit contract until
this model is read against the new text again. No crapkit import: the tests
compare what crapkit prints with what these functions say it should print.

doc: README.md:1594-1689 sha256=ff4244c9396ed6248d171119eb377bb7f63168b707756a3cd72f2b187d0b21a8
doc: README.md:1691-1718 sha256=a01662278ed0e8239923f024d193d23221503a38b3ffb21271aa20aec56633d4
doc: README.md:1482-1482 sha256=9e02ee9733ea6b76ca211a2acb02e6a6bee1861d4e1af8af93135b4812b87c75
doc: CONTEXT.md:44-51 sha256=f7baa578e3f82045a5588991a9c2a408ee7995faa7f12e682342b60295ef2987
doc: CONTEXT.md:116-216 sha256=73d24646ed6f4dfb27c75b472c92690a25f1831951e78278031602039e8319f8
doc: docs/ratchet.md:26-114 sha256=21480927b5dd0278fa4b06305ab2127fa4bccdc0d0acc1dac2509ffb1faedb9b
doc: docs/ratchet.md:194-290 sha256=d5cf4828c9bde2e5ad519564b8b38b1c5bf1156e6dc15df24ca93f5d5b1bf104
doc: docs/ratchet.md:333-364 sha256=e11d2a10f5d1497be94c3ddf6173d8798228d7c951868817c3176745c4ffb5cb
doc: docs/ratchet.md:368-517 sha256=0af266f66f7f9d71aacf1e52eb9e7e47037d8e65988112eefa42ad02f979ccf7
doc: docs/ratchet.md:554-580 sha256=4ca2f094991eca7d4aae2496f42dcf5346b54343a2a0e58d51daf385203d64a3
doc: docs/ratchet.md:629-708 sha256=49d9252cfb0e4894e03dd1e608663703a1b0fb68f2beea9ee83ae097d18e6e9b
doc: docs/ratchet.md:798-844 sha256=adab277981deb3f50a4cd0fdac50b7775667f42bd01fffa7b6d997fe2dec67b5
doc: docs/ratchet.md:988-1084 sha256=5b44f2d82ecb2bfbdf5138fafe16ca945441c11b556e85efe5835189df757c64
doc: docs/ratchet.md:1327-1525 sha256=50d578addfc45f1f42d12a535971c0341e5c779ffea69ca3655b48342401d71e
doc: docs/ratchet.md:1527-1605 sha256=6320ef299e20d824d65626afe13746328b0bb5fefde690a6c327dbf9eedcac79
doc: docs/ratchet.md:1701-1703 sha256=0b0353f91de49806c816e6fbb56a8ce38494cd5d093a357a4feb9420e0c9250e
doc: docs/agent-json.md:335-359 sha256=46e36bc36e895f6379112955a0182505cc361f45c214960ea48d2ee35003f40e
doc: docs/agent-json.md:1103-1137 sha256=8062557105c62c45cffdda314ecf8cc6445974bad0097e2555bd2b98a2e45d03
doc: docs/agent-json.md:1009-1101 sha256=6e9bedb1f94a9fd07f2ac9bf34b714e863874918ff20b0d8867aa0308f1e9134
doc: docs/configuration.md:221-221 sha256=e6dc43339c7ab96208524957553d2995e11fc3bd1349d4f7d3b7aa6647f33d5f
doc: docs/lanes.md:1893-1931 sha256=c3d344ab7101f3cc4a9e8bb17b1380fc491582dbc0237aa859faa2e29822694c
doc: docs/lanes.md:2092-2105 sha256=c80c08b87c893b48a67c8dc8b92f1d37f947e41bee1efafb8670fe670064689c
doc: docs/ratchet.md:1721-1725 sha256=d595fbb2cd6d8f4d0597fa6fab845041af6c1da7ddb2aaf38e4f7884ca2bf974
doc: docs/agent-json.md:644-664 sha256=64d6cb9b71322533826e0516f0eb3a3646b001c9636575730dc41313cfd76acf
doc: docs/lanes.md:1541-1714 sha256=2e70961a354c4bb5772c52af184956bdc50b03a3b952b7b6d0748fa158a775e8
doc: docs/lanes.md:1716-1777 sha256=9562d770e19872b412caf2ed5a4dbf8760c219d517f71ae90efa2d54b7f5c8a0
doc: docs/lanes.md:2408-2509 sha256=20c35db0609fa11816fa82592124a32dcf49fba96fba341af034768f3d8e467a
doc: README.md:1536-1543 sha256=393f9980d5d30fba8ab60f9a2945e02babf0c495c8cd2f474a0c3a20c0eab943
doc: docs/portable-records.md:9-24 sha256=e4e06a93b5a1fd4569a93b1673493be0fcdd6e7eb3b04c0d0bc507b5dd3867c9
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from itertools import chain

from accuracy.kit import exact

# --- runs and the trusted baseline (README.md:901-959, CONTEXT.md:58-73) -------------------

COVERAGE, VERIFY, INVENTORY, HOOK, PARTIAL = "coverage", "verify", "inventory", "hook", "partial"


@dataclass(frozen=True)
class Run:
    """One stored run. `ok` is a verify's verdict (None for a verify with no
    verdict and for every other kind). `dirty`: a file the run scored held other
    bytes than HEAD (docs/ratchet.md:289-315)."""
    id: int
    kind: str
    commit: str = ""
    ok: bool | None = None
    metric: str = ""
    scores: dict = field(default_factory=dict, compare=False)
    dirty: bool = False


def refusal(run: Run) -> str | None:
    """Why a run cannot serve as a baseline, in agent-json's words, or None.
    README: 'A coverage run, or a verify that passed' qualify."""
    if run.kind == VERIFY:
        return {True: None, False: "a failed verify", None: "a verify with no verdict"}[run.ok]
    return {COVERAGE: None, INVENTORY: "an inventory run", HOOK: "a hook run",
            PARTIAL: "a partial run"}[run.kind]


def trusted(run: Run) -> bool:
    return refusal(run) is None


def _failed(run: Run) -> bool:
    return run.kind == VERIFY and run.ok is False


def _passed(run: Run) -> bool:
    return run.kind == VERIFY and run.ok is True


def standing_failure(runs: list[Run]) -> Run | None:
    """The oldest failed verify no passing verify has cleared since: the taint
    rule's anchor. Runs are in id order."""
    anchor = None
    for run in runs:
        if _failed(run) and anchor is None:
            anchor = run
        elif _passed(run):
            anchor = None
    return anchor


def _in_front(runs: list[Run], anchor: Run | None) -> list[Run]:
    return runs if anchor is None else [run for run in runs if run.id < anchor.id]


def baseline(runs: list[Run]) -> Run | None:
    """verify's pick: the newest clean trusted run in front of any standing
    failure. Only runs at or behind HEAD compete (README: a run on another
    branch never serves); callers pass the runs of HEAD's own line. A dirty run
    is passed over (docs/ratchet.md:289-315), yet still counts toward the
    standing failure: the taint rule comes first, and a dirty passing verify
    answers the failures before it as any passing verify does."""
    candidates = [run for run in _in_front(runs, standing_failure(runs)) if trusted(run) and not run.dirty]
    return candidates[-1] if candidates else None


def named_baseline(runs: list[Run], wanted: int) -> tuple[Run | None, str | None]:
    """`--baseline ID`: the run, or why it cannot serve. It steps past the taint
    rule and nothing else (CONTEXT.md, Named baseline)."""
    found = next((run for run in runs if run.id == wanted), None)
    if found is None:
        return None, f"no run {wanted} in the store"
    reason = refusal(found)
    return (None, reason) if reason else (found, None)


# --- verdict exit (README.md:961-988) ----------------------------------------------------

# README.md:1480 and 1483: a file a scope takes whose name is not UTF-8 exits 3,
# before any lane runs and so before every other finding; a changed file no reader
# could read is refused at 6 beside the gate violation. An untouched, unmarked
# function that crossed its ceiling shares 7 with the ratchet regression, after it.
EXIT_ORDER = ((3, "unreadable_name"), (6, "gate"), (6, "unread"), (7, "ratchet"),
              (7, "crossing"), (8, "failures"), (9, "diff_uncovered"))


def exit_code(findings: frozenset) -> int:
    """verify reports the first of 6, 7, 8, 9 that fires, in that order; 0 when none.
    A claimed name that is not UTF-8 comes before all of them with 3."""
    return next((code for code, name in EXIT_ORDER if name in findings), 0)


# --- verify's findings list (docs/agent-json.md:949-1008) ---------------------------------

# The kind each finding is listed under. The kinds come in their exit order, and an
# override's grant, which fires no exit, comes last.
FINDING_KIND = {"unreadable_name": "unreadable_name", "gate": "gate_violation",
                "unread": "unread_file", "ratchet": "ratchet_regression",
                "crossing": "crossing", "failures": "new_failure",
                "diff_uncovered": "diff_uncovered"}


def findings(present: frozenset, *, uncovered_listed: bool = False,
             overridden: bool = False) -> list[tuple[str, bool, int | None]]:
    """(kind, fails, exit_code) of the item each finding in PRESENT lists, one
    finding of each, in the order verify lists them. A failing item names the exit
    its kind fires, so the first one names verify's exit. Uncovered lines under no
    ceiling (`uncovered_listed`) are listed and fail nothing, and so is a gate
    violation an override granted (`overridden`): neither names an exit."""
    items = [(FINDING_KIND[name], True, code) for code, name in EXIT_ORDER if name in present]
    if uncovered_listed and "diff_uncovered" not in present:
        items.append(("diff_uncovered", False, None))
    if overridden:
        items.append(("overridden", False, None))
    return items


# --- keys, twins and handles (docs/ratchet.md:20-59, CONTEXT.md:26-33) --------------------

@dataclass(frozen=True)
class Row:
    """One scored function as a verdict reads it."""
    path: str
    long_name: str
    start: int
    crap: Fraction
    ccn: int = 1
    occurrence: int = 0
    end: int = 0


def keys(rows: list[Row]) -> dict[Row, tuple[str, str]]:
    """Each row's ratchet key: the first of a file's same-named functions keeps
    the bare name, later ones take #2, #3 counted in file order, (start,
    occurrence) (docs/ratchet.md:833-837)."""
    out = {}
    groups: dict[tuple[str, str], list[Row]] = {}
    for row in rows:
        groups.setdefault((row.path, row.long_name), []).append(row)
    for (path, name), members in groups.items():
        ordered = sorted(members, key=lambda r: (r.start, r.occurrence))
        for number, row in enumerate(ordered, start=1):
            out[row] = (path, name if number == 1 else f"{name}#{number}")
    return out


def bare_name(long_name: str) -> str:
    """The leading token of the long name, before its parameter list (agent-json.md:504)."""
    return long_name.split("(")[0].strip().split(" ")[0]


def _ordinal(row: Row, rows: list[Row]) -> int:
    """1 for the first function of its long name in the file, 2 for the second..."""
    same = [r for r in rows if (r.path, r.long_name) == (row.path, row.long_name)]
    return sorted(same, key=lambda r: (r.start, r.occurrence)).index(row) + 1


def _is_twin(row: Row, rows: list[Row]) -> bool:
    return sum(1 for r in rows if (r.path, r.long_name) == (row.path, row.long_name)) > 1


def handle(row: Row, rows: list[Row]) -> str:
    """The bare identifier, NAME#N for a twin (every member of the group
    numbered in file order), (anonymous)#N for a function with no name
    (CONTEXT.md:32-33). A key differs: the first twin's key keeps the bare
    long name (docs/ratchet.md:42-59)."""
    number, bare = _ordinal(row, rows), bare_name(row.long_name)
    if bare in ("(anonymous)", ""):
        return f"(anonymous)#{number}"
    return f"{bare}#{number}" if _is_twin(row, rows) else bare


def worst_twin(rows: list[Row], path: str, bare: str) -> Row:
    """A bare twin name selects the worst twin (CONTEXT.md:29)."""
    twins = [r for r in rows if r.path == path and bare_name(r.long_name) == bare]
    return max(twins, key=lambda r: r.crap)


# --- the marks file (docs/ratchet.md:20-38) ------------------------------------------------

def mark_value(crap) -> Decimal:
    """A mark is CRAP to four decimals. The docs name no tie rule; kit.exact's
    half-even of the value's exact binary expansion is the one used (ruling D5)."""
    return exact.half_even(crap, 4)


def four(value) -> str:
    return f"{mark_value(value):.4f}"


RECORD = "@crapkit-record-v1\t"
HEADER = ("path", "long_name", "crap")


@dataclass(frozen=True)
class MarksFile:
    stamp: str | None
    keys_version: str | None
    marks: dict


def _fields(line: str) -> list[str] | None:
    """A row's fields: an encoded record's JSON array, a raw row's tab split
    (a raw row starting with # is data), or None for a comment
    (docs/portable-records.md:9-24)."""
    if line.startswith(RECORD):
        import json
        return json.loads(line[len(RECORD):])
    return line.split("\t") if "\t" in line else None


def _comment(line: str, found: dict) -> None:
    text = line.removeprefix("#").strip()
    if text.startswith("crapkit-analysis="):
        found["stamp"] = text
    elif text.startswith("crapkit-stamp=2 lizard="):
        found["lizard"] = text.removeprefix("crapkit-stamp=2 lizard=").split(":")[0]
    elif text.startswith("crapkit-keys="):
        found["keys"] = text.removeprefix("crapkit-keys=")


def scoped_stamp(lizard: str, scopes: dict) -> str:
    """The per-scope form as one value: the lizard version and each scope's
    `#scope` text, sorted by scope name (docs/ratchet.md, What a mark is)."""
    return f"crapkit-stamp=2 lizard={lizard} " + "; ".join(f"{name}: {scopes[name]}" for name in sorted(scopes))


def run_stamp(versions: dict) -> str:
    """The stamp a run's tool versions spell: per scope when it recorded scope
    stamps, each as its `#scope` line spells it, else the single number."""
    if "scope_stamps" not in versions:
        return f"crapkit-analysis={versions['analysis_version']} lizard={versions['lizard']}"
    return scoped_stamp(versions["lizard"], {name: _scope_text(stamp)
                                             for name, stamp in versions["scope_stamps"].items()})


def _pairs(numbers: dict) -> str:
    return "".join(f" {name}={number}" for name, number in sorted(numbers.items()))


def _scope_text(stamp: dict) -> str:
    """`analysis python=13; coverage coveragepy=1`: languages and parsers sorted."""
    coverage = stamp["coverage"]
    mode = coverage if isinstance(coverage, str) else _pairs(coverage)[1:]
    return f"analysis{_pairs(stamp['analysis'])}; coverage {mode}"


def parse_marks(text: str) -> MarksFile:
    """The marks file: stamp comments, a header, one `path, key, crap` row per mark.
    Physical rows split at LF with one trailing CR removed. `text` is the file
    decoded by docs/ratchet.md's rule: UTF-16 behind a UTF-16 byte-order mark,
    else UTF-8 with a UTF-8 BOM dropped, U+FFFD for a byte neither fits."""
    found: dict = {"marks": {}, "scopes": {}}
    for line in (raw.removesuffix("\r") for raw in text.split("\n")):
        _read_line(line, found)
    stamp = scoped_stamp(found["lizard"], found["scopes"]) if "lizard" in found else found.get("stamp")
    return MarksFile(stamp, found.get("keys"), found["marks"])


def _read_line(line: str, found: dict) -> None:
    fields = _fields(line) if line else ()
    if fields is None:
        _comment(line, found)
    elif fields[:1] == ["#scope"] and not _number(fields[2]):
        found["scopes"][fields[1]] = fields[2]
    elif fields and tuple(fields) != HEADER:
        found["marks"][(fields[0], fields[1])] = Decimal(fields[2])


def _number(text: str) -> bool:
    """A `#scope` row whose third field is a number is a mark whose path is `#scope`."""
    try:
        return Decimal(text).is_finite()
    except ArithmeticError:
        return False


# The characters a writer encodes (docs/portable-records.md:68-70).
ENCODED = frozenset("\t\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")


def needs_record(fields: list[str]) -> bool:
    """A row holding an encoded character, or whose first field starts with #."""
    return fields[0].startswith("#") or any(ENCODED.intersection(field) for field in fields)


def mark_line(path: str, key: str, value) -> str | list[str]:
    """One mark's line: the raw row, or the fields an encoded record must hold
    (its JSON spelling is the writer's, so a test compares the decoded array)."""
    fields = [path, key, four(value)]
    return fields if needs_record(fields) else "\t".join(fields)


def dump_marks(marks: MarksFile) -> list:
    """The file a writer leaves: the stamp comments, the header, then one line
    per mark sorted by (path, key name), CRAP to four decimals."""
    head = [f"# {marks.stamp}"] if marks.stamp else []
    head += [f"# crapkit-keys={marks.keys_version}"] if marks.keys_version else []
    rows = [mark_line(path, key, marks.marks[(path, key)]) for path, key in sorted(marks.marks)]
    return head + ["\t".join(HEADER)] + rows


# --- remedy (README.md:846-853) --------------------------------------------------------------

def remedy(ccn: int, crap, ceiling: int, shares_line: bool) -> str:
    """decompose past the ceiling on ccn; ok at or under it on CRAP; else
    split-lines when another function shares the lines or a Python def's body
    starts on its signature's last line; else add-tests."""
    if ccn > ceiling:
        return "decompose"
    if crap <= ceiling:
        return "ok"
    return "split-lines" if shares_line else "add-tests"


# --- the three gates and verify (docs/ratchet.md:88-112, 627-677) --------------------------

def within_mark(crap, mark: Decimal | None) -> bool:
    """rescore --gate and verify pardon a function at or under its mark,
    compared at the four decimals the mark is stored at."""
    return mark is not None and mark_value(crap) <= mark


def verify_gate(row: Row, touched: bool, ceiling: int, mark: Decimal | None) -> bool:
    """A touched function over its ceiling and past any mark it carries."""
    return touched and row.crap > ceiling and not within_mark(row.crap, mark)


def hook_range(ccn: int, cc_only: bool = False) -> tuple[Fraction, Fraction]:
    """What a staged blob says of a function's CRAP (docs/ratchet.md, the
    commit gate): from its ccn, every branch run, up to its CRAP with none
    run, ccn^2 + ccn, or ccn in a coverage_optional scope."""
    return exact.crap(ccn, 1), Fraction(ccn) if cc_only else exact.crap(ccn, 0)


# The base ccn a caller passes when it models no diff base, as a gate handed
# no base fetch judges: an unproven function stays unproven.
UNASKED = "unasked"


def hook_finding(ccn: int, ceiling: int, mark: Decimal | None, cc_only: bool = False,
                 base_ccn: int | None | str = UNASKED) -> str | None:
    """The pre-commit hook on one staged function: nothing at or under its
    ceiling; over it, unmarked, or else its range held against the mark at
    the mark's 4 places: the whole range at or under it is pardoned, a ccn
    above it is a marked rise, and a range across it is unproven. An unproven
    function whose ccn rose above `base_ccn`, its ccn at the diff base, or
    that the base holds no function for (`base_ccn` None) is an unproven rise."""
    if ccn <= ceiling:
        return None
    if mark is None:
        return "over_ceiling"
    low, high = hook_range(ccn, cc_only)
    if mark_value(high) <= mark:
        return "pardoned"
    if mark_value(low) > mark:
        return "marked_rise"
    return "unproven_rise" if rose(ccn, base_ccn) else "unproven"


def rose(ccn: int, base_ccn: int | None | str) -> bool:
    """docs/ratchet.md, the commit gate: the ccn rose above its ccn at the diff
    base, or the base holds no function under its key."""
    return base_ccn is None or (base_ccn != UNASKED and ccn > base_ccn)


def hook_gate(ccn: int, ceiling: int, mark: Decimal | None, cc_only: bool = False,
              base_ccn: int | None | str = UNASKED) -> bool:
    """The pre-commit hook refuses a staged function over its ceiling that no
    mark covers, and a marked one whose ccn alone puts its CRAP past the mark
    at any coverage. A pardoned or unproven function passes, a warned one
    (an unproven rise) too: the warn changes no exit code."""
    return hook_finding(ccn, ceiling, mark, cc_only, base_ccn) in ("over_ceiling", "marked_rise")


def hook_warns(ccn: int, ceiling: int, mark: Decimal | None, base_ccn: int | None,
               cc_only: bool = False) -> bool:
    """The hook names the function in its warn block on stderr, and it leaves
    the count line."""
    return hook_finding(ccn, ceiling, mark, cc_only, base_ccn) == "unproven_rise"


def advisory_gate(ccn: int, ceiling: int, mark: Decimal | None, cc_only: bool = False,
                  base_ccn: int | None | str = UNASKED) -> bool:
    """claude-hook sees the edited file: ccn, no coverage, and the ccn at
    HEAD. It holds the file's range against the mark by the commit gate's
    rule (docs/ratchet.md:276-280, the advisory hook), and speaks on every
    function the hook refuses and every one it warns about."""
    return hook_finding(ccn, ceiling, mark, cc_only, base_ccn) in ("over_ceiling", "marked_rise", "unproven_rise")


def regression(crap, mark: Decimal | None) -> bool:
    """A marked function whose CRAP rose above its mark, touched or not."""
    return mark is not None and mark_value(crap) > mark


def unmarked_debt(rows: list[Row], ceiling: int, marks: dict) -> int:
    """Functions over their ceiling carrying no mark: the worst row per key
    (agent-json.md: unmarked_over_target)."""
    worst = worst_per_key(rows)
    return sum(1 for key, row in worst.items() if row.crap > ceiling and key not in marks)


def worst_per_key(rows: list[Row]) -> dict:
    """The worst row under each ratchet key (two scopes can score one span twice)."""
    worst: dict = {}
    for row, key in sorted(keys(rows).items(), key=lambda item: item[0].crap):
        worst[key] = row
    return worst


# --- tighten and damping (docs/ratchet.md:627-714, configuration.md:104) --------------------

JUMP = Fraction(2)


def moved_past(before, after, jump=JUMP) -> bool:
    """configuration.md:104 calls tighten_max_jump a factor, a number >= 1: two
    measurements further apart than that ratio are the measurement talking."""
    low, high = sorted((Fraction(before), Fraction(after)))
    return low <= 0 or high / low > jump


def tighten(marks: dict, fresh: dict, ceiling: int, previous: dict | None = None,
            jump=JUMP) -> dict:
    """The marks after a green verify: at or under the ceiling drops the mark,
    over it keeps the lower of mark and fresh score, absent keeps the mark. A
    key the same commit's previous trusted run measured further than `jump`
    away is held."""
    out = {}
    for key, mark in marks.items():
        out.update(_tightened(key, mark, fresh, ceiling, previous or {}, jump))
    return out


def _tightened(key, mark, fresh, ceiling, previous, jump) -> dict:
    if key not in fresh:
        return {key: mark}
    crap = fresh[key]
    if key in previous and moved_past(previous[key], crap, jump):
        return {key: mark}
    if crap <= ceiling:
        return {}
    return {key: min(mark, mark_value(crap))}


# --- seed and prune (docs/ratchet.md:157-213, 406-429) ------------------------------------

def seed_needs_reason(marks: dict, fresh: dict, ceiling: int,
                      held: set | frozenset | None) -> frozenset:
    """Added marks on functions the marks file's newest committed revision did
    not hold (docs/ratchet.md:411-429). Before any marks commit (`held` is
    None) every function counts as held, so none needs `--reason`."""
    if held is None:
        return frozenset()
    return frozenset(key for key, crap in fresh.items()
                     if crap > ceiling and key not in marks and key not in held)


def seed(marks: dict, fresh: dict, ceiling: int,
         held: set | frozenset | None = None,
         reason: str | None = None) -> tuple[dict, int, int]:
    """Mark every function over its ceiling at its score; a mark only lowers.
    Returns the marks, how many were added, how many tightened.

    When `held` names the keys at the marks file's newest committed revision
    and any newly added mark sits outside `held` without a valid `--reason`,
    seed refuses (exit 3) and leaves `marks` unchanged (docs/ratchet.md:411-429)."""
    valid_reason = (reason is not None and bool(reason.strip())
                    and not any(ch in reason for ch in ("\t", "\n", "\r")))
    if seed_needs_reason(marks, fresh, ceiling, held) and not valid_reason:
        return dict(marks), 0, 0
    out, added, lowered = dict(marks), 0, 0
    for key, crap in fresh.items():
        if crap <= ceiling:
            continue
        value = mark_value(crap)
        if key not in out:
            out[key], added = value, added + 1
        elif value < out[key]:
            out[key], lowered = value, lowered + 1
    return out, added, lowered


def prune(marks: dict, present: set) -> dict:
    """Drop the marks whose function the run does not hold."""
    return {key: value for key, value in marks.items() if key in present}


def follow_renames(marks: dict, present: set, renames: dict) -> dict:
    """docs/ratchet.md:418-424: a mark moves to the path git renamed its file
    to when its function is gone from the recorded path and the same key name
    exists at the destination. `renames` maps old path to new path."""
    out = {}
    for (path, name), value in marks.items():
        moved = (renames.get(path), name)
        out[moved if (path, name) not in present and moved in present else (path, name)] = value
    return out


# --- the metric stamp (docs/ratchet.md:297-332) ----------------------------------------------

STAMP_OF_WRITE = {"seed": "run", "prune": "recorded", "move": "recorded", "merge": "recorded",
                  "tighten": "running", "override": "running", "hook-override": "recorded"}


def stamp_after(write: str, recorded: str | None, running: str, run: str | None = None) -> str:
    """The stamp a write leaves. A file a recorded-stamp write creates takes
    the running metric. Seed and prune refuse marks a newer crapkit or lizard
    recorded before they write, so no write here restamps those."""
    source = STAMP_OF_WRITE[write]
    if source == "run":
        return run
    if source == "recorded":
        return recorded or running
    return running


def stamp_refused(recorded: str | None, running: str) -> bool:
    """verify refuses marks recorded under another metric; an absent stamp warns."""
    return recorded is not None and recorded != running


# --- the merge driver (docs/ratchet.md:486-538) --------------------------------------------

def merge(base: dict, ours: dict, theirs: dict) -> dict:
    """Per key, the side that changed wins over the side that did not; when both
    changed, the lower value wins, because a mark can only fall. An add/add
    merge hands the driver an empty base, and base = {} gives the union the docs
    name: each mark both sides hold at the lower value."""
    out = {}
    for key in set(base) | set(ours) | set(theirs):
        value = _merged(base.get(key), ours.get(key), theirs.get(key))
        if value is not None:
            out[key] = value
    return out


def _merged(base, ours, theirs):
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    return _lower(ours, theirs)


def _lower(ours, theirs):
    """Both sides changed the key: the lower surviving value."""
    present = [value for value in (ours, theirs) if value is not None]
    return min(present) if present else None


# --- test failures (CONTEXT.md:76-88, docs/lanes.md:1310-1345) -------------------------------

@dataclass(frozen=True)
class Failures:
    new: tuple
    forgiven: tuple
    retried: tuple


def failures(fresh: dict, baseline_failed: set, baseline_retried: set,
             passed_retry: dict) -> Failures:
    """fresh: {test id: set of lanes that failed it}. A baseline's retried
    passes never count as its failures. A new failure drops out only when every
    lane that failed it reran it and it passed (passed_retry: {id: lanes}).
    baseline_failed holds each lane's list; for a lane the baseline recorded no
    list for, the newest trusted run at or behind it that did stands in
    (CONTEXT.md, Forgiven failure), and the caller resolves that first."""
    base = baseline_failed - baseline_retried
    new = sorted(set(fresh) - base)
    retried = [test for test in new if _passed_everywhere(fresh[test], passed_retry.get(test))]
    return Failures(tuple(t for t in new if t not in retried),
                    tuple(sorted(set(fresh) & base)), tuple(retried))


def _passed_everywhere(failed_in: set, passed_in: set | None) -> bool:
    return bool(failed_in) and failed_in <= (passed_in or set())


def dirty_failures(new: list[str], dirty_paths: set[str]) -> list[str]:
    """New failures whose test id names a file with uncommitted edits, in the
    repo-path form or pytest's dotted-module form (agent-json.md, Dirty attribution)."""
    forms = set(dirty_paths) | {path.removesuffix(".py").replace("/", ".") for path in dirty_paths}
    return [test for test in new if test.split("::")[0] in forms]


def suite_dropped(before: int | None, now: int | None) -> bool:
    """coverage warns when a lane's test total fell more than 10% below the last
    trusted run's; an absent count compares nothing."""
    if before is None or now is None:
        return False
    return Fraction(before - now, 1) > Fraction(before, 10)


# --- lane reuse (docs/lanes.md:1215-1372) -------------------------------------------------------

# `--reuse-unchanged` names the first condition that failed, in the order the
# docs list them. A lane without `inputs` answers for the whole tree, the
# config, the crapkit version and the inherited environment. A lane with
# `inputs` answers for its own paths, its own lane table and the crapkit
# version, and compares trees, not history: an amend or a rebase that leaves
# the inputs alone reuses it, while a stamp commit this clone does not hold
# ("commit absent") and a git read of its inputs that failed ("inputs unread")
# rerun it. A stamp commit that is no longer behind HEAD is no condition of its
# own, and the docs list none: a lane with `inputs` compares trees, and a lane
# without them reruns on HEAD's move ("head").
REUSE_ORDER = ("no artifact", "wrote none", "no proof", "uncommitted", "head", "crapkit.toml",
               "lane table", "crapkit version", "environment", "inputs", "inputs unread",
               "commit absent", "bytes")
WITH_INPUTS = frozenset({"no artifact", "wrote none", "no proof", "lane table", "crapkit version",
                         "inputs", "inputs unread", "commit absent", "bytes"})
WHOLE_TREE = frozenset(REUSE_ORDER) - {"inputs", "inputs unread", "commit absent"}


def rerun_condition(failed: set, with_inputs: bool = False) -> str | None:
    """The condition a rerun names, or None when the lane is reused."""
    counted = WITH_INPUTS if with_inputs else WHOLE_TREE
    return next((name for name in REUSE_ORDER if name in failed and name in counted), None)


def _under(path: str, prefix: str) -> bool:
    prefix = prefix.rstrip("/")
    return path == prefix or path.startswith(prefix + "/")


def lines_stale(path: str, scope_paths: tuple, changed: set) -> bool:
    """A file's dark lines go null once that file, under the lane's scopes,
    holds other content than the lane's run left it with, uncommitted edits
    included; every other file keeps its lines (docs/lanes.md, Reusing
    artifacts: "Moved" is about content)."""
    return path in changed and reaches([path], scope_paths)


def reaches(paths, scope_paths: tuple) -> bool:
    """Some path sits at or under some scope path."""
    return any(_under(path, scope) for path in paths for scope in scope_paths)


def reach_verdict(paths: list[str], root: str, scope_paths: tuple) -> str:
    """What a coveragepy lane whose artifact names `paths` gets (docs/lanes.md,
    An artifact that measured a different tree; an istanbul reader rebases every
    path that resolves under the checkout, so it never reads "absolute"):
    "ok" when any path reaches a scope (zero overlap is the whole test);
    otherwise "other tree" when any path is outside the root or climbs out of
    it, "absolute" when every such path is absolute under the root, and "warn"
    for in-tree relative paths."""
    if reaches(paths, scope_paths):
        return "ok"
    if any(_outside(path, root) for path in paths):
        return "other tree"
    return "absolute" if any(map(_absolute, paths)) else "warn"


def _outside(path: str, root: str) -> bool:
    """Climbing out, or absolute and not under this checkout's root."""
    return path.startswith("../") or (_absolute(path) and not _under(path, root))


def _absolute(path: str) -> bool:
    """/x, or a drive letter and a slash (C:/x)."""
    return path.startswith("/") or path[1:3] == ":/"


# --- overrides (docs/ratchet.md:716-776, 813-815) --------------------------------------------

def override_refusal(reason: str, alert: bool, regressions: int, new_failures: int,
                     unread: int = 0) -> str | None:
    """Why `verify --override` grants nothing, or None when it may grant. A
    ratchet regression, a new test failure or an unread file in the same run
    refuses it: none of them is debt a mark can carry."""
    if not reason.strip():
        return "blank reason"
    if not alert:
        return "no alert_command"
    if regressions + new_failures + unread:
        return "regression, new failure or unread file"
    return None


# --- retention (README.md:816) -----------------------------------------------------------------

def keep_set(runs: list[Run], keep: int, override_runs: set[int], digest_pair: set[int]) -> set[int]:
    """`runs prune --keep N` keeps the newest N trusted runs, the digest pair,
    every passing verify baseline, every run an override names, and the newest
    non-hook run. It is a floor, not a cap. "Every passing verify baseline" is
    read as every passing verify, the run kind that can serve as a baseline;
    the older reading, every run some passing verify measured against, keeps
    runs no reader picks again. The taint rule's runs are kept too (ruling V1),
    and so are the dirty runs verify passed over (dirty_runs)."""
    passing = [run.id for run in runs if _passed(run)]
    non_hook = [run.id for run in runs if run.kind != HOOK][-1:]
    return set(chain(_newest_trusted(runs, keep), digest_pair, passing, override_runs, non_hook,
                     taint_runs(runs), dirty_runs(runs)))


def taint_runs(runs: list[Run]) -> set[int]:
    """The runs verify's pick and its taint warning name (README.md, The taint
    rule): the baseline, the newest trusted run the rule passed over, and every
    failed verify after the baseline. README.md:816 does not list them; a prune
    that dropped them would move the baseline past the findings the rule
    protects, so they are the doc gap ruling V1 records."""
    picked = baseline(runs)
    after = runs[runs.index(picked) + 1:] if picked else runs
    named = chain([picked] if picked else [], list(filter(trusted, after))[-1:], filter(_failed, after))
    return {run.id for run in named}


def dirty_runs(runs: list[Run]) -> set[int]:
    """The dirty trusted runs newer than verify's pick, every one of them when
    it picks none: the runs its warning names and offers to `--baseline ID`
    (docs/ratchet.md:289-315). A prune that dropped one would make that offer
    name a run that is gone; README.md:1285's list does not name them either,
    the same gap as the taint rule's runs."""
    picked = baseline(runs)
    return {run.id for run in runs if run.dirty and trusted(run) and run.id > (picked.id if picked else 0)}


def _newest_trusted(runs: list[Run], keep: int) -> list[int]:
    ids = [run.id for run in runs if trusted(run)]
    return ids[len(ids) - keep:] if keep > 0 else []


# --- claims (agent-json.md:236-254) ----------------------------------------------------------

def claim_closes(crap, ceiling: int, commit_in_history: bool) -> bool:
    """verify releases a claim once the function sits at its ceiling or its
    commit leaves the history."""
    return crap <= ceiling or not commit_in_history
