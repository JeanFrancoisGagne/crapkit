"""Measure `crapkit step-coverage` (first lend and warm lend) next to `crapkit verify`.

Times both commands on the demo fixture and on a scratch clone of crapkit at a
named commit, five runs each by default, and writes one row per run to
`docs/notes/step-coverage-cost.tsv`. The committed crapkit.toml stays untouched:
the `[crapkit.step_coverage]` table is added only inside the scratch clone.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

COLUMNS = ("repo", "commit", "crapkit_version", "machine", "date", "command", "seconds")
DEMO_ARTIFACT = ".crapkit/cov/py.json"
DEMO_TEMPLATE = (
    "{python} -m pytest tests -q -p no:cacheprovider --cov --cov-branch "
    f"--cov-report=json:{DEMO_ARTIFACT}"
)
CRAPKIT_TEMPLATE = (
    "{python} -m pytest tests/unit -q -p no:randomly -p no:cacheprovider -n 4 --dist worksteal "
    "--cov=crapkit --cov-branch --cov-report=json:.crapkit/cov/py.json"
)
QUIET_ENV = (
    'env = { PYTHONPATH = "src", COVERAGE_PROCESS_CONFIG = "", '
    'COV_CORE_DATAFILE = "", COVERAGE_RCFILE = "" }\n'
)
DEMO_QUIET_ENV = (
    'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "", COVERAGE_RCFILE = "" }\n'
)
COMMANDS = ("step-coverage-first", "step-coverage-warm", "verify")


def _cpu_name() -> str:
    """Generic CPU name with core count, never a host name or user path."""
    cores = os.cpu_count() or 1
    model = _linux_cpu_model() or platform.processor() or platform.machine()
    clean = " ".join(model.split())
    return f"{clean} ({cores} cores)" if clean else f"{cores}-core {platform.machine()}"


def _linux_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if not cpuinfo.is_file():
        return ""
    for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lower().startswith("model name"):
            return line.partition(":")[2].strip()
    return ""


def machine_label() -> str:
    """CPU, OS and Python version formatted for the TSV and docs."""
    py = platform.python_version()
    os_name = f"{platform.system()} {platform.machine()}"
    return f"{_cpu_name()}, {os_name}, Python {py}"


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "COVERAGE_PROCESS_START",
                "COVERAGE_PROCESS_CONFIG", "COV_CORE_DATAFILE", "COVERAGE_RCFILE"):
        env.pop(key, None)
    env["PATH"] = os.pathsep.join(filter(None, (str(Path(sys.executable).parent), env.get("PATH"))))
    return env


def _run(cmd: list[str], cwd: Path, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, cwd=cwd, env=env or _clean_env(), text=True, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
                           f"{proc.stdout}\n{proc.stderr}")
    return proc


def _git(repo: Path, *args: str) -> str:
    return _run(["git", "-c", "user.name=crapkit-bench", "-c", "user.email=bench@example.invalid",
                 "-c", "commit.gpgsign=false", *args], repo).stdout.strip()


def _crapkit(repo: Path, *args: str) -> tuple[float, str]:
    # Isolate and purge pytest temp trees per command so repeated runs do not fill tmpfs.
    with tempfile.TemporaryDirectory(prefix="ck-", ignore_cleanup_errors=True) as tmp:
        env = _clean_env()
        env["TMPDIR"] = env["TEMP"] = env["TMP"] = tmp
        start = time.monotonic()
        proc = _run([sys.executable, "-m", "crapkit", *args], repo, env=env)
        elapsed = time.monotonic() - start
    return elapsed, proc.stdout


def _resolve_commit(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", "--short=12", ref)


def _crapkit_version() -> str:
    import crapkit
    return crapkit.__version__


def _prepare_demo(source_repo: Path, dest: Path) -> Path:
    fixture = source_repo / "tools" / "demo" / "fixture"
    shutil.copytree(fixture, dest, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".crapkit", ".coverage", "crapkit.toml"))
    _git(dest, "init", "-q", "-b", "main")
    _git(dest, "config", "core.autocrlf", "false")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-qm", "demo")
    _crapkit(dest, "init")
    cfg = (dest / "crapkit.toml").read_text(encoding="utf-8")
    lane = cfg.replace('scopes = ["calc"]\n',
                       'scopes = ["calc"]\ncontainer_ok = true\n' + DEMO_QUIET_ENV, 1)
    (dest / "crapkit.toml").write_text(
        f'{lane}\n[crapkit.step_coverage]\ncalc = "{DEMO_TEMPLATE}"\n',
        encoding="utf-8", newline="\n")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-qm", "crapkit config")
    _crapkit(dest, "coverage")
    return dest


def _prepare_crapkit_clone(source_repo: Path, commit: str, dest: Path) -> Path:
    _run(["git", "clone", "-c", "core.autocrlf=false", "--no-hardlinks", "-q",
          str(source_repo), str(dest)], source_repo)
    _git(dest, "config", "core.autocrlf", "false")
    _git(dest, "checkout", "-q", "--detach", commit)
    cfg = (dest / "crapkit.toml").read_text(encoding="utf-8")
    lane = cfg.replace('scopes = ["src"]\n',
                       'scopes = ["src"]\ncontainer_ok = true\n' + QUIET_ENV, 1)
    (dest / "crapkit.toml").write_text(
        f'{lane}\n[crapkit.step_coverage]\nsrc = "{CRAPKIT_TEMPLATE}"\n',
        encoding="utf-8", newline="\n")
    _git(dest, "add", "crapkit.toml")
    _git(dest, "commit", "-qm", "scratch step_coverage config")
    _crapkit(dest, "coverage")
    return dest


def _apply_step_edit(repo: Path, rel: str, marker: str) -> None:
    """Restore `rel` from HEAD and add a one-line comment inside its first
    covered function so every timed run hashes to a fresh tree and passes verify."""
    _git(repo, "checkout", "--", rel)
    target = repo / rel
    lines = target.read_text(encoding="utf-8").splitlines()
    idx = next(i for i, line in enumerate(lines) if line.startswith("    return "))
    lines.insert(idx, f"    # bench: {marker}")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _drop_step_state(repo: Path, *, drop_pool: bool) -> None:
    answer = repo / ".crapkit" / "step-coverage" / "answer.json"
    if answer.exists():
        answer.unlink()
    if drop_pool:
        _crapkit(repo, "mutate", "--drop-pool")


def _existing_counts(path: Path | None) -> dict[tuple[str, str], int]:
    if path is None or not path.is_file():
        return {}
    counts: dict[tuple[str, str], int] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, delimiter="\t"):
            key = (row["repo"], row["command"])
            counts[key] = counts.get(key, 0) + 1
    return counts


def _append_row(row: dict[str, str], out: Path | None) -> None:
    if out is None:
        writer = csv.DictWriter(sys.stdout, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n")
        writer.writerow(row)
        sys.stdout.flush()
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    need_header = not out.is_file() or out.stat().st_size == 0
    with out.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n")
        if need_header:
            writer.writeheader()
        writer.writerow(row)


def _needs_repo(name: str, runs: int, counts: dict[tuple[str, str], int]) -> bool:
    return any(counts.get((name, cmd), 0) < runs for cmd in COMMANDS)


def _time_repo(name: str, repo: Path, target_rel: str, runs: int,
               meta: tuple[str, str, str, str], counts: dict[tuple[str, str], int],
               out: Path | None) -> None:
    for idx in range(1, runs + 1):
        for cmd, tag, drop in (("step-coverage-first", "first", True),
                               ("step-coverage-warm", "warm", False),
                               ("verify", "verify", False)):
            if counts.get((name, cmd), 0) >= idx:
                continue
            row = _run_one(name, repo, target_rel, cmd, f"{tag}-{idx}", drop, meta)
            _append_row(row, out)
            counts[(name, cmd)] = counts.get((name, cmd), 0) + 1
    _git(repo, "checkout", "--", target_rel)
    _drop_step_state(repo, drop_pool=True)


def _run_one(name: str, repo: Path, target_rel: str, command: str, marker: str,
             drop_pool: bool, meta: tuple[str, str, str, str]) -> dict[str, str]:
    commit, version, machine, day = meta
    _apply_step_edit(repo, target_rel, marker)
    if command == "verify":
        elapsed, _ = _crapkit(repo, "verify")
    else:
        _drop_step_state(repo, drop_pool=drop_pool)
        elapsed, out = _crapkit(repo, "step-coverage", "--deadline", "1200")
        if "runner exit 0," not in out:
            raise RuntimeError(f"step-coverage did not complete with runner exit 0:\n{out}")
    print(f"[{name}] {command} ({marker}): {elapsed:.2f}s", file=sys.stderr, flush=True)
    return {
        "repo": name,
        "commit": commit,
        "crapkit_version": version,
        "machine": machine,
        "date": day,
        "command": command,
        "seconds": f"{elapsed:.2f}",
    }


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Measure step-coverage cost vs verify.")
    parser.add_argument("--repo", type=Path, default=root, help="crapkit repository root")
    parser.add_argument("--commit", default="HEAD", help="commit to measure in the scratch clone")
    parser.add_argument("--runs", type=int, default=5, help="runs per command per repo (default 5)")
    parser.add_argument("--out", default=str(root / "docs" / "notes" / "step-coverage-cost.tsv"),
                        help="output TSV path, or '-' for stdout")
    parser.add_argument("--resume", action="store_true",
                        help="keep existing rows in --out and run only missing iterations")
    parser.add_argument("--only", choices=("demo", "crapkit"), default=None,
                        help="measure only one repository")
    return parser.parse_args(argv)


def _init_output(out: Path | None, resume: bool) -> dict[tuple[str, str], int]:
    if out is None:
        csv.DictWriter(sys.stdout, fieldnames=COLUMNS, delimiter="\t",
                       lineterminator="\n").writeheader()
        sys.stdout.flush()
        return {}
    if resume:
        return _existing_counts(out)
    if out.is_file():
        out.unlink()
    return {}


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    source = args.repo.resolve()
    commit = _resolve_commit(source, args.commit)
    meta = (commit, _crapkit_version(), machine_label(),
            datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    out = None if args.out == "-" else Path(args.out)
    counts = _init_output(out, args.resume)
    with tempfile.TemporaryDirectory(prefix="crapkit-step-cost-") as tmp:
        base = Path(tmp)
        if args.only in (None, "demo") and _needs_repo("demo", args.runs, counts):
            demo = _prepare_demo(source, base / "demo")
            _time_repo("demo", demo, "calc/report.py", args.runs, meta, counts, out)
        if args.only in (None, "crapkit") and _needs_repo("crapkit", args.runs, counts):
            clone = _prepare_crapkit_clone(source, commit, base / "crapkit")
            _time_repo("crapkit", clone, "src/crapkit/gitpaths.py", args.runs, meta, counts, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
