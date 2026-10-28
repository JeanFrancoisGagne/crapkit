# First run

Read this page first. It sets crapkit up one of three ways, each a complete
`crapkit.toml` and the commands that run it. [crapkit.toml](configuration.md) is the full
reference for every key.

All three score each function with the same number, `CRAP = ccn^2 * (1 - cov)^3 + ccn`,
and judge it against one ceiling, `target`. They differ in what fails. The examples take a
Python repo with its code in `app/` and its tests in `tests/`; `crapkit init` writes the same
shape for yours, with your own scopes and test command. Install crapkit into the
environment your tests run in with `pip install "crapkit[py]"`, which brings pytest-cov and
a coverage.py new enough for the lane, and commit once before the first `coverage`:
crapkit scores git-tracked files only.

## Report only

Findings, and nothing fails. The default ceiling of 6 decides what counts as a finding.

```toml
[[scope]]
name = "app"
paths = ["app"]
languages = ["python"]

[[lane]]
name = "py"
command = "{python} -m pytest --cov --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/junit-py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/junit-py.xml"
parser = "coveragepy"
scopes = ["app"]
```

```
crapkit coverage
crapkit worklist
```

`coverage` runs the lane and scores every function. `worklist` ranks them, worst first.
In CI, [the GitHub Action](../README.md#the-github-action) posts the same findings in the
pull request comment; leave its `gate` input at the default, `"false"`, and CI stays green.

## A fixed limit: `target = 30`

Any function a change touches fails above CRAP 30, the crap4j number. An untested ccn 5
passes (25 + 5 = 30), and so does a fully covered ccn 30.

```toml
[crapkit]
target = 30

[[scope]]
name = "app"
paths = ["app"]
languages = ["python"]

[[lane]]
name = "py"
command = "{python} -m pytest --cov --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/junit-py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/junit-py.xml"
parser = "coveragepy"
scopes = ["app"]
```

```
crapkit coverage
crapkit verify
```

The first `coverage` is the baseline. After you change code, `verify` reruns the lane and
fails each function the change touched whose CRAP passes 30. In CI, set the Action's `gate`
input to `"true"`. [The commit gate](../README.md#the-gate) adds a check at `git commit`
that refuses a staged function over ccn 30.

## The ratchet

The default ceiling of 6, with today's debt signed off. `ratchet seed` marks every function
over 6 at today's score; a change then fails only on a function it touches that is over 6
and has no mark, or on a marked function that got worse. Marks only fall: a passing `verify`
lowers a mark to the function's new score when that is lower, and drops it when the
function is back at or under 6.

```toml
[crapkit]
target = 6
ratchet_file = "crapkit-ratchet.tsv"

[[scope]]
name = "app"
paths = ["app"]
languages = ["python"]

[[lane]]
name = "py"
command = "{python} -m pytest --cov --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/junit-py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/junit-py.xml"
parser = "coveragepy"
scopes = ["app"]
```

```
crapkit coverage
crapkit ratchet seed
git add crapkit.toml crapkit-ratchet.tsv
git commit -m "adopt crapkit"
crapkit verify
```

Commit the marks file with the config. In CI, set the Action's `gate` input to `"true"`.
[docs/ratchet.md](ratchet.md) covers seeding, pruning and the merge driver.
