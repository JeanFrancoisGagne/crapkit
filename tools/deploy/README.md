# Deploy suite tools

`tests/deploy` holds the deploy cells. Each cell installs crapkit the way a
user does (pip, pipx, uv, a plugin marketplace, a hook route) and drives it
through the surface that user touches. The tools here build the images the
Linux cells run in, install the same toolchain natively on Windows, macOS and
a bare Linux runner, and run any cell, packet or cadence in either place.
`pins.toml` is the one source of every version and hash.

## Run

    python tools/deploy/run.py --packet deploy-kit             # the kit's own tests, in crapkit-deploy:core
    python tools/deploy/run.py --cell lin-pip-start-py311      # one cell (repeat --cell for more)
    python tools/deploy/run.py --packet deploy-channels -n 4   # one packet's cells, 4 xdist workers
    python tools/deploy/run.py --cadence nightly --image full  # every nightly Linux cell the full image holds
    python tools/deploy/run.py --cadence weekly --image cells-arm64 --cell lin-arm64   # linux/arm64, under QEMU on x86_64
    python tools/deploy/run.py --cadence weekly --image full-latest --online --cell latest-harnesses
    python tools/deploy/run.py --faketime +400d --packet deploy-kit   # every process 400 days ahead
    python tools/deploy/run.py --native                        # the same cells on this machine, no container
    python tools/deploy/run.py --build-only --image gui        # build one image, or skip it when unchanged
    python tools/deploy/run.py --repeat 2 ...                  # two fresh containers; exit 1 if a verdict differs
    python tools/deploy/run.py --faketime +400d ...            # every process in the container 400 days ahead
    python tools/deploy/run.py --image cells-arm64 --cadence weekly --cell lin-arm64
                                                               # arm64: native on an arm64 host, else under QEMU
    python tools/deploy/run.py --online --image full-latest --cadence weekly
                                                               # the weekly cells with every harness at its newest release

