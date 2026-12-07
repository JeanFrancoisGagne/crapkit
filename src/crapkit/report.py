"""One static HTML page for a scored run: the ranked worklist, the per-scope
grades, the trend series, and a banner when the artifacts behind them are stale.

The whole module is a pure function from two payloads the CLI already answers to
a string. It measures nothing and reads no file, so the page can never say
something `crapkit worklist --json` and `crapkit trend --json` do not.

Three decisions are load-bearing.

The page renders the worklist at its default, `worklist_top` rows. Rendering
every admitted row makes the HTML and DOM grow with the full corpus.
`report_top` refuses anything past REPORT_ROW_CEILING.

Every row carries the function's CRAP and coverage off the worklist payload,
and no more than that: dark lines, history and marks stay one `crapkit explain
PATH NAME` away, which each row prints, so the file stays in the tens of KB.

Every value that reaches the page goes through `_esc`. A function name is source
text, not markup: `read_chunk( path , max_bytes = 1 < < 20 )` is a real recorded
signature, and unescaped its `<` opens a tag that swallows the rest of the row.

The palette is the handbook's, copied verbatim so the tool has one look; the
contract test compares the two.
"""
from __future__ import annotations

from html import escape

from .errors import ConfigError
from .invocation import _self
from .named import first_few
from .packet import ENCODED_PREFIX, console_command

# Measured at 46,567 rows / 9.85 MB. A few thousand rows is already a page
# nobody scrolls; past that it is a page nobody opens.
REPORT_ROW_CEILING = 2000

_CHART_W = 660
_CHART_H = 130

_WORKLIST_COLUMNS = ("Risk", "CCN", "CRAP", "Cov", "nloc", "Churn", "Scope", "Function",
                     "Verdict", "Drill down")
_SCOPE_COLUMNS = ("Scope", "Functions", "Over target", "CRAP load", "Grade")
_SCOPE_COLUMNS_THRESHOLDS = ("Scope", "Functions", "Over target", "CRAP load",
                             "Coverage", "Thresholds", "Grade")
_THRESHOLD_KEYS = ("ccn_max", "coverage_min", "crap_goal", "ccn_goal", "coverage_goal")
_THRESHOLD_UNITS = (("ccn_max", ""), ("coverage_min", "%"), ("crap_goal", ""),
                    ("ccn_goal", ""), ("coverage_goal", "%"))
_TREND_COLUMNS = ("Run", "Commit", "When", "Functions", "Over target",
                  "CRAP load", "Average")

_EMPTY_RUN = {"run_id": 0, "commit": "", "created_at": "", "functions": 0,
              "over_target": 0, "crap_load": 0.0, "avg": 0.0, "by_scope": {}}


def report_top(worklist_top: int) -> int:
    """The row cap, or a refusal naming the knob that set it.

    A refusal beats a 10 MB page: the reader can lower `worklist_top` and get a
    page, and cannot un-hang a tab.
    """
    if worklist_top > REPORT_ROW_CEILING:
        raise ConfigError(
            f"report renders at most {REPORT_ROW_CEILING} rows and worklist_top is "
            f"{worklist_top}: lower [crapkit] worklist_top, or read the whole "
            f"ranking with `{_self()} worklist --json`")
    return worklist_top


def render_report(payload: dict) -> str:
    """The whole page.

    `payload` carries `repo`, `generated_at`, `target`, `lanes` (name and the
    note saying why its artifact cannot name line numbers, "" when it can), and
    the `worklist` and `trend` payloads verbatim.
    """
    body = [_header(payload), _banner(payload), _scopes(payload),
            _worklist(payload), _trend(payload), _footer(payload)]
    return (f"{_DOC_OPEN}<title>crapkit report: {_esc(payload['repo'])}</title>\n"
            f"<style>{_STYLE}</style>\n</head>\n<body>\n<div class=\"shell\">\n"
            + "\n".join(body) + "\n</div>\n</body>\n</html>\n")


def _esc(value) -> str:
    """Every value on the page passes through here. Paths, signatures, scope
    names and lane notes are all source text somebody else wrote."""
    return escape(str(value), quote=True)


