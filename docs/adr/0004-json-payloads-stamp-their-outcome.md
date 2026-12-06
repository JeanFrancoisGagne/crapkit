---
status: accepted
---

# JSON payloads stamp their own outcome (schema 2)

A wrapper reading crapkit's schema 1 JSON had to infer failure from the exit code or by testing for a top-level `error` key. Two observed consumers read a failure as an empty success: `doctor --json` with no config, and `coverage --json` when every lane failed. Under schema 2, every JSON payload carries three top-level envelope keys:

- `schema`: `2`.
- `status`: `"ok"`, `"fail"`, or `"error"`.
  - `"ok"`: the command returned exit 0.
  - `"fail"`: the command returned a nonzero verdict exit carrying its payload (`verify` 3, 6, 7, 8 or 9; `rescore --gate` 3 or 6; `ratchet report --enforce` 1; `doctor` 1).
  - `"error"`: the command raised a `CrapkitError`, or returned any other nonzero exit (such as `coverage --json` printing a partial summary at exit 5).
- `exit`: the integer process exit code.

When a command raises under `--json`, stdout carries the error envelope `{"error": {"kind": "...", "message": "..."}, "exit": N, "schema": 2, "status": "error"}` (plus `unread_files` inside `error` for non-UTF-8 name refusals). `exit` moves out of `error` to the top level, and `error` is present only when the command raised. A partial payload printed at an error exit keeps all of its summary fields and is stamped `status: "error"` with its exit code.

`cli._shared.flush_json` is the one place that stamps every CLI JSON payload, calling `payload.stamp(argv, exit_code, raised)` once the command's exit code and raise flag are known. `payload.stamp` reads the single verdict-exit table `payload._VERDICT_EXITS` that `payload.read_outcome` already reads (`verify` from `verify.FINDING_KINDS`, `rescore --gate` from `scoring.GATE_VERDICT_EXITS`, `ratchet report --enforce` exit 1, `doctor` exit 1). No command handler passes verdict exits or stamps its own envelope, and a raised command is always `"error"` even if its exit code happens to be listed for a returned verdict (for example, `verify --json` raising exit 3 on unparseable `crapkit.toml` is `"error"`, while returning exit 3 on a claimed non-UTF-8 name is `"fail"`).

MCP boundary: every MCP tool follows one `isError` rule (`isError` is true only for `status: "error"` or a command that printed no JSON) and attaches `structuredContent` for every JSON object `read_outcome` returns, error envelopes included. ADR 0001's invalid-argument refusals and the server's no-config pointer remain plain MCP tool results with `isError: true`, text only, and no JSON envelope. Only CLI-shaped payloads and CLI error objects carry the schema 2 envelope.
