"""criterion: coverage criterion oracle, cross-surface agreement and invariance.

Push checks exported criterion against raw artifact counts and the store,
proves every CLI/MCP/store surface agrees on the seed corpus, verifies lane-order
and analysis-version invariance, and validates seed change control.
"""
SHARD = "coverage"
_HERE = "tests/accuracy/criterion/"
CHECKS = [
    {"name": "exported criterion against artifact counts and store", "seconds": 4,
     "pytest": [_HERE + "test_export_oracle.py"]},
    {"name": "criterion agrees on every surface and matches oracle", "seconds": 8,
     "pytest": [_HERE + "test_criterion_surfaces_agree.py"]},
    {"name": "criterion lane order, no score moved and seed change control", "seconds": 8,
     "pytest": [_HERE + "test_criterion_moves_no_score.py"]},
    {"name": "criterion across lcov, cobertura, jacoco and gocover formats", "seconds": 8,
     "pytest": [_HERE + "test_formats_oracle.py"]},
]