# --- the page's parts --------------------------------------------------------

def _header(payload: dict) -> str:
    wl = payload["worklist"]
    return (f'<header class="hero"><p class="kicker">crapkit report &middot; '
            f'self-contained &middot; generated {_esc(payload["generated_at"])}</p>'
            f'<h1>{_esc(payload["repo"])}</h1>'
            f'<p class="standfirst">Run {_esc(wl["run_id"])} at '
            f'<code>{_esc(wl["commit"][:11])}</code>, target ccn {_esc(payload["target"])}. '
            f'Every number here comes from <code>crapkit worklist --json</code> and '
            f'<code>crapkit trend --json</code> at their defaults.</p></header>')


def _footer(payload: dict) -> str:
    wl = payload["worklist"]
    return (f'<footer>Ranked by risk (ccn times recency-weighted churn) over the '
            f'{_esc(wl["churn_window_months"])} months before HEAD\'s commit date, admitted at '
            f'ccn &gt;= {_esc(wl["floor"])}. Run the drill-down command on a row for its '
            f'dark lines, history and mark.</footer>')


# --- the banner --------------------------------------------------------------

def _banner(payload: dict) -> str:
    """Loud when anything makes the numbers below untrustworthy, quiet otherwise.

    Three separate faults read the same on the surface and want the same move,
    so they stack into one block rather than competing for the top of the page.
    """
    lanes = payload["lanes"]
    reasons = (_no_lane_reason(lanes) + _stale_lane_reason(lanes)
               + _changed_files_reason(payload["worklist"], payload.get("changed_files")))
    if reasons:
        return ('<div class="banner stale"><p class="shout">Read this before the '
                'numbers below</p>' + "".join(reasons) + "</div>")
    return (f'<div class="banner fresh"><p>All {len(lanes)} lane artifact(s) still '
            'describe this working tree, and no scored file changed since the run.</p></div>')


def _no_lane_reason(lanes: list[dict]) -> list[str]:
    if lanes:
        return []
    return ["<p>This repo declares no [[lane]], so no artifact can say which lines "
            "any test ran. Coverage reads 0 by default here, not by measurement.</p>"]


# The three sentences embedded in the HTML name the console script on purpose:
# the page is a document that travels to readers on other machines, and the
# generating interpreter's path is that machine's business, not the reader's.
# The report_top refusal above is terminal output and keeps _self().
def _stale_lane_reason(lanes: list[dict]) -> list[str]:
    """The blackout, stated at its real size.

    A stale lane whose stamp recorded no blob ids makes `load_uncovered` return
    no line numbers for ANY path, not just that lane's. A lane whose stamp did
    withholds only the files whose bytes moved since it measured them, and the
    note names them.
    """
    stale = [lane for lane in lanes if lane["note"]]
    if not stale:
        return []
    return [f"<p><b>{len(stale)} of {len(lanes)} lanes are stale.</b> "
            f"{_stale_reach(stale)} Rerun <code>crapkit coverage</code>.</p>"
            + _lane_list(stale)]


def _stale_reach(stale: list[dict]) -> str:
    if any(lane.get("blackout", True) for lane in stale):
        return "One stale lane blacks out line-level coverage repo-wide, not just its own scopes."
    return ("The files each note names show no dark lines until the lane runs again; "
            "every other file keeps its own.")


def _lane_list(stale: list[dict]) -> str:
    items = "".join(f'<li><b>{_esc(lane["name"])}</b>: {_esc(lane["note"])}</li>'
                    for lane in stale)
    return f'<ul class="lanes">{items}</ul>'


def _changed_files_reason(wl: dict, files: list[str] | None = None) -> list[str]:
    """Files the run scored hold other content now. A lane's note covers the
    lines its artifact names; this covers every number the run scored, a
    coverage_optional scope's included, which no lane note speaks for."""
    count = wl.get("scored_changes")
    if not count:
        return []
    named = f" ({_esc(first_few(files))})" if files else ""
    return [f'<p><b>{_esc(count)} file(s) the run scored changed since{named}.</b> Its numbers '
            'describe those files as they were: rerun '
            '<code>crapkit coverage --reuse-unchanged</code>.</p>']


