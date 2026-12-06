# crapkit on npm

This package runs [crapkit](https://github.com/JeanFrancoisGagne/crapkit#readme),
the Python tool that scores every function on complexity times uncovered risk,
ranks the worst and blocks commits that add more. It holds no Python and no copy
of crapkit. Its one bin, `crapkit`, runs the crapkit release on PyPI whose version
is this package's own, through [uv](https://docs.astral.sh/uv/)'s `uvx`:

```
npm i -D crapkit
npx crapkit init
npx crapkit coverage
npx crapkit worklist --top 5
```

so the version in `package.json` and the lockfile is the crapkit that runs. The
exit code, stdout, stderr and stdin are crapkit's own.

It needs `uv` on PATH. The bin takes the first `uvx` (`uvx.exe` on Windows) in an
absolute PATH entry and skips empty and relative entries, so a `uvx` inside the
repo you run it in never runs. Without one the bin exits 127 and names uv's
install page and the `pip install` line for the same version. Each call starts node, then
uvx, then crapkit, so a commit hook or an agent plugin that runs crapkit on
every edit is faster with a `uv tool install crapkit` or `pip install crapkit`
of the same version.

Everything else (the config, the lanes, the gate, the plugins) is in the
[main README](https://github.com/JeanFrancoisGagne/crapkit#readme).
