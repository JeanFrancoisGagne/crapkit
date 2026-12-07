"""Stand-in JS test runner that replays a recorded istanbul artifact.

Used by e2e and accuracy tests so no Node process is needed in pytest.
Requires `node_modules` in the current working directory, the way vitest
and jest require installed packages, and writes absolute keys rooted at
the working directory (or `--live-root` for live-checkout refusal tests).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _extra_entry(abs_path: str) -> dict:
    return {
        "path": abs_path,
        "fnMap": {"0": {"name": "dep", "decl": {"start": {"line": 1, "column": 0}},
                        "loc": {"start": {"line": 1, "column": 0}, "end": {"line": 3, "column": 1}}}},
        "f": {"0": 1},
        "statementMap": {"0": {"start": {"line": 2, "column": 2}, "end": {"line": 2, "column": 12}}},
        "s": {"0": 1},
        "branchMap": {},
        "b": {},
    }


def _rebased(raw: dict, root: str) -> dict:
    out = {}
    for rel, entry in raw.items():
        key = os.path.join(root, *rel.split("/"))
        copied = dict(entry)
        copied["path"] = key
        out[key] = copied
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("recording")
    parser.add_argument("output")
    parser.add_argument("--require-file", default="")
    parser.add_argument("--live-root", default="")
    parser.add_argument("--extra-key", action="append", default=[])
    args = parser.parse_args(argv)

    cwd = Path.cwd()
    if not (cwd / "node_modules").is_dir():
        print("Error: Cannot find runner package in node_modules", file=sys.stderr)
        return 1
    if args.require_file and not (cwd / args.require_file).is_file():
        print(f"Error: missing expected package file {args.require_file}", file=sys.stderr)
        return 1

    recording = Path(args.recording)
    if not recording.is_file():
        recording = HERE / args.recording
    raw = json.loads(recording.read_text(encoding="utf-8"))
    root = args.live_root or str(cwd)
    replayed = _rebased(raw, root)
    for extra in args.extra_key:
        replayed[extra] = _extra_entry(extra)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(replayed, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
