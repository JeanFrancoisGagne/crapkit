/**
 * crapkit host adapter for pi (oh-my-pi).
 *
 * Runs `crapkit step --json --session <id>` at each turn's end, holds the next
 * model call in `context` up to 20 s for the answer, renders the bounded step
 * packet from documented step fields, and delivers it as a steer message.
 * Answers arriving after the next model call started or after leaving the tree
 * are dropped and logged as dropped, never as delivered.
 */

const STEP_TIMEOUT_MS = 20_000;
const DEFAULT_CAP_BYTES = 2000;
const MAX_COMMAND_FILES = 25;
const MAX_MOVED_SHOWN = 3;
const MAX_GIT_ERROR_BYTES = 160;
const CUSTOM_TYPE = "crapkit";
const CMD = "crapkit";

const ADVISORY_FINDINGS = new Set(["over_ceiling", "marked_rise", "unproven_rise"]);
const UNJUDGED_STATES = new Set(["unread", "unreadable_name"]);
const HEAD_PHRASES: ReadonlyArray<readonly [string, string]> = [
  ["marked_rise", "marked function(s) rose past their ratchet mark"],
  ["unproven_rise", "marked function(s) rose in ccn and may pass their ratchet mark"],
];

const UTF8 = new TextEncoder();

interface StepBounds {
  low: number;
  high: number;
}

interface StepWas {
  ccn: number;
  step: number;
}

interface StepHistory {
  status: string;
  was: StepWas | null;
}

interface StepFunction {
  path: string;
  line: number;
  handle: string;
  ccn: number;
  crap: number | null;
  cov: number | null;
  crap_bounds: StepBounds | null;
  finding: string;
  mark: number | null;
  base_ccn: number | null;
  carried_from: string | null;
  mark_ambiguity: string | null;
  history: StepHistory;
  uncovered_changed_lines?: number[];
  loaded?: boolean;
}

interface StepAnswer {
  state: string;
  moved_files?: string[];
  git_error?: string;
}

interface StepCommands {
  step_coverage?: string;
}

interface StepFile {
  path: string;
  ceiling: number | null;
  state: string;
  reason: string | null;
}

interface StepRoot {
  files: StepFile[];
  functions: StepFunction[];
}

interface StepResult {
  outcome: string;
  coverage_source: string;
  store: string | null;
  cap_bytes: number;
  omitted_files?: number;
  roots: StepRoot[];
  step_answer?: StepAnswer | null;
  commands?: StepCommands | null;
}

interface ExecOptions {
  cwd?: string;
  timeout?: number;
}

interface ExecResult {
  stdout: string;
  stderr: string;
  code: number;
  killed: boolean;
}

interface Logger {
  info?(message: string): void;
  warn?(message: string): void;
  error?(message: string): void;
}

interface SessionManager {
  getSessionId?(): string | undefined;
}

interface ExtensionContext {
  cwd: string;
  sessionManager?: SessionManager;
}

interface CustomMessagePayload {
  customType: string;
  content: string;
  display: boolean;
}

interface SendMessageOptions {
  deliverAs?: "steer" | "followUp" | "nextTurn" | "aside";
  triggerTurn?: boolean;
}

interface ExtensionAPI {
  on(event: string, handler: (event: unknown, ctx: ExtensionContext) => Promise<void> | void): void;
  sendMessage(message: CustomMessagePayload, options?: SendMessageOptions): void;
  exec(command: string, args: string[], options?: ExecOptions): Promise<ExecResult>;
  logger?: Logger;
}

interface PendingStep {
  promise: Promise<void>;
  startedAt: number;
}

interface PacketParts {
  visible: StepFunction[];
  ceilings: Map<string, number>;
  unjudged: StepFile[];
}

// --- pure formatting helpers matching crapkit.step.render_text ---------------

function utf8Bytes(text: string): number {
  return UTF8.encode(text).length;
}

