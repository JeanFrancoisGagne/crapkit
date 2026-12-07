"""The expression reader's typed mode belongs to cache identity."""
from crapkit.analyze import analyze_files


def test_jsx_cache_cannot_answer_for_a_cold_tsx_generic_call(tmp_path):
    """Same bytes, different reader: the jsx entry must not answer for the tsx.

    In JavaScript/JSX the comma inside `<T, U>` ends the expression arrow, so
    `|| x` falls outside it (ccn 1). In TypeScript/TSX `<T, U>` is a generic
    call's type-argument list, so `|| x` stays inside the arrow (ccn 2). A cache
    keyed loosely enough to serve the jsx row for case.tsx would under-score it.
    """
    source = 'const f = x => pair<T, U>(x) || x;\n'
    for path in ('case.jsx', 'case.tsx'):
        (tmp_path / path).write_text(source, encoding='utf-8')
    jsx, hits, cache = analyze_files(tmp_path, ['case.jsx'], cache={})
    assert hits == 0
    assert [row.ccn_std for row in jsx['case.jsx']] == [1]

    cold, _, _ = analyze_files(tmp_path, ['case.tsx'], cache={})
    warm, warm_hits, _ = analyze_files(tmp_path, ['case.tsx'], cache=cache)

    assert warm_hits == 0
    assert [row.ccn_std for row in cold['case.tsx']] == [2]
    assert warm['case.tsx'] == cold['case.tsx']


def test_jsx_to_tsx_rename_reanalyzes_and_same_mode_rename_hits(tmp_path):
    source = 'const f = [(x) => x + 1, (x) => x + 2];\n'
    old = tmp_path / 'case.jsx'
    old.write_text(source, encoding='utf-8')
    _, _, cache = analyze_files(tmp_path, ['case.jsx'], cache={})
    old.rename(tmp_path / 'case.tsx')
    renamed, hits, cache = analyze_files(tmp_path, ['case.tsx'], cache=cache)
    cold, _, _ = analyze_files(tmp_path, ['case.tsx'], cache={})
    assert hits == 0
    assert renamed == cold
    (tmp_path / 'case.tsx').rename(tmp_path / 'next.tsx')
    renamed, hits, _ = analyze_files(tmp_path, ['next.tsx'], cache=cache)
    assert hits == 1
    assert [row._replace(path='case.tsx') for row in renamed['next.tsx']] == cold['case.tsx']