# --- per-scope grades --------------------------------------------------------

def _newest_run(trend: dict) -> dict:
    """The run the grades describe. An empty history grades nothing rather than
    raising: a repo with one inventory run still gets a page."""
    runs = trend["runs"]
    return runs[-1] if runs else _EMPTY_RUN


def _has_scope_thresholds(by_scope: dict) -> bool:
    return any(block.get(k) is not None for block in by_scope.values() for k in _THRESHOLD_KEYS)


def _fmt_threshold(value) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def _scope_cov_cell(block: dict) -> str:
    pct = block.get("coverage_pct")
    text = "-" if pct is None else _esc(f"{pct:.1f}%")
    met = block.get("coverage_goal_met")
    if met is None:
        return text
    tone = "o" if met else "w"
    flag = "true" if met else "false"
    return f'{text} <span class="chip {tone}">coverage_goal_met: {flag}</span>'


def _scope_thresholds_cell(block: dict) -> str:
    parts = [f"{k} {_fmt_threshold(block[k])}{unit}"
             for k, unit in _THRESHOLD_UNITS if block.get(k) is not None]
    return _esc(", ".join(parts)) if parts else "-"


def _scopes(payload: dict) -> str:
    newest = _newest_run(payload["trend"])
    by_scope = newest["by_scope"]
    with_thresholds = _has_scope_thresholds(by_scope)
    columns = _SCOPE_COLUMNS_THRESHOLDS if with_thresholds else _SCOPE_COLUMNS
    rows = "".join(_scope_row(name, block, with_thresholds)
                   for name, block in sorted(by_scope.items()))
    return _section("scopes", "Grades by scope",
                    _table(columns, rows or _empty_row(len(columns), "no scored run yet")))


def _scope_row(name: str, block: dict, with_thresholds: bool = False) -> str:
    extra = (f'<td class="mono">{_scope_cov_cell(block)}</td>'
             f'<td class="mono">{_scope_thresholds_cell(block)}</td>'
             if with_thresholds else "")
    return (f'<tr data-scope="{_esc(name)}"><td class="mono">{_esc(name)}</td>'
            f'<td class="mono">{_esc(block["functions"])}</td>'
            f'<td class="mono">{_esc(block["over_target"])}</td>'
            f'<td class="mono">{_esc(block["crap_load"])}</td>'
            f'{extra}<td>{_grade_chip(block["grade"])}</td></tr>')


def _grade_chip(grade: str | None) -> str:
    label = "no grade" if grade is None else _esc(grade)
    return f'<span class="chip {_grade_tone(grade)}">{label}</span>'


def _grade_tone(grade: str | None) -> str:
    """One letter, one colour. `score.grade` answers A+, A, B, C, D, F or None:
    green through B, amber at C or None, red at D and F."""
    if grade is None or grade.startswith("C"):
        return "w"
    if grade.startswith(("A", "B")):
        return "o"
    return "a"


# --- the worklist ------------------------------------------------------------

def _worklist(payload: dict) -> str:
    wl = payload["worklist"]
    rows = "".join(_worklist_row(entry) for entry in wl["active"])
    table = _table(_WORKLIST_COLUMNS,
                   rows or _empty_row(len(_WORKLIST_COLUMNS), "nothing admitted"))
    return _section("worklist", f'Worklist: {len(wl["active"])} ranked, '
                                f'{_esc(wl["dormant_count"])} dormant', table)


def _worklist_row(entry: dict) -> str:
    """One ranked function. `risk` prints as the payload carries it, so a number
    read off the page and one read off `worklist --json` are the same number."""
    return (f'<tr class="wl"><td class="mono">{_esc(entry["risk"])}</td>'
            f'<td class="mono">{_esc(entry["ccn"])}</td>'
            f'<td class="mono">{_crap_cell(entry)}</td>'
            f'<td class="mono">{_cov_cell(entry)}</td>'
            f'<td class="mono">{_esc(entry["nloc"])}</td>'
            f'<td class="mono">{_esc(entry["commits"])}c/{_esc(entry["authors"])}a</td>'
            f'<td class="mono">{_esc(entry["scope"])}</td>'
            f'<td>{_function_cell(entry)}</td>'
            f'<td>{_verdict_cell(entry)}</td>'
            f'<td class="cmd">{_command_cell(entry)}</td></tr>')


