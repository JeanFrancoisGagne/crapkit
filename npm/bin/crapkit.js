#!/usr/bin/env node
// The npm package's one bin. It holds no copy of crapkit: it runs the PyPI
// release of this package's own version through uvx, so the version in
// package.json and the lockfile is the crapkit that runs. stdin, stdout and
// stderr are the child's own, and the child's exit code is this one's.
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const { constants } = require("node:os");
const path = require("node:path");
const { version } = require("../package.json");

const WINDOWS = process.platform === "win32";
const UVX = WINDOWS ? "uvx.exe" : "uvx";

function noUv() {
  process.stderr.write(`crapkit: uvx is not on PATH; install uv (https://docs.astral.sh/uv/), `
                       + `or install crapkit with \`pip install crapkit==${version}\`\n`);
  process.exit(127);
}

// A directory a PATH entry names by itself: on Windows a drive letter or a UNC
// share, never `\dir`, which follows the working directory's drive.
function anchored(entry) {
  return WINDOWS ? /^([A-Za-z]:[\\/]|[\\/]{2})/.test(entry) : path.isAbsolute(entry);
}

function runnable(candidate) {
  try {
    fs.accessSync(candidate, WINDOWS ? fs.constants.F_OK : fs.constants.X_OK);
    return fs.statSync(candidate).isFile();
  } catch {
    return false;
  }
}

// The first absolute PATH entry that holds uvx (uvx.exe on Windows, so a batch
// file is never chosen). Empty and relative entries are skipped: a bare name
// handed to spawn can let Windows search the working directory first, and a
// `.` or an empty entry on PATH does the same, so a cloned repo's uvx would run.
function findUvx() {
  for (const entry of (process.env.PATH || "").split(path.delimiter)) {
    const directory = WINDOWS ? entry.replace(/^"(.*)"$/, "$1") : entry;
    const candidate = anchored(directory) && path.join(directory, UVX);
    if (candidate && runnable(candidate)) {
      return candidate;
    }
  }
  return null;
}

const uvx = findUvx();
if (uvx === null) {
  noUv();
}

const child = spawn(uvx, ["--from", `crapkit==${version}`, "crapkit", ...process.argv.slice(2)],
                    { stdio: "inherit", shell: false });

child.on("error", (error) => {
  if (error.code === "ENOENT") {
    noUv();
  }
  process.stderr.write(`crapkit: cannot start ${uvx}: ${error.message}\n`);
  process.exit(126);
});

// A handler keeps node alive until the child exits. Windows hands Ctrl+C to
// every process on the console, the child included, and kill() there would be
// TerminateProcess, which skips uvx's own cleanup, so only POSIX forwards.
for (const name of ["SIGINT", "SIGTERM"]) {
  process.on(name, () => {
    if (!WINDOWS && child.exitCode === null) {
      child.kill(name);
    }
  });
}

child.on("exit", (code, signal) => {
  process.exit(signal ? 128 + constants.signals[signal] : code);
});
