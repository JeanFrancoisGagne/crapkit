"""keys.resolve and keys.pair_moves: which mark judges a function, and which
key that left a file pairs with a key that arrived in it.

The calc is mark identity and move pairing. Three checks:

1. The hand table below, one row per case the ticket names.
2. A property: every marked function of a twin-free file resolves Exact, and
   `key_name` and `split_ordinal` round-trip for every ordinal.
3. An independent pairing model, written from the carry rule's words and docs/ratchet.md's
   key format, that imports no crapkit module. It agrees with `pair_moves` on
   every pair and every unpaired key.

Checks 2 and 3 each run twice. An exhaustive driver walks every case over a
small pool of keys and needs nothing beyond the dev extra, so CI's unit legs
run it. A hypothesis driver generates wider cases; it imports hypothesis
inside the test, so the module still loads where hypothesis is absent (CI's
unit job installs only `.[dev]`) and that driver skips there.

The carry rule: a mark carries to a function only when the function's own key
has no mark, its old key left the file, and exactly one mark in that file
shares its bare name. Twins and anonymous functions never carry.
"""
from __future__ import annotations

import itertools

import pytest

from crapkit import keys
from crapkit.keys import Carry, Exact, Refused, Twin
from crapkit.ratchet import RatchetEntry, checked_key_version
from crapkit.score import ScoredRow
from marks_history_repo import NEW, OLD, PATH, REKEYED, SECOND, SEEDED, TWIN, keys_of

OTHER = "calc/other.py"


def at(*names: str, path: str = PATH) -> set[tuple[str, str]]:
    return {(path, name) for name in names}


def key(name: str, path: str = PATH) -> tuple[str, str]:
    return path, name


# (case, the function asked about, the file's functions, the marked keys, the answer)
HAND = [
    ("exact key", "classify( a , b )", at("classify( a , b )"), at("classify( a , b )"),
     Exact(key("classify( a , b )"))),
    ("an unmarked function with no candidate answers its own key", "f( x )", at("f( x )"),
     at("g( y )"), Exact(key("f( x )"))),
    ("twin #2", "classify( a )#2", at("classify( a )", "classify( a )#2"),
     at("classify( a )", "classify( a )#2"), Twin(key("classify( a )#2"), 2)),
    ("an unmarked twin with no candidate answers its own key", "classify( a )#2",
     at("classify( a )", "classify( a )#2"), at("classify( a )"),
     Twin(key("classify( a )#2"), 2)),
    ("carry with one bare-name match", NEW, at(NEW), at(OLD), Carry(key(OLD), key(NEW))),
    ("the old key still in the file: no carry", NEW, at(OLD, NEW), at(OLD), Exact(key(NEW))),
    ("(anonymous) never carries", "(anonymous) ( z )", at("(anonymous) ( z )"),
     at("(anonymous) ( y )"), Exact(key("(anonymous) ( z )"))),
    ("an anonymous twin never carries", "(anonymous)#2", at("(anonymous)", "(anonymous)#2"),
     at("(anonymous)", "(anonymous) ( y )"), Twin(key("(anonymous)#2"), 2)),
    ("a mark in another file never carries", NEW, at(NEW), at(OLD, path=OTHER), Exact(key(NEW))),
    ("Rust and Go spellings carry by the leading token", "route cmd : & Cmd , x : u8",
     at("route cmd : & Cmd , x : u8"), at("route cmd : & Cmd"),
     Carry(key("route cmd : & Cmd"), key("route cmd : & Cmd , x : u8"))),
    ("a C++ overload carries while its sibling keeps its exact mark", "f( int , int )",
     at("f( int , int )", "f( double )"), at("f( int )", "f( double )"),
     Carry(key("f( int )"), key("f( int , int )"))),
    ("the C++ sibling keeps its exact mark", "f( double )",
     at("f( int , int )", "f( double )"), at("f( int )", "f( double )"), Exact(key("f( double )"))),
    ("a case-only change does not carry", "classify( a )", at("classify( a )"),
     at("Classify( a )"), Exact(key("classify( a )"))),
]

# (case, the function asked about, the file's functions, the marked keys, every key the refusal names)
REFUSED = [
    ("two bare-name candidates", NEW, at(NEW), at(OLD, "classify( x )"),
     [NEW, OLD, "classify( x )"]),
    ("two unmarked functions share the bare name", NEW, at(NEW, "classify( y )"), at(OLD),
     [NEW, "classify( y )", OLD]),
    ("twins (#2) never carry", TWIN, at(NEW, TWIN), at(NEW, OLD), [TWIN, OLD]),
    ("a twin's mark never carries", NEW, at(NEW), at("classify#2"), [NEW, "classify#2"]),
]