def _crap_cell(entry: dict) -> str:
    """The score as `worklist --json` carries it, one decimal. Empty on a row no
    run scored (an inventory-only run), never a number the page invented."""
    crap = entry.get("crap")
    return "" if crap is None else _esc(f"{crap:.1f}")


def _cov_cell(entry: dict) -> str:
    cov = entry.get("cov")
    return "" if cov is None else _esc(f"{cov:.0%}")


def _function_cell(entry: dict) -> str:
    return (f'<div class="fn mono">{_esc(entry["function"])}</div>'
            f'<div class="loc">{_esc(entry["path"])}:{_esc(entry["start"])}</div>')


def _tier_chip(entry: dict) -> str:
    tier, reason = entry.get("tier"), entry.get("tier_reason")
    if tier == "goal" and reason:
        return _chip(f"goal:{reason}", "w")
    if tier == "limit" and reason in ("ccn_max", "coverage_min"):
        return _chip(f"limit:{reason}", "a")
    return ""


def _verdict_cell(entry: dict) -> str:
    """`flag` and `remedy` are the run's own verdict, null on an inventory run."""
    chips = [_chip(entry["flag"], _flag_tone(entry["flag"])),
             _chip(entry["remedy"], _remedy_tone(entry["remedy"])),
             _tier_chip(entry)]
    return "".join(c for c in chips if c)


def _chip(text, tone: str) -> str:
    return "" if text is None else f'<span class="chip {tone}">{_esc(text)}</span>'


def _flag_tone(flag) -> str:
    return "i" if flag == "measured" else "w"


def _remedy_tone(remedy) -> str:
    return "o" if remedy == "ok" else "a"


def _command_cell(entry: dict) -> str:
    """The drill-down command, and under the encoded Windows form the arguments
    it carries: base64 hides which function the line opens."""
    command = _drill_down(entry)
    if not command.startswith(ENCODED_PREFIX):
        return f"<code>{command}</code>"
    carried = _esc(" ".join(_explain_arguments(entry)))
    return f'<code>{command}</code><div class="loc">encoded form of: {carried}</div>'


def _drill_down(entry: dict) -> str:
    """The command that opens the row: dark lines, history, the committed mark.

    Spelled by the brief's own builder, so one line pastes intact into sh, cmd.exe
    and PowerShell."""
    return _esc(console_command(_explain_arguments(entry)))


def _explain_arguments(entry: dict) -> list[str]:
    """A path that starts with a hyphen follows `--`, where argparse reads it as
    the path rather than an option."""
    selector = entry.get("handle") or str(entry["start"])
    marker = ["--"] if entry["path"].startswith("-") else []
    return ["explain", *marker, entry["path"], selector]


# --- the trend series --------------------------------------------------------

def _trend(payload: dict) -> str:
    runs = payload["trend"]["runs"]
    rows = "".join(_trend_row(run) for run in runs)
    table = _table(_TREND_COLUMNS, rows or _empty_row(len(_TREND_COLUMNS), "no scored run yet"))
    return _section("trend", f"Trend: {len(runs)} scored run(s)", _chart(runs) + table)


def _trend_row(run: dict) -> str:
    return (f'<tr data-run="{_esc(run["run_id"])}">'
            f'<td class="mono">{_esc(run["run_id"])}</td>'
            f'<td class="mono">{_esc(run["commit"][:11])}</td>'
            f'<td class="mono">{_esc(run["created_at"])}</td>'
            f'<td class="mono">{_esc(run["functions"])}</td>'
            f'<td class="mono">{_esc(run["over_target"])}</td>'
            f'<td class="mono">{_esc(run["crap_load"])}</td>'
            f'<td class="mono">{_esc(run["avg"])}</td></tr>')


