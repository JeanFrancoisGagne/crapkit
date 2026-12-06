"""step-coverage: what `crapkit step-coverage` prints for the functions a step
changed (tests/accuracy/step_coverage).

Each check builds a small repo whose lane and step template run coverage.py on a
driver script, so no test runner starts. Seconds are the serial Linux 3.12 time
of the module on a quiet host, 3.1 s, rounded up: one build and one coverage
run per repo, and one step-coverage run per answer.
"""
SHARD = "coverage"
_SC = "tests/accuracy/step_coverage/"
CHECKS = [
    {"name": "step rows against coverage.py, lizard, the formula and the diff", "seconds": 4,
     "pytest": [_SC + "test_step_coverage_oracles.py"]},
]