function roundHalfEven(value: number, decimals: number): string {
  const factor = 10 ** decimals;
  const scaled = value * factor;
  const floor = Math.floor(scaled);
  const diff = scaled - floor;
  let rounded = floor;
  if (diff > 0.5 + 1e-12) {
    rounded = floor + 1;
  } else if (Math.abs(diff - 0.5) <= 1e-12) {
    rounded = floor % 2 === 0 ? floor : floor + 1;
  }
  return (rounded / factor).toFixed(decimals);
}

function formatPct(cov: number): string {
  return `${roundHalfEven(cov * 100, 0)}%`;
}

function isFnVisible(fn: StepFunction): boolean {
  if (fn.finding === "back_under") {
    return true;
  }
  const hist = fn.history;
  const status = hist ? hist.status : "new";
  return ADVISORY_FINDINGS.has(fn.finding) && status !== "same";
}

function sortScore(fn: StepFunction): number {
  if (fn.crap != null) {
    return fn.crap;
  }
  const bounds = fn.crap_bounds;
  return bounds != null ? bounds.high : fn.ccn;
}

function cmpString(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function compareFunctions(a: StepFunction, b: StepFunction): number {
  return (
    sortScore(b) - sortScore(a) ||
    b.ccn - a.ccn ||
    cmpString(a.path, b.path) ||
    a.line - b.line ||
    cmpString(a.handle, b.handle)
  );
}

function collectRootFiles(root: StepRoot, ceilings: Map<string, number>, unjudged: StepFile[]): void {
  for (const file of root.files ?? []) {
    if (file.ceiling != null && !ceilings.has(file.path)) {
      ceilings.set(file.path, Math.trunc(file.ceiling));
    }
    if (UNJUDGED_STATES.has(file.state)) {
      unjudged.push(file);
    }
  }
}

function collectPacketParts(doc: StepResult): PacketParts {
  const visible: StepFunction[] = [];
  const ceilings = new Map<string, number>();
  const unjudged: StepFile[] = [];
  for (const root of doc.roots ?? []) {
    collectRootFiles(root, ceilings, unjudged);
    for (const fn of root.functions ?? []) {
      if (isFnVisible(fn)) {
        visible.push(fn);
      }
    }
  }
  visible.sort(compareFunctions);
  return { visible, ceilings, unjudged };
}

function placeSuffix(items: StepFunction[]): string {
  const paths = [...new Set(items.map((fn) => fn.path))].sort(cmpString);
  return paths.length === 1 ? ` in ${paths[0]}` : ` across ${paths.length} files`;
}

function ofKind(visible: StepFunction[], kind: string): StepFunction[] {
  return visible.filter((fn) => fn.finding === kind);
}

function packetHead(visible: StepFunction[], ceilings: Map<string, number>): string {
  const over = ofKind(visible, "over_ceiling");
  if (over.length > 0) {
    const ceiling = ceilings.get(over[0].path) ?? 0;
    return `crapkit advisory: ${over.length} function(s) over ceiling ${ceiling}${placeSuffix(over)}`;
  }
  for (const [kind, phrase] of HEAD_PHRASES) {
    const items = ofKind(visible, kind);
    if (items.length > 0) {
      return `crapkit advisory: ${items.length} ${phrase}${placeSuffix(items)}`;
    }
  }
  return `crapkit advisory: ${visible.length} function(s) back under ceiling${placeSuffix(visible)}`;
}

function rowCcn(fn: StepFunction): string {
  if (fn.finding !== "unproven_rise") {
    return String(fn.ccn);
  }
  const before = fn.base_ccn == null ? "new" : String(fn.base_ccn);
  return `${before} -> ${fn.ccn}`;
}

function rowScore(fn: StepFunction): string {
  if (fn.crap != null && fn.cov != null) {
    return `cov ${formatPct(fn.cov)}  crap ${roundHalfEven(fn.crap, 1)}`;
  }
  const bounds = fn.crap_bounds;
  if (bounds != null) {
    return `crap ${roundHalfEven(bounds.low, 1)}..${roundHalfEven(bounds.high, 1)}`;
  }
  return "";
}

function rowMark(fn: StepFunction): string {
  if (fn.mark == null) {
    return "";
  }
  const carried = fn.carried_from == null ? "" : ` (carried from ${fn.carried_from})`;
  return `  mark ${roundHalfEven(fn.mark, 4)}${carried}`;
}

function rowHistory(fn: StepFunction): string {
  const hist = fn.history;
  const status = hist ? hist.status : "new";
  const was = hist ? hist.was : null;
  if (was == null) {
    if (status === "new") {
      return "  new";
    }
    return status === "back_under" ? "  back under" : "";
  }
  if (status === "back_under") {
    return `  back under (was ${was.ccn} at step ${was.step})`;
  }
  return `  was ${was.ccn} at step ${was.step}`;
}

function stepDetailLine(fn: StepFunction): string | null {
  const parts: string[] = [];
  if (fn.loaded === false) {
    parts.push("no test loads this file");
  }
  const uncovered = fn.uncovered_changed_lines;
  if (Array.isArray(uncovered) && uncovered.length > 0) {
    parts.push(`changed lines no test ran: ${uncovered.join(",")}`);
  }
  return parts.length > 0 ? `    ${parts.join("; ")}` : null;
}

function formatRow(fn: StepFunction): string[] {
  const score = rowScore(fn);
  const mid = score ? `  ${score}` : "";
  const lines = [`  ccn ${rowCcn(fn)}${mid}  ${fn.path}:${fn.line}  ${fn.handle}${rowMark(fn)}${rowHistory(fn)}`];
  if (fn.mark_ambiguity != null) {
    lines.push(`    ${fn.mark_ambiguity}`);
  }
  const detail = stepDetailLine(fn);
  if (detail !== null) {
    lines.push(detail);
  }
  return lines;
}

function movedSummary(files: string[]): string {
  const shown = files.slice(0, MAX_MOVED_SHOWN);
  const extra = files.length - shown.length;
  const joined = shown.join(", ");
  return extra > 0 ? `${joined}, and ${extra} more` : joined;
}

function movedAnswerLine(answer: StepAnswer, stepCmd: string): string {
  const names = movedSummary(Array.isArray(answer.moved_files) ? answer.moved_files : []);
  const detail = names ? `moved: ${names}; run \`${stepCmd}\`` : `run \`${stepCmd}\``;
  return `step-coverage: answer is for an earlier tree (${detail})`;
}

function unknownAnswerLine(answer: StepAnswer, stepCmd: string): string {
  const raw = answer.git_error ? String(answer.git_error) : "git error";
  const err = utf8Bytes(raw) <= MAX_GIT_ERROR_BYTES ? raw : truncateUtf8(raw, MAX_GIT_ERROR_BYTES);
  return `step-coverage: answer could not be checked (${err}; run \`${stepCmd}\`)`;
}

function stepAnswerLine(answer: StepAnswer, stepCmd: string): string {
  if (answer.state === "moved") {
    return movedAnswerLine(answer, stepCmd);
  }
  if (answer.state === "unknown") {
    return unknownAnswerLine(answer, stepCmd);
  }
  if (answer.state === "expired") {
    return `step-coverage: last answer expired (run \`${stepCmd}\`)`;
  }
  if (answer.state === "none") {
    return `step-coverage: no answer (run \`${stepCmd}\`)`;
  }
  return `step-coverage: run \`${stepCmd}\``;
}

function stepCommand(doc: StepResult): string {
  const commands = doc.commands;
  const found =
    commands !== null && commands !== undefined && typeof commands === "object" && !Array.isArray(commands)
      ? commands.step_coverage
      : undefined;
  return found || `${CMD} step-coverage`;
}

function lastRunCoverageLine(doc: StepResult, visible: StepFunction[]): string {
  if (doc.coverage_source === "last_run") {
    const hasMissing = visible.some((fn) => fn.crap == null);
    return hasMissing
      ? "coverage: last run (functions absent from it show CRAP bounds)"
      : "coverage: last run";
  }
  if (doc.store === "needs-migration") {
    return `coverage: none (store needs migration; run \`${CMD} coverage\`)`;
  }
  if (doc.store === "unreadable") {
    return `coverage: none (store unreadable; run \`${CMD} coverage\`)`;
  }
  return `coverage: none (run \`${CMD} coverage\` for CRAP with coverage)`;
}

function coverageLines(doc: StepResult, visible: StepFunction[]): string[] {
  if (doc.coverage_source === "step") {
    const hasMissing = visible.some((fn) => fn.crap == null);
    return [
      hasMissing
        ? "coverage: step (functions absent from it show CRAP bounds)"
        : "coverage: step",
    ];
  }
  const base = lastRunCoverageLine(doc, visible);
  const answer = doc.step_answer;
  if (answer === null || answer === undefined || typeof answer !== "object" || Array.isArray(answer)) {
    return [base];
  }
  return [base, stepAnswerLine(answer, stepCommand(doc))];
}

function recipeLines(): string[] {
  return [
    "recipe:",
    "  - Make failing tests pass first.",
    "  - Decompose any function over its Ceiling (coverage cannot save ccn over the Ceiling).",
    `  - New debt needs \`${CMD} ratchet seed --reason TEXT\`, which the pull request shows its reviewer.`,
    "  - Add no assertion-free tests, one-line wrappers, or weakened tests.",
  ];
}

function solveByteCount(baseLen: number): number {
  let digits = 1;
  while (true) {
    const candidate = baseLen + digits;
    if (String(candidate).length === digits) {
      return candidate;
    }
    digits += 1;
  }
}

function finalizePacket(lines: string[], leftOut: number, cap: number): string {
  const prefix = lines.join("\n") + (lines.length > 0 ? "\n" : "");
  const tail = ` bytes (${leftOut} left out, cap ${cap})`;
  const nbytes = solveByteCount(utf8Bytes(`${prefix}packet: ${tail}`));
  return `${prefix}packet: ${nbytes}${tail}`;
}

function restLines(leftOut: number): string[] {
  return leftOut > 0 ? [`  ... ${leftOut} more row(s) left out`] : [];
}

function truncateUtf8(text: string, maxBytes: number): string {
  const limit = Math.max(0, maxBytes - 3);
  let kept = "";
  let used = 0;
  for (const ch of text) {
    const size = utf8Bytes(ch);
    if (used + size > limit) {
      break;
    }
    kept += ch;
    used += size;
  }
  return kept + (maxBytes >= 3 ? "..." : "");
}

function fitHead(head: string, tailLines: string[], total: number, cap: number): string {
  const emptyPacket = finalizePacket([head, ...restLines(total), ...tailLines], total, cap);
  const excess = utf8Bytes(emptyPacket) - cap;
  if (excess <= 0) {
    return head;
  }
  return truncateUtf8(head, Math.max(0, utf8Bytes(head) - excess));
}

function unjudgedLine(file: StepFile): string {
  return `crapkit advisory: ${file.path} could not be judged: ${file.reason}`;
}

function appendUnjudgedFit(
  body: string[],
  unjudged: StepFile[],
  tailLines: string[],
  leftOut: number,
  cap: number,
): void {
  for (const file of unjudged) {
    const line = unjudgedLine(file);
    const trial = finalizePacket([...body, line, ...tailLines], leftOut, cap);
    if (utf8Bytes(trial) <= cap) {
      body.push(line);
    }
  }
}

function omittedFilesLines(doc: StepResult): string[] {
  const omitted = Math.trunc(Number(doc.omitted_files ?? 0));
  if (!(omitted > 0)) {
    return [];
  }
  return [`files: ${omitted} more changed file(s) not judged (cap ${MAX_COMMAND_FILES})`];
}

function renderAdvicePacket(doc: StepResult, parts: PacketParts, cap: number): string {
  const tailLines = [...omittedFilesLines(doc), ...coverageLines(doc, parts.visible), ...recipeLines()];
  const total = parts.visible.length;
  const head = fitHead(packetHead(parts.visible, parts.ceilings), tailLines, total, cap);
  const kept: string[] = [];
  let shown = 0;
  for (const fn of parts.visible) {
    const rowLines = formatRow(fn);
    const rem = total - (shown + 1);
    const trial = finalizePacket([head, ...kept, ...rowLines, ...restLines(rem), ...tailLines], rem, cap);
    if (utf8Bytes(trial) > cap) {
      break;
    }
    kept.push(...rowLines);
    shown += 1;
  }
  const leftOut = total - shown;
  const body = [head, ...kept, ...restLines(leftOut)];
  appendUnjudgedFit(body, parts.unjudged, tailLines, leftOut, cap);
  return finalizePacket([...body, ...tailLines], leftOut, cap);
}

function renderUnjudgedPacket(unjudged: StepFile[], cap: number, tailLines: string[] = []): string {
  const lines: string[] = [];
  for (let idx = 0; idx < unjudged.length; idx += 1) {
    const line = unjudgedLine(unjudged[idx]);
    const rem = unjudged.length - (idx + 1);
    const trial = finalizePacket([...lines, line, ...restLines(rem), ...tailLines], rem, cap);
    if (utf8Bytes(trial) <= cap) {
      lines.push(line);
    } else if (lines.length === 0) {
      const excess = utf8Bytes(trial) - cap;
      lines.push(truncateUtf8(line, Math.max(0, utf8Bytes(line) - excess)));
    } else {
      break;
    }
  }
  const leftOut = unjudged.length - lines.length;
  return finalizePacket([...lines, ...restLines(leftOut), ...tailLines], leftOut, cap);
}

export function renderStepPacket(doc: StepResult): string {
  if (doc.outcome === "silent") {
    return "";
  }
  const cap = typeof doc.cap_bytes === "number" ? Math.trunc(doc.cap_bytes) : DEFAULT_CAP_BYTES;
  const parts = collectPacketParts(doc);
  if (parts.visible.length === 0 && parts.unjudged.length === 0) {
    return "";
  }
  if (parts.visible.length === 0) {
    return renderUnjudgedPacket(parts.unjudged, cap, omittedFilesLines(doc));
  }
  return renderAdvicePacket(doc, parts, cap);
}

// --- runtime extension wiring ------------------------------------------------

function logLine(pi: ExtensionAPI, level: "info" | "warn" | "error", message: string): void {
  const singleLine = message.replace(/\s*\r?\n\s*/g, " ").trim();
  const fn = pi.logger?.[level] ?? pi.logger?.warn ?? pi.logger?.info;
  if (typeof fn === "function") {
    fn(singleLine);
  }
}

function extractErrorLine(stdout: string, stderr: string, code: number): string {
  const firstStderr = stderr
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find((line) => line.length > 0);
  if (firstStderr) {
    return firstStderr;
  }
  try {
    const parsed = JSON.parse(stdout) as { error?: { message?: unknown } };
    if (typeof parsed?.error?.message === "string" && parsed.error.message.trim()) {
      return `crapkit: ${parsed.error.message.trim()}`;
    }
  } catch {
    // Fall through to exit-code message.
  }
  return `crapkit step exited ${code}`;
}

function buildStepArgs(ctx: ExtensionContext): string[] {
  const sessionId = ctx.sessionManager?.getSessionId?.();
  if (typeof sessionId === "string" && sessionId.length > 0) {
    return ["step", "--json", "--session", sessionId];
  }
  return ["step", "--json"];
}

function parseStepResult(stdout: string): StepResult | null {
  try {
    const parsed: unknown = JSON.parse(stdout);
    if (parsed !== null && typeof parsed === "object") {
      return parsed as StepResult;
    }
    return null;
  } catch {
    return null;
  }
}

function isMissingCliError(err: unknown): boolean {
  if (err != null && typeof err === "object" && "code" in err && (err as { code?: unknown }).code === "ENOENT") {
    return true;
  }
  const msg = err instanceof Error ? err.message : String(err);
  return /ENOENT|not found/i.test(msg);
}

function waitBounded(promise: Promise<void>, timeoutMs: number): Promise<void> {
  if (timeoutMs <= 0) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, timeoutMs);
    const done = () => {
      clearTimeout(timer);
      resolve();
    };
    promise.then(done, done);
  });
}

