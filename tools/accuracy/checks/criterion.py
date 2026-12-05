"""criterion: the coverage criterion column in scored exports and portable baselines.

Push runs `crapkit coverage --export` over tests/fixtures/criterion and the seed
corpus and checks each row's criterion against raw artifact counts from
coverage_oracles.counts_table and against the snapshot store.
"""
SHARD = "coverage"
_HERE = "tests/accuracy/criterion/"
CHECKS = [
    {"name": "exported criterion against artifact counts and store", "seconds": 4,
     "pytest": [_HERE + "test_export_oracle.py"]},
]