def _chart(runs: list[dict]) -> str:
    """CRAP load per run as one polyline. Two runs is the smallest series with a
    direction; one run is a dot nobody can read a trend off."""
    loads = [run["crap_load"] for run in runs]
    if len(loads) < 2:
        return ""
    points = " ".join(f"{x},{y}" for x, y in _chart_points(loads))
    return (f'<figure class="panel"><svg viewBox="0 0 {_CHART_W} {_CHART_H}" role="img" '
            f'aria-label="CRAP load across {len(loads)} runs">'
            f'<polyline class="series" points="{points}"/></svg>'
            f'<figcaption>CRAP load across {len(loads)} scored runs, oldest at the left. '
            f'Peak {_esc(max(loads))}. Down is better.</figcaption></figure>')


def _chart_points(loads: list[float]) -> list[tuple[float, float]]:
    """Load scaled to the box, oldest first. A flat-zero series draws along the
    floor rather than dividing by nothing."""
    top = max(loads) or 1.0
    step = _CHART_W / (len(loads) - 1)
    return [(round(i * step, 1), round(_CHART_H - 8 - (value / top) * (_CHART_H - 16), 1))
            for i, value in enumerate(loads)]


# --- markup helpers ----------------------------------------------------------

def _section(anchor: str, title: str, body: str) -> str:
    return f'<section id="{anchor}">\n<h2>{title}</h2>\n{body}\n</section>'


def _table(columns: tuple[str, ...], rows: str) -> str:
    head = "".join(f"<th>{column}</th>" for column in columns)
    return (f'<div class="tw"><table><thead><tr>{head}</tr></thead>'
            f"<tbody>{rows}</tbody></table></div>")


def _empty_row(width: int, text: str) -> str:
    return f'<tr><td colspan="{width}" class="empty">{_esc(text)}</td></tr>'


_DOC_OPEN = ('<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
             '<meta name="viewport" content="width=device-width, initial-scale=1">\n')

