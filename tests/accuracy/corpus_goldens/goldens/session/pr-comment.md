<!-- crapkit-action -->

## crapkit

416 functions in 65 files, 33 over their ceilings (6; scripts 8, vendor 15), CRAP load 1708.21, grade C.

**verify failed, exit 6: complexity gate.**

- gate: `src/py/fresh.py:4` `route( a , b , c , d )` ccn 9, cov 0%, crap 90.0 -> decompose
- gate: `src/py/grades.py:8` `letter( score )` ccn 7, cov 50%, crap 13.1 -> decompose
- uncovered lines in `src/py/fresh.py`: 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16
- changed functions: `src/py/fresh.py` `route( a , b , c , d )`: baseline_crap null, fresh_crap 90.0, key_name `route( a , b , c , d )`, start 4, status `new`
- changed functions: `src/py/grades.py` `letter( score )`: baseline_crap 6.0, fresh_crap 13.125, key_name `letter( score )`, start 8, status `worse`

Run 4 against baseline 3, 3 changed files (`crapkit.toml`, `src/py/fresh.py`, `src/py/grades.py`): 2 gate violations, 0 ratchet regressions, 0 new test failures, 13 uncovered changed lines.

### Worklist: 2 changed files

| File | Function | ccn | risk | remedy |
|---|---|---:|---:|---|
| `src/py/grades.py:18` | `curve( scores , mode , floor , ceiling , skip_none )` | 8 | 8.0 | decompose |