export default function crapkitPiExtension(pi: ExtensionAPI): void {
  let treeGeneration = 0;
  let modelCallSeq = 0;
  let pending: PendingStep | null = null;

  const isStale = (myTree: number, myCall: number): boolean =>
    treeGeneration !== myTree || modelCallSeq !== myCall;

  const deliverIfCurrent = (doc: StepResult, myTree: number, myCall: number): void => {
    if (doc.outcome !== "advice" && doc.outcome !== "unjudged") {
      return;
    }
    const text = renderStepPacket(doc);
    if (!text) {
      return;
    }
    if (isStale(myTree, myCall)) {
      logLine(pi, "info", "crapkit: dropped step result (next model call started or tree changed)");
      return;
    }
    try {
      pi.sendMessage({ customType: CUSTOM_TYPE, content: text, display: true }, { deliverAs: "steer" });
      logLine(pi, "info", "crapkit: delivered step packet as steer");
    } catch (err) {
      const reason = err instanceof Error ? err.message : String(err);
      logLine(pi, "warn", `crapkit: failed to deliver step packet: ${reason}`);
    }
  };

  const handleExecResult = (res: ExecResult, myTree: number, myCall: number): void => {
    if (isStale(myTree, myCall)) {
      logLine(pi, "info", "crapkit: dropped step result (next model call started or tree changed)");
      return;
    }
    if (res.killed) {
      logLine(pi, "warn", "crapkit: dropped step result (timed out after 20s)");
      return;
    }
    if (res.code === 127) {
      logLine(pi, "warn", "crapkit: crapkit not found on PATH; skipping step check");
      return;
    }
    if (res.code !== 0) {
      logLine(pi, "warn", extractErrorLine(res.stdout, res.stderr, res.code));
      return;
    }
    const doc = parseStepResult(res.stdout);
    if (doc === null) {
      logLine(pi, "warn", "crapkit: unreadable JSON from crapkit step");
      return;
    }
    deliverIfCurrent(doc, myTree, myCall);
  };

  const runTurnStep = async (ctx: ExtensionContext, myTree: number, myCall: number): Promise<void> => {
    let res: ExecResult;
    try {
      res = await pi.exec(CMD, buildStepArgs(ctx), { cwd: ctx.cwd, timeout: STEP_TIMEOUT_MS });
    } catch (err) {
      const reason = err instanceof Error ? err.message : String(err);
      const prefix = isMissingCliError(err) ? "crapkit: crapkit not found on PATH" : "crapkit: step failed";
      logLine(pi, "warn", `${prefix} (${reason})`);
      return;
    }
    handleExecResult(res, myTree, myCall);
  };

  pi.on("turn_end", async (_event, ctx) => {
    const myTree = ++treeGeneration;
    const myCall = modelCallSeq;
    const entry: PendingStep = { promise: Promise.resolve(), startedAt: Date.now() };
    const promise = runTurnStep(ctx, myTree, myCall).finally(() => {
      if (pending === entry) {
        pending = null;
      }
    });
    entry.promise = promise;
    pending = entry;
    await promise;
  });

  pi.on("context", async () => {
    const current = pending;
    if (current === null) {
      return;
    }
    const remaining = Math.max(0, STEP_TIMEOUT_MS - (Date.now() - current.startedAt));
    await waitBounded(current.promise, remaining);
  });

  const markModelCallStarted = (): void => {
    modelCallSeq += 1;
  };
  pi.on("turn_start", markModelCallStarted);
  pi.on("before_provider_request", markModelCallStarted);

  const markTreeLeft = (): void => {
    treeGeneration += 1;
    pending = null;
  };
  pi.on("session_switch", markTreeLeft);
  pi.on("session_branch", markTreeLeft);
  pi.on("session_tree", markTreeLeft);
  pi.on("session_shutdown", markTreeLeft);
}
