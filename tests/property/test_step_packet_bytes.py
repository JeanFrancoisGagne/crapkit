"""Property tests for `step.render_text` byte cap, byte count, and determinism.

Accuracy checks over random step result payloads:
1. Encoded UTF-8 length is always at most `cap_bytes` (2,000).
2. The printed byte count in the packet footer equals `len(text.encode("utf-8"))`.
3. Every visible row is either rendered or counted in the omitted count.
4. Two calls on one JSON produce identical UTF-8 bytes.
"""
from __future__ import annotations

import random
import re

import pytest

from crapkit import invocation, step

_BYTE_LINE = re.compile(r"^packet: (\d+) bytes \((\d+) left out, cap (\d+)\)$", re.MULTILINE)
_REST_LINE = re.compile(r"^  \.\.\. (\d+) more row\(s\) left out$", re.MULTILINE)
_ADVISORY = frozenset({"over_ceiling", "marked_rise", "unproven_rise"})


def _visible_count(doc: dict) -> int:
    total = 0
    for root in doc["roots"]:
        for fn in root["functions"]:
            if fn["finding"] == "back_under":
                total += 1
            elif fn["finding"] in _ADVISORY and fn["history"]["status"] != "same":
                total += 1
    return total


def _assert_packet_invariants(doc: dict) -> None:
    first = step.render_text(doc)
    second = step.render_text(doc)
    assert first.encode("utf-8") == second.encode("utf-8")

    cap = doc.get("cap_bytes", 2000)
    encoded = first.encode("utf-8")
    assert len(encoded) <= cap

    if not first:
        return

    match = _BYTE_LINE.search(first)
    assert match is not None, f"missing packet footer:\n{first}"
    printed_bytes, left_out, printed_cap = int(match.group(1)), int(match.group(2)), int(match.group(3))
    assert printed_bytes == len(encoded)
    assert printed_cap == cap

    rest = _REST_LINE.search(first)
    if left_out > 0:
        assert rest is not None and int(rest.group(1)) == left_out
    else:
        assert rest is None

    if doc["outcome"] == "advice":
        shown = sum(1 for line in first.splitlines() if line.startswith("  ccn "))
        assert shown + left_out == _visible_count(doc)


def _random_doc(rng: random.Random) -> dict:
    cov_source = rng.choice(["last_run", "none"])
    store = None if cov_source == "last_run" else rng.choice([None, "missing", "needs-migration", "unreadable"])
    n_fns = rng.randint(0, 45)
    paths = [f"pkg/mod_{i}.py" for i in range(rng.randint(1, 4))]
    files = [
        {"path": p, "scope": "pkg", "ceiling": 6, "state": "judged", "reason": None}
        for p in paths
    ]
    functions = []
    for idx in range(n_fns):
        finding = rng.choice(["over_ceiling", "marked_rise", "unproven_rise", "carried", "back_under"])
        ccn = rng.randint(4, 25)
        status = "back_under" if finding == "back_under" else rng.choice(["new", "changed", "same"])
        was = None if status == "new" else {"ccn": rng.randint(5, 25), "step": rng.randint(1, 20)}
        has_cov = cov_source == "last_run" and rng.random() < 0.7
        cov = round(rng.random(), 4) if has_cov else None
        crap = round(ccn * ccn * ((1.0 - cov) ** 3) + ccn, 4) if cov is not None else None
        bounds = None if crap is not None else {"low": float(ccn), "high": float(ccn * ccn + ccn)}
        name_len = rng.choice([8, 20, 60, 140])
        suffix = "é" if rng.random() < 0.1 else "a"
        handle = f"fn_{idx}_{suffix * name_len}( x )"
        functions.append({
            "path": rng.choice(paths),
            "line": 1 + idx * 5,
            "handle": handle,
            "ccn": ccn,
            "finding": finding,
            "mark": 12.5 if finding in ("marked_rise", "unproven_rise", "carried") else None,
            "base_ccn": rng.choice([None, ccn - 1]) if finding == "unproven_rise" else None,
            "carried_from": None,
            "mark_ambiguity": None,
            "crap": crap,
            "cov": cov,
            "crap_bounds": bounds,
            "history": {"status": status, "was": was},
        })
    visible = any(
        fn["finding"] == "back_under"
        or (fn["finding"] in _ADVISORY and fn["history"]["status"] != "same")
        for fn in functions
    )
    outcome = "advice" if visible else "silent"
    return {
        "event": "end",
        "session": "prop",
        "step": 2,
        "outcome": outcome,
        "coverage_source": cov_source,
        "store": store,
        "cap_bytes": 2000,
        "roots": [{"root": "/home/user/repo", "files": files, "functions": functions}],
    }


