"""A file no reader can tokenize is counted and named, and the run carries on.

Through 0.7.0 the first refusal in a corpus raised, so one unreadable file ended
`coverage`, which left the ratchet unseeded and refused every commit in the
repo, in every language. Refusing to read the file is specified, tested
behaviour; ending the run over it was not.
"""
from unittest.mock import patch

from crapkit import analyze, hook
from crapkit.merge import UnanalyzableFile


UNREADABLE_PY = 'def cut(a,\n        b'


def test_analyze_one_answers_with_the_refusal_instead_of_raising(tmp_path):
    """The pooled worker returns the refusal, because a raise there kills the pool."""
    path = tmp_path / 'source.py'
    path.write_text(UNREADABLE_PY, encoding='utf-8')

    rel, records = analyze.analyze_one((str(path), 'source.py'))

    assert rel == 'source.py'
    assert isinstance(records, UnanalyzableFile)
    assert list(records) == []
    assert 'source.py: the Python reader reached no body' in records.reason

    with patch.object(analyze._Analyzer, 'analyze_source_code', side_effect=RuntimeError('boom')):
        rel_exc, exc_records = analyze.analyze_one((str(path), 'source.py'))
    assert rel_exc == 'source.py'
    assert isinstance(exc_records, UnanalyzableFile)
    assert 'lizard failed on source.py: boom' in exc_records.reason


def test_analyze_source_answers_with_the_refusal_and_names_it(capsys):
    """The hook reads blobs through this door and must survive one bad file."""
    records = analyze.analyze_source('source.py', UNREADABLE_PY)

    assert isinstance(records, UnanalyzableFile)
    assert list(records) == []
    assert 'source.py' in capsys.readouterr().err

    with patch.object(analyze._Analyzer, 'analyze_source_code', side_effect=RuntimeError('boom')):
        exc_records = analyze.analyze_source('source.py', 'def f():\n    return 1\n')
    assert isinstance(exc_records, UnanalyzableFile)
    assert 'lizard failed on source.py: boom' in capsys.readouterr().err


def test_a_long_refusal_list_names_the_first_few_and_counts_the_rest(tmp_path, capsys):
    """Six distinct refusals: five named, the rest counted rather than dumped."""
    names = [f'source{n}.py' for n in range(6)]
    for n, name in enumerate(names):
        (tmp_path / name).write_text(f'# {n}\n' + UNREADABLE_PY, encoding='utf-8')

    fresh, _, cache = analyze.analyze_files(tmp_path, names, cache={})

    err = capsys.readouterr().err
    assert '6 file(s) could not be tokenized' in err
    assert '... and 1 more' in err
    assert cache['entries'] == {}, 'a refusal cached as an empty file goes silent'
    assert all(isinstance(fresh[name], UnanalyzableFile) for name in names)


def test_a_commit_sized_hook_counts_its_refusals_once(capsys):
    """Below the pool threshold the hook reads each blob in-process. It printed a
    `1 file(s)` count per refused file, where the pooled arm and every other run
    print one count over all of them."""
    blobs = {f"source{n}.py": f"# {n}\n{UNREADABLE_PY}".encode() for n in range(2)}

    records = hook.staged_records(blobs)

    err = capsys.readouterr().err
    assert err.count("could not be tokenized") == 1, err
    assert "crapkit: 2 file(s) could not be tokenized" in err
    assert [f"crapkit:   {rel}: the Python reader reached no body" in err for rel in blobs] == [True, True]
    assert {type(rows) for rows in records.values()} == {UnanalyzableFile}