A Linux run builds `crapkit-deploy:<image>` (default `core`) or reuses it when
its label says it was built from the same Dockerfile, context files and pins.
It then exports the tree under test (`export.py`: a git bundle plus a tarball
of the files git shows) into `<out>/in`, and runs `tests/deploy` in a fresh
container as uid 1000 with `--network none`. Inside, `entry.sh` runs
`candidate.py` before pytest starts. Without `--prebuilt` it stamps the tree
one patch past the newest release and builds the candidate wheel and sdist
from `tree.tar`; with `--prebuilt DIR` it installs DIR's own files and builds
nothing (see Run a release candidate's files). The source tree is never in an
image, so a crapkit change rebuilds nothing.

The other flags:

| Flag | What it does |
|---|---|
| `--os linux`, `windows`, `macos` | selects the cells marked for that OS; the default is `linux` in a container and this machine's OS with `--native` |
| `--online` | runs the cells marked online, and only those, in a container with the network; without it no online cell runs |
| `--bake` | copies `<out>/in` into a `crapkit-deploy:<image>-baked` image, so the cells run from the copy inside the image and not from the mounted `<out>/in` |
| `--no-cache` | builds cold |
| `--cache local` or `gha` | where BuildKit keeps its layer cache; `gha` reads and writes the GitHub Actions cache on a docker-container builder |
| `--builder NAME` | the buildx builder; the default is the daemon's own when it runs the pinned BuildKit, else `crapkit-deploy` running the pinned BuildKit image |
| `--shard PART/PARTS` | runs one part of the selection, kit tests included, so PARTS machines split it: in test-id order, every PARTS-th test from the PART-th. ci.yml's `deploy-linux` runs `--shard 1/2` and `--shard 2/2` on two runners at once, because one runner took 6 to 9 minutes for the push set's tests and the push budget is 10 minutes a job |
| `--prebuilt DIR` | installs DIR's wheel and sdist, each checked against DIR's `SHA256SUMS`, instead of building the tree (Run a release candidate's files) |
| `--out DIR` | where the output below lands |

`--harness core` (the default) or `--harness full` adds the harnesses that
image holds. On Windows the toolchain also holds act and a checkout of each
action act runs offline, for the gha-action-windows cell. The kit finds every
tool through the `toolchain.json` that `toolchain.py` writes beside them, so
rerun `toolchain.py` after a pin changes; a warm rerun takes seconds.

Output lands in `.crapkit/deploy-out/` (`--out` moves it):

| File | Holds |
|---|---|
| `junit-<n>.xml` | one per run; each cell's properties name its id, channel, image digest and toolchain hash |
| `transcripts/<test>.txt` and `.json` | every command a test ran, with cwd, exit code, output and duration |
| `build.json` | build seconds, image size, builder, `docker system df` before and after |
| `versions-<image>.txt` | what each tool in a new image prints, held to `pins.toml` |
| `build-<image>.log` | the whole build log; a failed build prints its path and last 30 lines |
| `latest-drift.txt` | `full-latest` only: each harness whose newest release prints other than its pin |

## Run a release candidate's files

The kit's own build is not the release's: `candidate.py` builds with
`--no-isolation` against pinned setuptools, and `release.py` builds isolated.
To run the cells on the exact bytes a release ships, put its wheel, its sdist
and a `SHA256SUMS` file in one directory and pass it:

    python -m build --outdir release-files                     # or the draft release's files
    (cd release-files && sha256sum -- * > SHA256SUMS)
    python tools/deploy/run.py --prebuilt release-files --packet deploy-kit

On Windows and macOS add `--native`. `run.py` copies the directory to
`<out>/in/prebuilt`, and `entry.sh` (or the native run) passes it to
`candidate.py --prebuilt`, which builds nothing and stamps nothing. Before
any cell starts it reads `SHA256SUMS`, one `<64 hex digits>  <file name>`
line per file (a `*` before the name, a UTF-8 BOM and CRLF line ends read the
same), copies each file into the candidate's `dist/`, and checks each copy's
sha256. The tree under test must already carry the release's version, as
`release.py bump` leaves it. `candidate.json` records `source` (`built` or
`prebuilt`) and `artifacts` (each file name with its sha256) on both paths.

Each refusal exits 1 before any cell runs, with one of these lines:

| Refusal | Means |
|---|---|
| `candidate: refused: DIR holds no SHA256SUMS` | the directory has no `SHA256SUMS` file |
| `candidate: refused: SHA256SUMS line N is not a 64-hex sha256 and a file name: 'LINE'` | a line is not in sha256sum's form |
| `candidate: refused: SHA256SUMS names FILE, which DIR lacks` | a listed file is missing |
| `candidate: refused: DIR holds FILE, which SHA256SUMS does not name` | an extra file sits in the directory |
| `candidate: refused: DIR must hold one wheel and one sdist; SHA256SUMS names FILES` | two wheels, no sdist, or another kind of file |
| `candidate: refused: FILE: SHA256SUMS says EXPECTED, the file hashes to OBSERVED` | a byte changed |
| `candidate: refused: WHEEL holds no readable METADATA Version` | the wheel is not a zip or has no `*.dist-info/METADATA` |
| `candidate: refused: WHEEL: its file name says A, its METADATA says Version B` | the wheel's name and its metadata disagree |
| `candidate: refused: WHEEL is crapkit A, but the staged tree's pyproject.toml says B` | the files are not the tree under test's version |
| `candidate: refused: the staged tree is crapkit A, not above wheelhouse.lock's newest release B: ...` | the tree is at or below the newest release; pre-built files are never stamped, so pip would not see them as an upgrade |

`run.py` itself stops before any build when `--prebuilt` names no directory,
and refuses a directory inside `--out`, which a run empties first.

## Release runs

`release.py run deploy VERSION` dispatches deploy.yml's release cadence with
four inputs: `cadence=release`, `tree` (the tag commit's git tree id),
`release_id` (the GitHub release id of the candidate's draft) and `files`
(sha256 over the sorted `<file name> <sha256>` lines of the draft's wheel and
sdist, the rule release.py's `files_digest` and `pypi_digest` share). The run
is named `deploy release TREE FILES`.

On such a dispatch the scope job sets its `prebuilt` output to
`.crapkit/release-files` and fills the `{prebuilt}` placeholder in
`tests/deploy/MAP.toml` `[jobs]` with `--prebuilt .crapkit/release-files`: it
ends every release entry's `runs` line, and the `calibrate-all` entry's
`command`, since `calibrate.py` takes the same flag. On a push, nightly,
weekly or pull-request run, and on a release dispatch with neither
`release_id` nor `files`, it fills `{prebuilt}` with nothing, and the cells
build the candidate from the tree as before. A release dispatch that sends
only one of the two fails the scope job, so no run is named for files it did
not install:

```
deploy scope: a release dispatch sends files and release_id together; this one sent files='...' and release_id=''
```

The `fetch` job runs only when `prebuilt` is set. It is the one job whose token
has `contents: write`, the permission GitHub asks before it lists a draft, and
it checks out nothing. It downloads the draft's assets by the release id,
computes the digest over them, fails unless it equals `files`, and uploads the
two files as the workflow artifact `release-files` (kept 7 days). Every job
after it needs `fetch`: the jobs that run `run.py` (linux, arm, windows, macos
and host), the tool job and the action cell jobs. Each job that runs a cell
script, `run.py` or the tool job's `calibrate.py`, downloads `release-files`,
computes the digest again in its "check the release files" step, writes the
`SHA256SUMS` that `candidate.py --prebuilt` reads, and only then runs the
cells. A red `fetch` therefore starts no job after it.

So no job builds a wheel on a draft's run, with one exception: the action
cells `gha-action-container-job`, `gha-action-tag-upgrade` and
`gha-action-windows`. `action.yml` installs the action's own checkout with
`pip install -e "$GITHUB_ACTION_PATH"`, the code a user's `uses:` line pins,
and `published-action-tag` covers the tag once it is pushed. The tool job's
`lock-drift` entry installs no crapkit.

`fetch`'s log ends with the line that names both digests:

```
deploy files: crapkit-0.9.0-py3-none-any.whl, crapkit-0.9.0.tar.gz in .crapkit/release-files hash to FOUND, and the release dispatched this run for WANTED
```

To rerun one red job of a release run, rerun only that job; a rerun downloads
`release-files` from the same run while the artifact lasts:

    gh run view RUN_ID --repo github.com/JeanFrancoisGagne/crapkit       # each job with its id
    gh run rerun RUN_ID --job JOB_ID --repo github.com/JeanFrancoisGagne/crapkit

`release.py run deploy VERSION` reruns every failed job of a red run that began
within 3 days. To run one entry by hand on a draft's files, download them the
way `fetch` does, write `SHA256SUMS` and pass `--prebuilt` (Run a release
candidate's files).

## Native runs

`--native` runs the cells on this machine instead of in a container. Windows
and macOS cells always run this way, and so does lin-native-start on a bare
ubuntu runner. It needs the toolchain first: `python tools/deploy/toolchain.py
[--harness core|full|none]`, with any Python 3.11 or newer except the
toolchain's own runner venv, which a pin change makes again (toolchain.py
refuses to start the rebuild under it). It installs the pinned uv, CPythons, Node, pipx,
prek (Windows and Linux), pwsh (Windows and macOS), PortableGit (Windows), the
harness binaries for this OS, the wheelhouse rows and the npm caches. On Linux
it keeps the machine's own git and `/usr/bin/python3`, as a user's machine
does. A rerun makes a step again only when its pin moved or the step stopped
halfway: each step writes the pin it was made from (a sha256 or a lock's
digest) to `<output>.pin` beside its output, and a download is kept when its
bytes already hash to its pinned sha256. The toolchain root:

| OS | Toolchain root |
|---|---|
| Windows | `%LOCALAPPDATA%\crapkit-deploy` |
| macOS | `~/Library/Caches/crapkit-deploy` |
| Linux | `~/.cache/crapkit-deploy` |

`CRAPKIT_DEPLOY_TOOLCHAIN_ROOT` moves it (see Environment). A native run
passes pytest `--basetemp C:\dt` on Windows, a path with no 8.3 short name a
tool could print back in another spelling, and `$TMPDIR/crapkit-deploy-tmp`
elsewhere. pytest empties its basetemp when it starts, so a second native run
on the same machine deletes the first one's sandboxes mid-run. Give each run
its own `CRAPKIT_DEPLOY_BASETEMP`.

## A fake clock

`--faketime SPEC` runs every process in the container under libfaketime, which
every image holds (the lin-clock cell). `HH:MM:SS` starts the run's clock at
that UTC time today; any other value is libfaketime's own spec, so `+400d`
runs 400 days ahead. run.py writes the library's path to `/etc/ld.so.preload`
and the offset to `/etc/faketimerc` and mounts both read-only, so a crapkit
that a cell starts from the sandbox's allowlisted environment still sees the
fake clock. Every process gets the same offset, and the clock keeps moving.
A native run has no libfaketime, so `--native --faketime` is refused. Two
limits:

- uv and other statically linked binaries never load the preload and keep the
  real clock. The images' uv is `x86_64-unknown-linux-musl`.
- Claude Code hangs under the preload, whatever the offset. In
  `crapkit-deploy:core`, `claude --version` returns at once on the real clock
  and was still running after 40 s under the preload at `+0` and at `+400d`,
  while `node` printed the faked date at once. A cell that starts Claude Code
  cannot run under `--faketime`.

## Environment

| Variable | Read by | Why it exists |
|---|---|---|
| `CRAPKIT_DEPLOY_REPO` | run.py | The repository every image is tagged under, `crapkit-deploy` when unset. A second checkout building other pins on the same Docker daemon sets its own, so neither replaces the other's tags. `lock.py manifest --image` then takes `<repo>:<image>`. |
| `CRAPKIT_DEPLOY_TOOLCHAIN_ROOT` | toolchain.py, `run.py --native` | The native toolchain's root, in place of the OS default above, so two checkouts on one machine each keep their own pins. |
| `CRAPKIT_DEPLOY_BASETEMP` | `run.py --native` | pytest's basetemp for native runs. pytest empties it when it starts, so two native runs at once on the default `C:\dt` wipe each other. |
| `CRAPKIT_DEPLOY_WHEEL_CACHE` | lock.py, run.py | The wheel cache `lock.py fetch` and run.py's image builds read every wheelhouse file through, in place of `crapkit-deploy-wheels` beside the toolchain root's OS default above, so a host downloads each file once per lock change. `lock.py --prune-cache` removes it once no fetch has read it for `--idle-days` (14 by default). Two runs at once can share one cache: each downloads into its own folder. Each fetch removes the cached files its lock does not name, so a second checkout at another lock on the same machine sets its own cache, or each run removes the other's wheels and both download them again. |

## Images

One Dockerfile, `tests/deploy/docker/Dockerfile`, six targets, seven images.
Every image is linux/amd64 except `cells-arm64`, the `cells` target built for
linux/arm64:

| Image | Holds |
|---|---|
| `cells` | Debian trixie (snapshot.debian.org), uv, CPython 3.10 (below the floor, for the refusal cell) to 3.14 and the 3.15.0rc2 prerelease, Node 22, git, pipx, prek, libfaketime, the npm fixture cache, the runner venv, the wheelhouse |
| `cells-arm64` | cells, built for linux/arm64 with the aarch64 binaries and wheel rows (the weekly lin-arm64 cell) |
| `core` | cells + Claude Code (and floors 2.1.139, 2.1.138), Codex (and floors 0.131.0, 0.121.0), the Cursor agent, oh-my-pi and the Bun its launcher runs |
| `full` | core + Gemini CLI, OpenCode, Copilot CLI, Cline, Continue, Crush, Amp, Junie, Goose, Aider, both Agent SDKs |
| `full-latest` | full + every harness again at its newest release, first on PATH (the weekly latest-harnesses cells, with `--online`) |
| `ci` | cells + act, actions/checkout and actions/setup-python at their pinned SHAs, a runner tool-cache Python |
| `gui` | full + xvfb, VS Code, Zed |

The wheelhouse is the last layer of every target, so a crapkit release
rebuilds one small layer. A new image must print every pinned version
(`entry.sh versions`) or `run.py` removes its tag. `full-latest` is held to
its pinned tools the same way. Its build args change once an ISO week, so it
rebuilds on the first run of each week, and every run writes
`<out>/latest-drift.txt`. Its cells run with each newest release first on
PATH, so the kit's version check holds that release to what it printed in
`<out>/versions-full-latest.txt` (run.py passes the path as
`CRAPKIT_DEPLOY_LATEST_VERSIONS`) and every other harness to its pin; a week
in which a harness moved past its pin stays green.

### cells-arm64 on an x86_64 machine

An x86_64 Docker host builds and runs `cells-arm64` under QEMU, which needs a
binfmt handler for arm64. Before it builds `cells-arm64` or runs a cell in
it, run.py starts the pinned Debian image for linux/arm64 once, which takes
about 3 s. When that fails it stops there and prints the fix:

    run: this Docker host cannot run linux/arm64 containers (<docker's last line>); register QEMU once with `docker run --privileged --rm tonistiigi/binfmt --install arm64`, or build and run cells-arm64 on an arm64 host

Run the `docker run --privileged --rm tonistiigi/binfmt --install arm64` line
and start run.py again. Docker Desktop dropped the handler twice in one day on
the machine that measured the table below, so expect to run it more than
once. A handler lost in the middle of a build ends it with
`exec format error` in the log; run.py then prints the log's path, its last
30 lines and the same QEMU line.

### Measured

Sizes on disk are `docker image ls` on 2026-09-25. The other columns were
measured on 2026-09-24 with Docker Desktop 29.8.0 and the daemon's BuildKit
0.33.0 on a 24-core Windows machine, before the 3.15 prerelease and the
aarch64 wheel rows added about 0.18 GB to each image. "Warm" changed
entry.sh, which rebuilds the last two layers; a new crapkit release also
refetches the wheelhouse stage (39 s in the prototype). "Compressed" is the
content a registry or the GitHub Actions cache would hold.

| Image | On disk | Compressed | Cold (`--no-cache`) | Warm | No change |
|---|---|---|---|---|---|
| `cells` | 2.01 GB | 494 MB | 356 s | 22.5 s | 0.9 s |
| `cells-arm64` | 1.90 GB | 508 MB | 1028 s | 27.8 s | 3.4 s |
| `core` | 5.46 GB | 1.40 GB | 455 s | 26.3 s | 1.2 s |
| `full` | 13.8 GB | 3.71 GB | 1178 s | 22.3 s | 0.8 s |
| `full-latest` | 22.1 GB | not measured | 3553 s | not measured | not measured |
| `ci` | 2.05 GB | 506 MB | 231 s | 21.2 s | 2.2 s |
| `gui` | 16.1 GB | 4.31 GB | 1402 s | 41.8 s | 1.1 s |

The `cells-arm64` and `full-latest` rows are from 2026-09-25. On 2026-09-26 the
Codex 0.131.0 floor joined `core`, which then took 5.78 GB on disk (warm rebuild
127 s); `full` and `gui` grow by the same 0.32 GB, and the other figures predate it. The
`cells-arm64` cold build is its first build under QEMU, its warm build
followed a wheel lock change, and its no-change time is the QEMU check. The `full-latest` 3553 s is a weekly rebuild:
every `@latest` layer over a cached `full`, with other builds running on the
machine.

About 6 minutes of each cold `full` and `gui` build is the export of their
layers into the daemon. `image-manifest.lock` records, for each of the five
amd64 images, every tool version, Debian package, npm package integrity,
cached npm tarball, runner package, wheel sha256 and downloaded-binary tree
hash, and two pins hold the parts a registry moves under a cold build: apt
reads snapshot.debian.org at `snapshot`, and npm resolves the README's
unversioned `npm i -D` lines as the registry stood at `npm_before`. Before
`npm_before`, a cold build cached that day's newest releases: `core` rebuilt on
2026-09-26 held `@types/node` 26.6.3 while `cells`, `ci`, `full` and `gui`
still held 26.6.2, and `lock.py manifest --check` failed for those four. The
nightly `lin-repeat` job rebuilds `core` cold and checks its block; the other
four images copy the same npm cache from the `npm-fixtures` stage.

The kit's own tests (`--packet deploy-kit -n 4`) pass in every image, twice
from fresh containers with the same verdicts: 48 pass and 1 skips (a
Windows-only path test) in 16 to 63 s per run. Natively on Windows, 49 pass
in 75 to 100 s. The offline upgrade test (crapkit 0.7.6 adopted, then pip
upgraded to the candidate under `--network none`) takes 8 to 27 s.

## Host cells

An adapter cell drives one of four hosts: Claude Code, Codex, the Cursor agent
or oh-my-pi. It gets that host ready with one call to `kit/hosts.py`, fresh or
upgraded from the last release, and all four live in the `core` image, so a
push run of an adapter cell never builds `full`:

```python
from kit import gitmirror, hosts

host = hosts.prepare(box, "codex", "upgrade", gitmirror.make(box))
box.run([host.command, "--version"], expect=0)
```

`hosts.HOSTS` holds the pins.toml keys `claude-code`, `codex`, `cursor-agent`
and `omp`, and `hosts.STATES` holds `fresh` and `upgrade`. Any other value
raises a `ValueError` that names the allowed ones. The two states are two
sandboxes inside one pinned image, not two images, so a crapkit release
rebuilds nothing.

- `fresh`: the host's pinned CLI on PATH, its config as the sandbox wrote it,
  and no crapkit on PATH or in that config.
- `upgrade`: crapkit N-1 (`wheels.n_minus_1()`, never a literal) installed
  offline into a venv from the wheelhouse and put first on PATH. The mirror
  moves to N-1's tag, and the host is wired from N-1's own README and
  `docs/harnesses.md`, read at that tag. The mirror is required here.

| Host | What `upgrade` wires | `Host.config` |
|---|---|---|
| `claude-code` | README "The Claude Code plugin": `claude plugin marketplace add` and `claude plugin install crapkit@crapkit` from the mirror, so N-1's hook wiring comes with it | `$CLAUDE_CONFIG_DIR/settings.json` |
| `codex` | README "Codex": `codex plugin marketplace add` at N-1's tag, then `codex plugin add crapkit@crapkit` | `$CODEX_HOME/config.toml` |
| `cursor-agent` | `docs/harnesses.md` "Cursor": the `mcpServers` block in `~/.cursor/mcp.json`, then `cursor-agent mcp enable crapkit` in the repo | `~/.cursor/mcp.json` |
| `omp` | crapkit on PATH, and `docs/harnesses.md` "oh-my-pi": the `mcpServers` block in `~/.omp/agent/mcp.json`, the user-level file omp reads | `$PI_CODING_AGENT_DIR/mcp.json` |

`repo=` names the repository the Cursor and oh-my-pi blocks pass to `--repo`;
the sandbox root stands in when a cell gives none. Every file `prepare` writes
is under the sandbox's HOME or root, which the kit's own test holds it to.
A host's line that N-1's pages do not carry fails the cell naming the page and
heading. That is a docs bug in N-1 to report, not a cell to patch.

`tests/deploy/test_host_images.py` holds 16 smoke cells, packet
`release-bytes-07`: `lin-host-<host>-<state>` on the push cadence in `core`,
and `win-host-<host>-<state>` natively on Windows on the nightly cadence
(`nightly-windows-a` runs the packet). Each one checks that the host prints its
pinned version offline. A fresh cell also checks that crapkit is absent. An
upgrade cell checks that `crapkit --version` names N-1 and the host's config
names crapkit, then that the candidate installs over N-1. There is no macOS
host cell. To run the Linux half twice from fresh containers:

    python tools/deploy/run.py --packet release-bytes-07 --repeat 2

Moving oh-my-pi and Bun into `core` makes it larger. Measured on
2026-10-04 on the 24-core Windows machine above, with other builds running
on it. "Warm" changed entry.sh, as in the Measured table:

| Image | On disk | Compressed | Cold (`--no-cache`) | Warm |
|---|---|---|---|---|
| `core` with oh-my-pi | 8.84 GB | 2.44 GB | 457 s | 14.1 s |

The last `core` built on that machine before the move took 5.78 GB on disk and
1.55 GB compressed (`docker image ls`). `full` stays at 14.2 GB on disk: it is
built on `core`, which now holds the oh-my-pi tree that `full`'s own stage
used to hold.

## Criterion cells

`tests/deploy/test_criterion.py` holds four push cells (`packet = "criterion-13"`)
that verify coverage criterion reporting (`branch`, `statement`, `invoked`, and
`null` before rerun) and the `crapkit.record_fields` entry-point hook on a
three-lane repository (pytest with `--cov-branch`, pytest without branch
coverage, and vitest istanbul with an empty-body function) across every MCP
harness profile and TypeScript SDK alias:

| Cell | OS / Image | Cadence | Scenario |
|---|---|---|---|
| `lin-criterion-fresh` | linux (`core`) | push | fresh: init and coverage in three-lane repo (branch, statement, invoked); brief, next-item, worklist, export, all MCP profiles + TS SDKs, and record-fields .pth hook |
| `win-criterion-fresh` | windows (native) | push | fresh: init and coverage in three-lane repo (branch, statement, invoked); brief, next-item, worklist, export, all Windows MCP profiles + TS SDKs, and record-fields .pth hook |
| `lin-criterion-upgrade` | linux (`core`) | push | upgrade from N-1: 0.8.1 run shows not-recorded note and null criterion on every surface and MCP profile until coverage reruns; downgrade to 0.8.1 reads store with exit 0 |
| `win-criterion-upgrade` | windows (native) | push | upgrade from N-1: 0.8.1 run shows not-recorded note and null criterion on every surface and MCP profile until coverage reruns; downgrade to 0.8.1 reads store with exit 0 |

## Schema 2 cells

Packet `schema-2-15` proves that every host crapkit runs from reads JSON schema 2
and its error envelopes, both on a fresh install and after upgrading from 0.8.1
(`wheels.n_minus_1()`). The cells live in `tests/deploy/test_schema2_harnesses.py`
(fresh and meaning-row cells), `tests/deploy/test_schema2_upgrade.py` (upgrade
cells) and `tests/deploy/test_schema2_every_harness.py` (the guard). Every cell
records the build's commit sha, dirty flag and candidate artifact digests on its
JUnit properties and transcript.

| Cells | Image | Cadence | What they prove |
|---|---|---|---|
| `lin-schema2-<host>`, `lin-up-schema2-<host>` (`claude-code`, `codex`, `cursor-agent`, `omp`) | `core` | `push` (and `release`) | Wired via `kit/hosts.py` fresh and upgrade; schema 2 ok (`stale: false` on unchanged upgrade tree), all-lanes-failed `status: "error"`, unscored `isError: true` + state error envelope, `check_gate` breach and `check_config` FAIL `status: "fail"` with `isError: false` |
| `lin-schema2-<harness>`, `lin-up-schema2-<harness>` (13 full-image `[harness.*]` rows in `pins.toml`) | `full` | `nightly` (and `release`) | Same fresh and upgrade schema 2 success and failure checks through each harness's kit route (stub model + MCP, SDK status, or shell for `aider`); every-harness row `schema-2-15` carries `nightly = "all"` so nightly and release both keep all 17 |
| `lin-schema2-mcp-client`, `lin-up-schema2-mcp-client` | `core` | `push` (and `release`) | MCP spec client (`kit/mcp_client.py`, protocol `2025-06-18`) fresh and upgrade |
| `gha-act-schema2-fresh`, `gha-act-schema2-upgrade` | `ci` | `nightly` (and `release`) | Action under `act` fresh and upgraded from N-1 |
| `lin-schema2-stale`, `lin-schema2-grade-null`, `lin-schema2-unmeasured-null`, `lin-schema2-mutate-no-verdict`, `lin-schema2-lane-counts-null`, `lin-schema2-doctor-analysis-version` | `core` | `push` (and `release`) | Meaning rows (`harness="none"`): content-based `stale`, `grade: null` on renamed source dir, `cov`/`est_uncovered_paths: null` on unmeasured rows, `no_verdict` outside `killed` in `mutate --json`, null lane counts without `results_artifact`, `analysis_version = {languages, readers}` in `doctor --json` |
| `gha-act-schema2-findings-comment` | `ci` | `nightly` (and `release`) | Verify's `findings` list rendered in the Action pull-request comment |

Adding a new `[harness.*]` row to `tools/deploy/pins.toml` trips
`tests/deploy/test_schema2_every_harness.py` naming the missing fresh and upgrade
cell ids. Add `lin-schema2-<key>` and `lin-up-schema2-<key>` (each with
`packet = "schema-2-15"` and `row = "schema-2-15"`, in the harness's `image`,
`push` for `core` and `nightly` for `full`) to `tests/deploy/MAP.toml` and wire
its route in `drive_harness()` in `tests/deploy/test_schema2_harnesses.py`.

## The GitHub Actions cache

`--cache gha` makes BuildKit read and write an image's layers in the GitHub
Actions cache, under `scope=crapkit-deploy-<image>` with `mode=min`, which
BuildKit documents as "only export layers for the resulting image". A scope
holds every layer of its image and no other. For `core`, 1,455 MB as measured
below, that is the Debian image and the layers of `base`, `cells-pre`,
`core-pre` and `core`. It leaves out the stages the image copies files from
with `COPY --from` (`uv`, `node`, `runner`, `npm-fixtures`, `harness-core` and
`wheelhouse`), apart from the files each copy writes into a layer of the image.

A failed write never fails the build. BuildKit 0.33 stores each layer blob
once, keyed by its digest, and uses the scope only to name the list of an
image's blobs. Two images share a stored layer only when their builds made the
same blob, so a job that builds a stage on its own runner stores it again even
when another job cached it.

GitHub gives a repository 10 GB of Actions cache. Past it, GitHub keeps the
new entry and evicts the least recently used ones; it also drops any entry
unused for 7 days. A pull request's entries count toward the 10 GB, and only
re-runs of that pull request can read them.

| Job | Image | Cache | Why |
|---|---|---|---|
| `deploy-linux` | `core` | `gha` | ci.yml, every push and pull request, in two parts that each read the scope; keeps the `core` scope warm |
| `nightly-linux-core` | `core` | `gha` | the scope `deploy-linux` keeps warm |
| `nightly-act` | `ci` | `gha` | 0.56 GB |
| `nightly-linux-full` | `full` | `local` | cold every night, see below |
| `nightly-gui` | `gui` | `local` | cold every night, see below |
| `lin-repeat` | `core` | `--no-cache` | a cold build is the point |
| `weekly-online` | `core` | `gha` | the scope `deploy-linux` keeps warm; 30-minute timeout |
| `published-online` | `core` | `gha` | the scope `deploy-linux` keeps warm; 30-minute timeout |
| `lin-clock` | `core` | `gha` | the scope `deploy-linux` keeps warm |
| `weekly-py315` | `core` | `gha` | the scope `deploy-linux` keeps warm |
| `latest-harnesses` | `full-latest` | `local` | rebuilt every ISO week with each harness at its newest release |
| `weekly-arm64` | `cells-arm64` | `local` | the arm64 runner; no other job builds `cells-arm64` |

Every job that builds `core` or `ci` reads the cache, except `lin-repeat`,
which builds cold with `--no-cache` on purpose. A fresh runner holds no
layers, so with `--cache local` the job builds the image cold, and a cold `core`
build takes up to 40 minutes on a 4-core runner (`[budget.deploy-linux]` in
`tests/deploy/MAP.toml`), past the 30-minute timeouts of `weekly-online` and
`published-online`. `tests/unit/test_deploy_workflows.py` fails on a job that
builds a cached image with `--cache local`, and on a row here that no longer
says what the workflows run.

A job that builds `full`, `gui` or `full-latest` also frees the runner's disk
before it builds (`free_disk = true` in its `tests/deploy/MAP.toml` entry):
`full` takes 13.62 GB in the daemon, and the builder keeps its layers as well.
The same test file fails on such a job that does not.

Compressed sizes of the images built at 9707cc6d, read layer by layer from
`docker save` on 2026-09-25. Each is about 50 MB larger than in the 2026-09-24
table above: between the two measurements every image gained the 3.15.0rc2
prerelease and the wheelhouse gained rows (c3a85e1b, 1e557df6). Each image is a
stage of the Dockerfile that another image also holds, plus its own layers,
the ones it adds to that stage:

| Image | Compressed | Starts with | Its own layers |
|---|---|---|---|
| `core` | 1,455 MB | `cells-pre` (443 MB) | 1,012 MB |
| `ci` | 556 MB | `cells-pre` (443 MB) | 113 MB |
| `full` | 3,762 MB | `core-pre` (1,354 MB) | 2,408 MB |
| `gui` | 4,359 MB | `full-pre` (3,661 MB) | 698 MB |

What the cache would hold. The first column is measured: the distinct blobs of
the images each built with `--no-cache`, the way separate jobs build them. The
second is computed from the table above for images that build on each other's
cached layers, with `ci` and `full` reading `core`'s scope and `gui` reading
`full`'s: `core`, plus the own layers of each other image. A scope holds every
layer of its image, so `core`'s holds `cells-pre` and `core-pre`, and `full`'s
holds `full-pre`.

| Cached | Each job builds every stage itself | Each image builds on the cached layers below it |
|---|---|---|
| `core` and `ci`, as today | 1.98 GB | 1.57 GB |
| `core`, `ci`, `full` and `gui` | 10.04 GB | 4.67 GB |

`tests/unit/test_deploy_workflows.py` holds the measured bytes and fails when
the stage table, the second column or the options row below gives a figure
they do not.

### Why `full` and `gui` build cold

Cached the way `core` and `ci` are, with each job building every stage itself,
the four images come to 10.04 GB, and an evicted `core` makes the next push
build cold. So `nightly-linux-full` and `nightly-gui` build with
`--cache local` on a runner whose disk they free first: 1178 s and 1402 s on
the 24-core machine above, not yet measured on the 4-vCPU `ubuntu-24.04`
runner, under timeouts of 90 and 100 minutes. The first nightly run's minutes
go in each job's `measured` key in `tests/deploy/MAP.toml`, and they decide
whether the cold builds stay. The other ways to cache the two images:

| Way | What it costs |
|---|---|
| Push `full` and `gui` to a private GHCR package | GitHub's Packages billing page lists Container registry storage and transfer as free for now. A login and push step on main, `packages: read` on pull request jobs, and a pull request from a fork cannot pull a private package |
| Raise the repository's Actions cache limit past 10 GB | Pay-as-you-go storage since 2025-11-20, on a Pro, Team or Enterprise account |
| Build each image on the cached layers below it: `ci` and `full` read `core`'s scope, `gui` reads `full`'s | 4.67 GB for all four, computed in the second column above, not measured. `run.py` passes one scope per image today. `nightly-linux-full` and `nightly-gui` start together, so a first `gui` run finds no `full` scope and stores its own copy of `full`'s layers |

## Changing a pin

1. Edit `pins.toml` (and `tests/deploy/docker/harness-*/package.json` for an npm harness).
   A vitest or jest pin in `tests/deploy/docker/npm-fixtures` published after
   `npm_before` fails the `npm-fixtures` stage with npm's "No matching version
   found ... with a date before" error; move `npm_before` past its release.
2. `python tools/deploy/lock.py` refreshes `wheelhouse.lock` when a wheel set changed.
3. `python tools/deploy/run.py --build-only --image <image>` for each image that holds it.
4. `python tools/deploy/lock.py manifest --image crapkit-deploy:<image>` refreshes that image's block of `image-manifest.lock`.
5. Commit all of it. `lock.py --check` and `lock.py manifest --check --image ...` exit 1 on drift.

## Writing a cell

```python
from kit import docsnip
from kit.cells import cell

PACKET = "deploy-channels"


@cell("lin-pip-start-py311", channel="pip venv", harness="none",
      scenario="fresh: README 60-second start", use_cases="install",
      os="linux", image="core", cadence="push")
def test_readme_install_line(box, candidate):
    venv = box.root / "venv"
    box.run([box.toolchain.python("3.11"), "-m", "venv", str(venv)], expect=0)
    box.prepend_path(venv / "bin")
    install = docsnip.commands(docsnip.fence("README.md", "The 60-second start"))[0]
    box.script(install, expect=0)

    assert candidate.version in box.run(["crapkit", "--version"], expect=0).stdout
```

The fixtures (`tests/deploy/conftest.py`): `box` is a fresh sandbox, `candidate`
the build under test, `templates` the session's fixture-repo cache,
`toolchain` the pinned tools, `transcript` this test's record.
`tests/deploy/kit/__init__.py` lists every kit module and resource folder with
what it is for, and `test_kit_pieces` fails on one the list does not name, so
a packet that adds a piece adds its line there.

Rules the kit holds a cell to:

- Run every command through `box.run` or `box.script`. They use the sandbox
  environment (an allowlist, a fresh HOME, offline pip and uv) and write the
  transcript. A process started any other way sees this machine instead, so
  `test_kit_isolation` fails any module at the top of `tests/deploy` (the
  cells, their helpers and `conftest.py`; the `kit` package is exempt) that
  imports `subprocess`, `pty`, `multiprocessing` or `asyncio.subprocess` (or
  a submodule of one) or `ProcessPoolExecutor`, or calls `os.system`,
  `os.popen`, `os.startfile`, `os.exec*`, `os.spawn*`, `os.posix_spawn*`,
  `os.fork*`, `asyncio.create_subprocess_*`, an event loop's
  `subprocess_exec` or `subprocess_shell`, or `hang_guard.run`. It follows
  import aliases (`import os as o` then `o.system`), but not a module bound
  by assignment or loaded by `importlib`. The failure names each module and
  what it starts, and a call through a module counts as that module:
  `subprocess.Popen` prints as `subprocess`. A module that has to start a
  process itself, such as Zed, which runs until its window closes while
  `box.run` waits for the child to exit, needs an entry in
  `REACHES_THE_MACHINE` there: the names the failure printed and why. The
  rule also fails on any collected test that is neither a `@cell` nor marked
  `kit`: no job selects it. Several tests may share a cell id. A helper test
  marked `@pytest.mark.kit` runs in every job and under `--packet` for the
  packet its module's `PACKET` names.
- Each command gets the 120 s hang bound. A whole package install (`npm ci`,
  a large `pip install`) passes `bound=sandbox.SLOW`: `npm ci` of the 420
  fixture packages took 2 to 3 minutes on a loaded Windows machine.
- Every harness's update switch is set in the sandbox (environment and home
  files, `sandbox.QUIET` and `QUIET_FILES`), and a run fails when a harness
  binary changes between session start and end. Call
  `box.put_harnesses_on_path()` before running a harness by name, as a user
  who installed it has it: omp's `#!/usr/bin/env bun` exits 127 without it.
- Take install lines from `docsnip`, never retyped. A moved fence fails
  naming the page and heading.
- Take versions from `kit.wheels` (`n_minus_1()`, `releases()`), never literals.
- Take repos from `repos.checkout` and the npm SDK install from
  `repos.npm_fixtures`; both build once per session.
- Point GitHub URLs at `gitmirror.make(box)`; `publish` and `release_to` move
  main and the tags the way a release does.
- Linux cells run in a container, where crapkit's container guard refuses a
  coverage.py lane. Assert that refusal, or apply the `container_ok` key from
  docs/lanes.md#containers, as the cell's scenario says.

Then map the cell. `tests/deploy/MAP.toml` lists every cell under `[cell]`
with the packet, cadence, os and image its `@cell` gives (`os` as a list when
the tests run on Linux and Windows), and names it wherever a doc fence, a
channel or a use case it proves is listed. Each cell needs a run that selects
it on every cadence and OS it names: ci.yml's push jobs take any push cell,
and the map's `[jobs]` entries run the rest. The nightly Windows entries run
one packet per call, so a packet with a nightly Windows cell needs its own
`--packet` call there. `tests/unit/test_deploy_map.py` names each cell the map
lacks or gives other fields, and `tests/unit/test_deploy_workflows.py` names
each cell, cadence and OS no run selects.