def test_random_step_results_hold_byte_cap_and_exact_byte_count(monkeypatch):
    """Deterministic multi-seed property test (runs even without hypothesis)."""
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    rng = random.Random(20261206)
    for _ in range(150):
        _assert_packet_invariants(_random_doc(rng))


def test_hypothesis_step_packet_byte_cap_and_exact_count(monkeypatch):
    """Hypothesis property test over random step results, including long names and UTF-8."""
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")

    fn_st = st.fixed_dictionaries({
        "path": st.sampled_from(["calc/a.py", "calc/b.py", "pkg/caf\u00e9.py"]),
        "line": st.integers(min_value=1, max_value=500),
        "handle": st.text(alphabet="abcdefghijklmnopqrstuvwxyz_0123456789()\u00e9 ", min_size=3, max_size=90),
        "ccn": st.integers(min_value=4, max_value=30),
        "finding": st.sampled_from(["over_ceiling", "marked_rise", "unproven_rise", "carried", "back_under"]),
        "cov": st.one_of(st.none(), st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)),
        "status": st.sampled_from(["new", "changed", "same"]),
    })

    @hypothesis.settings(max_examples=80, deadline=None, derandomize=True, database=None)
    @hypothesis.given(
        st.lists(fn_st, min_size=0, max_size=35),
        st.sampled_from(["last_run", "none"]),
        st.sampled_from([None, "missing", "needs-migration", "unreadable"]),
    )
    def check(raw_fns, cov_source, store_reason):
        functions = []
        for item in raw_fns:
            finding = item["finding"]
            ccn = item["ccn"]
            status = "back_under" if finding == "back_under" else item["status"]
            was = None if status == "new" else {"ccn": ccn + 1, "step": 1}
            cov = item["cov"] if cov_source == "last_run" else None
            crap = (ccn * ccn * ((1.0 - cov) ** 3) + ccn) if cov is not None else None
            bounds = None if crap is not None else {"low": float(ccn), "high": float(ccn * ccn + ccn)}
            functions.append({
                "path": item["path"],
                "line": item["line"],
                "handle": item["handle"],
                "ccn": ccn,
                "finding": finding,
                "mark": 10.0 if finding in ("marked_rise", "unproven_rise", "carried") else None,
                "base_ccn": ccn - 1 if finding == "unproven_rise" else None,
                "carried_from": None,
                "mark_ambiguity": None,
                "crap": crap,
                "cov": cov,
                "crap_bounds": bounds,
                "history": {"status": status, "was": was},
            })
        paths = sorted({fn["path"] for fn in functions}) or ["calc/a.py"]
        files = [{"path": p, "scope": "calc", "ceiling": 6, "state": "judged", "reason": None} for p in paths]
        visible = any(
            fn["finding"] == "back_under"
            or (fn["finding"] in _ADVISORY and fn["history"]["status"] != "same")
            for fn in functions
        )
        doc = {
            "event": "end",
            "session": "hyp",
            "step": 2,
            "outcome": "advice" if visible else "silent",
            "coverage_source": cov_source,
            "store": None if cov_source == "last_run" else store_reason,
            "cap_bytes": 2000,
            "roots": [{"root": "/home/user/repo", "files": files, "functions": functions}],
        }
        _assert_packet_invariants(doc)

    check()