def assert_names_the_ambiguity(text: str, named: list[str]) -> None:
    """The file, every candidate key, the explicit form, on one ASCII line."""
    assert text.startswith(f"{PATH}: ")
    for name in named:
        assert f'"{name}"' in text
    assert "ratchet move --function" in text
    assert text.isascii() and "\n" not in text












def scored(name: str, start: int) -> ScoredRow:
    """A row with no recorded within-line position, as a legacy reader wrote it."""
    return ScoredRow("src", PATH, name, start, start + 2, 9, 9, 9, 3, 1, 1, 0.0, "measured", 90.0,
                     "decompose")


UNPROVED = f"path\tlong_name\tcrap\n{PATH}\t{OLD}\t7.0000\n{PATH}\tgrade( a )\t4.0000\n"
# NEW took OLD's bare name, and two `grade( a )` open on one line: a legacy collision.
COLLIDED = [scored(NEW, 3), scored("grade( a )", 9), scored("grade( a )", 9)]




# --- pair_moves -----------------------------------------------------------------















# --- pair_path_moves ------------------------------------------------------------

MOVED_TO = "calc/grading.py"

# (case, the dropped marks, the added marks, the pairs)
PATH_MOVES = [
    ("one of each pairs", {key("f( )"): 7.0}, {key("f( )", MOVED_TO): 7.0}, [(key("f( )"), key("f( )", MOVED_TO))]),
    ("two of each give no pair", {key("f( )"): 7.0, key("f( )", OTHER): 7.0},
     {key("f( )", MOVED_TO): 7.0, key("f( )", "lib/f.py"): 7.0}, []),
    ("two drops and one add give no pair", {key("f( )"): 7.0, key("f( )", OTHER): 7.0},
     {key("f( )", MOVED_TO): 7.0}, []),
    ("a different value gives no pair", {key("f( )"): 7.0}, {key("f( )", MOVED_TO): 6.5}, []),
    ("another key name gives no pair", {key(OLD): 7.0}, {key(NEW, MOVED_TO): 7.0}, []),
    ("a twin pairs with the same twin key name", {key("f( )#2"): 7.0}, {key("f( )#2", MOVED_TO): 7.0},
     [(key("f( )#2"), key("f( )#2", MOVED_TO))]),
    ("a twin never pairs with its bare name", {key("f( )#2"): 7.0}, {key("f( )", MOVED_TO): 7.0}, []),
    ("pairs are independent per key name and value", {key("f( )"): 7.0, key("g( )"): 7.0, key("h( )"): 3.0},
     {key("f( )", MOVED_TO): 7.0, key("g( )", MOVED_TO): 7.0, key("h( )", MOVED_TO): 3.0},
     [(key("f( )"), key("f( )", MOVED_TO)), (key("g( )"), key("g( )", MOVED_TO)),
      (key("h( )"), key("h( )", MOVED_TO))]),
]




# The mission-4 probe shapes (tests/unit/test_mission4_probes.py), as pairing rows.





# --- checks 2 and 3: the drivers --------------------------------------------------

def hypothesis_or_skip():
    """hypothesis, its strategies and the settings every driver here runs
    under. No example database, so a run leaves no .hypothesis/ behind."""
    hypothesis = pytest.importorskip("hypothesis")
    return hypothesis, hypothesis.strategies, hypothesis.settings(database=None, deadline=None)


def long_names(st):
    ident = st.from_regex(r"[a-z][a-z_]{0,6}", fullmatch=True)
    params = st.lists(st.sampled_from(["a", "b", "c = None", "x : int"]), max_size=3)
    return st.builds(lambda name, ps: f"{name}( {' , '.join(ps)} )".replace("(  )", "( )"),
                     ident, params)


def cast(pool: list, parts: tuple, *wanted: int) -> set:
    """The pool's members whose part is one of `wanted`."""
    return {member for member, part in zip(pool, parts) if part in wanted}


# --- check 2: a property over twin-free files -------------------------------------

def assert_marked_functions_resolve_exact(functions: set, marked: set, left: set) -> None:
    held, marks = at(*functions), at(*marked) | at(*(left - functions))
    for name in marked:
        assert keys.resolve(key(name), held, marks) == Exact(key(name))


def assert_round_trip(long_name: str, ordinal: int) -> None:
    assert keys.split_ordinal(keys.key_name(long_name, ordinal)) == (long_name, ordinal)