# Copied from docs/handbook.html so the tool has one look. The contract test
# compares every colour token here against that page.
_STYLE = """
  :root {
    --paper: #FAF8F4; --ink: #211C17; --muted: #6E6459; --faint: #766B5E;
    --line: #E5DFD5; --card: #FFFFFF; --card-line: #EAE4DA;
    --accent: #A6391F; --accent-soft: #F7E9E4;
    --ok: #276B3D; --ok-soft: #E7F2EA;
    --warn: #8A5900; --warn-soft: #F8EFDC;
    --info: #3B5B8C; --info-soft: #E8EEF7;
    --data1: #A6391F; --data2: #B8860B; --data3: #3E6B8F; --data4: #2E7D46;
    --code-bg: #F1EDE5; --grid: #E9E3D8;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --paper: #17140F; --ink: #EAE4DB; --muted: #A79C8D; --faint: #A79C8D;
      --line: #322C24; --card: #1F1B15; --card-line: #373128;
      --accent: #E0714F; --accent-soft: #33211B;
      --ok: #6FBF8A; --ok-soft: #1E2E23;
      --warn: #D9A250; --warn-soft: #302716;
      --info: #8AA8D4; --info-soft: #1E2634;
      --data1: #E0714F; --data2: #D9A250; --data3: #7FA3C8; --data4: #6FBF8A;
      --code-bg: #262119; --grid: #2C271F;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--paper); color: var(--ink);
         font: 16px/1.62 system-ui, "Segoe UI", Roboto, "Helvetica Neue", sans-serif; }
  .shell { max-width: 1080px; margin: 0 auto; padding: 40px 24px 90px; }
  code, .mono { font-family: ui-monospace, Consolas, "Cascadia Mono", Menlo, monospace; }
  code { font-size: .85em; background: var(--code-bg); padding: 1px 5px; border-radius: 3px;
         white-space: nowrap; }

  header.hero { padding: 30px 0 24px; border-bottom: 3px solid var(--accent);
                position: relative; overflow: hidden; }
  header.hero::after { content: "ccn2"; position: absolute; right: -10px; top: -30px;
    font: 700 170px/1 Charter, Cambria, Georgia, serif; color: var(--accent);
    opacity: .06; pointer-events: none; user-select: none; }
  .kicker { font: 600 12px/1 system-ui, sans-serif; letter-spacing: .16em;
            text-transform: uppercase; color: var(--accent); margin: 0 0 16px; }
  h1 { font-family: Charter, "Bitstream Charter", Cambria, Georgia, serif;
       font-size: clamp(38px, 6vw, 56px); font-weight: 700; line-height: 1.02;
       letter-spacing: -.015em; margin: 0 0 14px; }
  .standfirst { max-width: 66ch; font-size: 17px; color: var(--muted); margin: 0; }
  h2 { font-family: Charter, "Bitstream Charter", Cambria, Georgia, serif;
       font-size: 28px; font-weight: 700; margin: 56px 0 10px; padding-top: 20px;
       border-top: 1px solid var(--line); }
  p { max-width: 72ch; margin: 0 0 12px; }

  .banner { margin: 24px 0 0; padding: 16px 20px; border-radius: 8px;
            border-left: 5px solid var(--ok); background: var(--ok-soft); }
  .banner p { margin: 0 0 8px; font-size: 14.5px; }
  .banner p:last-child { margin-bottom: 0; }
  .banner.stale { border-left-color: var(--accent); background: var(--accent-soft); }
  .banner.stale .shout { font: 700 15px/1.3 system-ui, sans-serif;
                         text-transform: uppercase; letter-spacing: .05em;
                         color: var(--accent); }
  ul.lanes { margin: 6px 0 0; padding-left: 22px; font-size: 13.5px; color: var(--muted); }
  ul.lanes li { margin-bottom: 5px; }
  ul.lanes b { color: var(--ink); font-family: ui-monospace, Consolas, monospace; }

  .tw { overflow-x: auto; border: 1px solid var(--card-line); border-radius: 8px;
        background: var(--card); margin: 16px 0; }
  table { border-collapse: collapse; width: 100%; min-width: 720px; font-size: 14px; }
  th { font: 700 11px/1.3 system-ui, sans-serif; letter-spacing: .09em;
       text-transform: uppercase; text-align: left; color: var(--muted);
       padding: 11px 14px 9px; border-bottom: 2px solid var(--line); }
  td { padding: 9px 14px; border-bottom: 1px solid var(--line); vertical-align: top; }
  tr:last-child td { border-bottom: none; }
  tbody tr:hover td { background: color-mix(in srgb, var(--accent) 4%, transparent); }
  td.mono { white-space: nowrap; font-size: 13px; }
  td.cmd code { white-space: normal; overflow-wrap: anywhere; }
  td.empty { color: var(--faint); font-style: italic; }
  .fn { font-size: 13px; word-break: break-word; }
  .loc { font-size: 12px; color: var(--faint); font-family: ui-monospace, Consolas, monospace; }

  .chip { display: inline-block; font: 700 10.5px/1 system-ui, sans-serif;
          letter-spacing: .07em; text-transform: uppercase; padding: 4px 8px 3px;
          border-radius: 3px; white-space: nowrap; margin: 0 4px 3px 0; }
  .chip.a { background: var(--accent-soft); color: var(--accent); }
  .chip.o { background: var(--ok-soft); color: var(--ok); }
  .chip.w { background: var(--warn-soft); color: var(--warn); }
  .chip.i { background: var(--info-soft); color: var(--info); }

  figure.panel { margin: 18px 0; background: var(--card); border: 1px solid var(--card-line);
                 border-radius: 10px; padding: 16px 18px 10px; overflow-x: auto; }
  figcaption { font-size: 13px; color: var(--faint); margin-top: 8px; }
  svg { display: block; max-width: 100%; height: auto; }
  svg .series { fill: none; stroke: var(--data1); stroke-width: 2.5;
                stroke-linejoin: round; stroke-linecap: round; }

  footer { margin-top: 60px; padding-top: 20px; border-top: 1px solid var(--line);
           color: var(--faint); font-size: 13.5px; max-width: 76ch; }
  ::selection { background: var(--accent-soft); }
  @media (max-width: 640px) { .shell { padding: 28px 16px 60px; }
    header.hero::after { display: none; } }
  @media print { body { background: #fff; color: #111; }
    header.hero::after { display: none; } .tw, figure { break-inside: avoid; } }
"""
