<!-- crapkit-action -->

## crapkit

450 functions in 77 files, 31 over their ceilings (6; scripts 8, vendor 15), CRAP load 1790.46, grade C.

**verify failed, exit 6: complexity gate.**

- gate: `src/py/fresh.py:4` `route( a , b , c , d )` ccn 9, cov 0%, crap 90.0 -> decompose
- gate: `src/py/grades.py:8` `letter( score )` ccn 7, cov 50%, crap 13.1 -> decompose
- uncovered lines in `src/py/fresh.py`: 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16
- marks added on this branch: `src/native/matcher.rs` `weight kind : & str`: held_at_baseline true, key_name `weight kind : & str`, mark 7.0, reason null
- marks added on this branch: `src/py/bom.py` `count_words( text )`: held_at_baseline true, key_name `count_words( text )`, mark 12.0, reason null
- marks added on this branch: `src/py/cr_only.py` `normalize( text , strip )`: held_at_baseline true, key_name `normalize( text , strip )`, mark 12.0, reason null
- marks added on this branch: `src/py/crlf.py` `count_words( text )`: held_at_baseline true, key_name `count_words( text )`, mark 12.0, reason null
- marks added on this branch: `src/py/grades.py` `curve( scores , mode , floor , ceiling , skip_none )`: held_at_baseline true, key_name `curve( scores , mode , floor , ceiling , skip_none )`, mark 10.3704, reason null
- marks added on this branch: `src/py/grades.py` `pick( a , b )`: held_at_baseline true, key_name `pick( a , b )`, mark 12.0, reason null
- marks added on this branch: `src/py/nested.py` `unused_branchy( flag , other )`: held_at_baseline true, key_name `unused_branchy( flag , other )`, mark 30.0, reason null
- marks added on this branch: `src/py/oneline.py` `clamp( value , low , high )`: held_at_baseline true, key_name `clamp( value , low , high )`, mark 12.0, reason null
- marks added on this branch: `src/py/signatures.py` `__init__( self , args , bufsize = - 1 , executable = None , stdin = None , stdout = None , stderr = None , preexec_fn = None , close_fds = True , shell = False , cwd = None , env = None , universal_newlines = None , startupinfo = None , creationflags = 0 , restore_signals = True , start_new_session = False , pass_fds = ( )`: held_at_baseline true, key_name `__init__( self , args , bufsize = - 1 , executable = None , stdin = None , stdout = None , stderr = None , preexec_fn = None , close_fds = True , shell = False , cwd = None , env = None , universal_newlines = None , startupinfo = None , creationflags = 0 , restore_signals = True , start_new_session = False , pass_fds = ( )`, mark 19.125, reason null
- marks added on this branch: `src/py/signatures.py` `make( name , * , bases = ( )`: held_at_baseline true, key_name `make( name , * , bases = ( )`, mark 8.125, reason null
- marks added on this branch: `src/py/twins.py` `helper( values )`: held_at_baseline true, key_name `helper( values )`, mark 12.0, reason null
- marks added on this branch: `src/py/twins.py` `run( self , mode = "fast" )`: held_at_baseline true, key_name `run( self , mode = "fast" )`, mark 6.7969, reason null
- marks added on this branch: `src/py/untested.py` `orphan( a , b , c )`: held_at_baseline true, key_name `orphan( a , b , c )`, mark 20.0, reason null
- marks added on this branch: `src/web/Counter.vue` `tone ( count )`: held_at_baseline true, key_name `tone ( count )`, mark 6.7969, reason null
- marks added on this branch: `src/web/arrows.js` `dispatch ( event )`: held_at_baseline true, key_name `dispatch ( event )`, mark 8.125, reason null
- marks added on this branch: `src/web/arrows.js` `down ( x )`: held_at_baseline true, key_name `down ( x )`, mark 12.0, reason null
- marks added on this branch: `src/web/arrows.js` `up ( x )`: held_at_baseline true, key_name `up ( x )`, mark 12.0, reason null
- marks added on this branch: `src/web/esm.mjs` `retry ( fn , times )`: held_at_baseline true, key_name `retry ( fn , times )`, mark 12.0, reason null
- marks added on this branch: `vendor/cjson/cJSON_Utils.c` `apply_patch( cJSON * object , const cJSON * patch , const cJSON_bool case_sensitive)`: held_at_baseline true, key_name `apply_patch( cJSON * object , const cJSON * patch , const cJSON_bool case_sensitive)`, mark 37.0, reason null
- marks added on this branch: `vendor/cjson/cJSON_Utils.c` `compare_json( cJSON * a , cJSON * b , const cJSON_bool case_sensitive)`: held_at_baseline true, key_name `compare_json( cJSON * a , cJSON * b , const cJSON_bool case_sensitive)`, mark 19.0, reason null
- and 10 more marks added on this branch
- changed functions: `src/py/fresh.py` `route( a , b , c , d )`: baseline_crap null, fresh_crap 90.0, key_name `route( a , b , c , d )`, start 4, status `new`
- changed functions: `src/py/grades.py` `letter( score )`: baseline_crap 6.0, fresh_crap 13.125, key_name `letter( score )`, start 8, status `worse`

Run 4 against baseline 3, 3 changed files (`crapkit.toml`, `src/py/fresh.py`, `src/py/grades.py`): 2 gate violations, 0 ratchet regressions, 0 new test failures, 13 uncovered changed lines.

### Worklist: 2 changed files

| File | Function | ccn | cov | crap | risk | remedy |
|---|---|---:|---:|---:|---:|---|
| `src/py/grades.py:18` | `curve( scores , mode , floor , ceiling , skip_none )` | 8 | 67% | 10.4 | 8.0 | decompose (marked on this branch) |