# Each name takes one of four parts in a file: 0 absent, 1 an unmarked
# function, 2 a marked function, 3 a mark whose function left the file.
TWIN_FREE = [OLD, NEW, "classify( x )", "classify( )", "grade( a )", "(anonymous) ( z )"]
ROUND_TRIP = TWIN_FREE + ["(anonymous)", "op#( a )"]










# --- check 3: an independent pairing model ----------------------------------------

def model_bare(name: str) -> str:
    """docs/ratchet.md's key: the long name, then `#N` for the Nth twin. The
    bare name is the long name up to its first `(`."""
    return model_split(name)[0].split("(")[0]


def model_split(name: str) -> tuple[str, int]:
    head, sep, tail = name.rpartition("#")
    return (head, int(tail)) if sep and tail.isdigit() and int(tail) > 1 else (name, 1)


def model_pairs(path: str, dropped: set, added: set) -> tuple[set, set]:
    """The carry rule: a key that left the file pairs with a key that arrived in it when
    they share a bare name, exactly one of each in the file holds it, and
    neither is a twin or anonymous. Everything else stays unpaired."""
    gone = [d for d in dropped if d[0] == path]
    came = [a for a in added if a[0] == path]
    pairs = set()
    for old in gone:
        bare = model_bare(old[1])
        rivals = [d for d in gone if model_bare(d[1]) == bare]
        takers = [a for a in came if model_bare(a[1]) == bare]
        if bare and len(rivals) == 1 and len(takers) == 1 and not twin(old) and not twin(takers[0]):
            pairs.add((old, takers[0]))
    paired = {k for pair in pairs for k in pair}
    return pairs, (dropped | added) - paired


def twin(key: tuple[str, str]) -> bool:
    return model_split(key[1])[1] > 1


def assert_pairing_agrees(dropped: set, added: set) -> None:
    moves = keys.pair_moves(PATH, dropped, added)

    assert (set(moves.pairs), set(moves.unpaired)) == model_pairs(PATH, dropped, added)
    assert len(moves.unpaired) == len(set(moves.unpaired))


# Each key takes one of three parts: 0 untouched, 1 dropped, 2 added. The pool
# holds two candidates and a twin under one bare name, a twin of the new key, a
# second bare name, both anonymous spellings and a key in another file.
PAIRING = [key(OLD), key(NEW), key("classify( x )"), key("classify#2"), key(TWIN),
           key("grade( a )"), key("(anonymous)"), key("(anonymous) ( z )"), key(NEW, OTHER)]






# --- keys.carriers: the same rule, asked from the mark's side ----------------------

# (case, the file's functions, the marked keys, {mark name: answer, or the names a refusal holds})
CARRIERS = [
    ("the probe carries", at(NEW), at(OLD), {OLD: Carry(key(OLD), key(NEW))}),
    ("a mark whose key a function holds is absent", at(OLD, NEW), at(OLD), {}),
    ("twins refuse", at(NEW, TWIN), at(OLD), {OLD: [NEW, TWIN, OLD]}),
    ("two leaving marks of one bare name refuse", at(NEW), at(OLD, "classify( x )"),
     {OLD: [NEW, OLD, "classify( x )"], "classify( x )": [NEW, OLD, "classify( x )"]}),
    ("two unmarked functions of one bare name refuse", at(NEW, "classify( q )"), at(OLD),
     {OLD: [NEW, "classify( q )", OLD]}),
    ("no unmarked function of the bare name: absent", at("grade( a )"), at(OLD), {}),
    ("a fixed classify( a ) leaves the carry in place", at("classify( a )", NEW),
     at("classify( a )", OLD), {OLD: Carry(key(OLD), key(NEW))}),
    ("a mark in another file never carries here", at(NEW), at(OLD, path=OTHER), {}),
]




def assert_carriers_agree_with_resolve(functions: set, marked: set) -> None:
    """Each answer `carriers` gives a mark is the one `resolve` gives each
    unmarked function of its bare name, and every Carry `resolve` gives is one
    `carriers` gives."""
    found = keys.carriers(functions, marked)
    for function in functions - marked:
        answer = keys.resolve(function, functions, marked)
        if isinstance(answer, Carry):
            assert found[answer.old_key] == answer
        elif isinstance(answer, Refused):
            assert answer in found.values()
    for mark, answer in found.items():
        assert mark in marked - functions
        if isinstance(answer, Carry):
            assert keys.resolve(answer.new_key, functions, marked) == answer


CARRY_POOL = [OLD, NEW, TWIN, "classify( x )", "classify( q )", "grade( a )", "(anonymous) ( z )"]





