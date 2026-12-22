"""The Excel export of one run (job): the figures, and everything that took
part, full texts. An internal working file for analysis.

Sheets (``SHEETS``): Summary (run facts and the per-model table), By kind,
Material types, Questions (one row per question and model, both counted
verdicts side by side), the row-level sheets Generated, Rejected, Kept,
Writer calls, Filter, Answers, Judging, Timing, and Settings last. Every
figure is read from the run's aggregate (``run_view``), the one the run page
shows. A combined run adds a Members sheet after Summary; its Filter,
Answers and Judging rows lead with the member job, and "Counted" marks only
the observation its figures count.

Rows follow the question order (``question_order``). Rates are numbers in a
% format, lifts in points, timestamps Excel dates in UTC. A text longer than
an Excel cell holds continues in "(part 2)", "(part 3)" columns of the same
row. What a run did not record is left empty.

Written with openpyxl in write-only mode: one sheet's rows are built in memory
(the part columns must be known before the header), written, then dropped.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import IO, Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import to_excel
from openpyxl.worksheet._write_only import WriteOnlyWorksheet
from sqlalchemy import select
from sqlalchemy.orm import Session

from syft_benchmark.config import PairStatus, StatusReason
from syft_benchmark.db.models import Job, QaPair, Result, Run, Target, WriterCall
from syft_benchmark.generation import decisions, entities, material, recorded
from syft_benchmark.generation.article_dates import DATE_KEY, URL_KEY
from syft_benchmark.generation.web_check import is_mirror
from syft_benchmark.llm.web_search import (
    cites_article,
    exa_cost_of,
    search_exclusion_of,
    search_limit_reached_of,
    search_over_cap_of,
)
from syft_benchmark.question_order import answer_order, pair_key, pair_order
from syft_benchmark.report import (
    combined_view,
    job_params,
    pair_calls,
    run_view,
    writing_view,
)
from syft_benchmark.report.counted import (
    AnswerKey,
    Panel,
    group_answers,
    pick,
    primary_judge,
)
from syft_benchmark.report.filter_view import (
    Decision,
    counts_of,
    job_decisions,
    job_pairs,
)
from syft_benchmark.report.search_pages import (
    finds_article,
    queries_in,
    queries_text,
)
from syft_benchmark.retrieval.answer_hit import answer_shown
from syft_benchmark.retrieval.archive_search import ARCHIVE_SEARCH
from syft_benchmark.retrieval.arm_c import shown_of
from syft_benchmark.runs.judge_stage import OWNER_OVERRIDE
from syft_benchmark.runs.result_views import behavior_of, names_fact_of

# Excel's limit on the characters of one cell.
CELL_LIMIT = 32_767

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

SHEETS = (
    "Summary",
    "By kind",
    "Material types",
    "Questions",
    "Generated",
    "Rejected",
    "Kept",
    "Writer calls",
    "Filter",
    "Answers",
    "Judging",
    "Timing",
    "Settings",
)
# A combined run lists its member runs after the Summary.
COMBINED_SHEETS = (SHEETS[0], "Members", *SHEETS[1:])

TEXT_METRICS = ("bleu", "rouge1_f", "rouge2_f", "rougeL_f", "bertscore_f1")
UNKNOWN = "unknown"

# The Rejected stage of questions the set cap took out.
CAP = "cap"
# The Rejected stage of control questions over the control share.
CONTROL_SHARE = "control share"
# Set by the set, not by a filter decision: the stage each is listed under.
_SET_STAGES = {
    StatusReason.ROTATION.value: CAP,
    StatusReason.CONTROL_SHARE.value: CONTROL_SHARE,
}


def filename(endpoint: str, created_at: datetime | None) -> str:
    """``<endpoint>-run-<YYYY-MM-DD-HHMM>.xlsx``."""
    clean = re.sub(r"[^A-Za-z0-9]+", "-", endpoint).strip("-").lower() or "endpoint"
    stamp = (
        created_at.astimezone(UTC).strftime("%Y-%m-%d-%H%M")
        if created_at
        else "undated"
    )
    return f"{clean}-run-{stamp}.xlsx"


# --- cells ------------------------------------------------------------------


# Number formats. A rate is a share (0.42) shown as 42.0%; a lift is in
# points.
PCT = "0.0%"
POINTS = "+0;-0;0"
DATE = "yyyy-mm-dd"
DATETIME = "yyyy-mm-dd hh:mm:ss"
_TIME_FORMATS = (DATE, DATETIME)


@dataclass(frozen=True, slots=True)
class Col:
    title: str
    width: float = 14
    # Free text: wrapped. Any column splits into parts past the cell limit.
    long: bool = False
    # The number format of the column's numbers; DATE and DATETIME also read
    # ISO texts as Excel dates (UTC).
    fmt: str | None = None
    # Left out of the sheet when no row has a value.
    optional: bool = False


def _text(value: Any) -> str:
    """A cell-safe string (no control characters Excel refuses)."""
    return str(ILLEGAL_CHARACTERS_RE.sub("", str(value)))


def _naive(value: datetime) -> datetime:
    """A UTC datetime without its zone: Excel keeps no zone."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _parsed(text: str, fmt: str) -> datetime | date | None:
    """An ISO date or timestamp as a cell date; None — not one."""
    try:
        if fmt == DATE and len(text) == 10:
            return date.fromisoformat(text)
        return _naive(datetime.fromisoformat(text))
    except ValueError:
        return None


def _scalar(value: Any) -> bool:
    return isinstance(value, str | int | float) and not isinstance(value, bool)


def _value(value: Any) -> Any:
    """A Python value as a cell value; None stays empty."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return value
    if isinstance(value, datetime):
        return _naive(value)
    if isinstance(value, date):
        return value
    if isinstance(value, list) and all(_scalar(v) for v in value):
        return _text(", ".join(str(v) for v in value)) or None
    if isinstance(value, dict | list):
        return _text(json.dumps(value, ensure_ascii=False, default=str))
    return _text(value)


def _parts(text: str) -> list[str]:
    return [text[i : i + CELL_LIMIT] for i in range(0, len(text), CELL_LIMIT)]


class _Styles:
    """The sheet's cell styles, resolved once: setting a style per cell
    costs more than writing it."""

    def __init__(self, ws: WriteOnlyWorksheet) -> None:
        self._ws = ws
        self._found: dict[tuple[bool, bool, str | None], Any] = {}
        self.head = self.of(bold=True, wrap=True)
        self.bold = self.of(bold=True)
        self.top = self.of()

    def of(
        self, *, bold: bool = False, wrap: bool = False, fmt: str | None = None
    ) -> Any:
        key = (bold, wrap, fmt)
        if key not in self._found:
            cell = WriteOnlyCell(self._ws)
            if bold:
                cell.font = Font(bold=True)
            cell.alignment = Alignment(wrap_text=wrap, vertical="top")
            if fmt:
                cell.number_format = fmt
            self._found[key] = cell._style
        return self._found[key]


@dataclass(frozen=True, slots=True)
class _ColStyle:
    text: Any
    # None — numbers go in unstyled (the fastest write).
    number: Any
    time: Any


def _col_style(style: _Styles, col: Col) -> _ColStyle:
    return _ColStyle(
        text=style.of(wrap=col.long),
        number=style.of(fmt=col.fmt) if col.fmt else None,
        time=style.of(fmt=col.fmt if col.fmt in _TIME_FORMATS else DATETIME),
    )


def _cell(ws: WriteOnlyWorksheet, value: Any, style: _ColStyle) -> Any:
    if value is None:
        return None
    if isinstance(value, int | float):
        if style.number is None:
            return value
        cell = WriteOnlyCell(ws, value)
        cell._style = style.number
        return cell
    if isinstance(value, datetime | date):
        # As Excel's day number: quicker to write than a date.
        cell = WriteOnlyCell(ws, to_excel(value))
        cell._style = style.time
        return cell
    cell = WriteOnlyCell(ws, value)
    # A text starting with "=" is text, not a formula.
    cell.data_type = "s"
    cell._style = style.text
    return cell


@dataclass(slots=True)
class _Table:
    """A sheet's table ready to write: headers with part columns where a
    text runs past the cell limit."""

    headers: list[str]
    cols: list[Col]
    # How many cell columns each column takes.
    parts: list[int]
    cells: list[list[Any]]


def _table(cols: Sequence[Col], rows: Sequence[Sequence[Any]]) -> _Table:
    cols = list(cols)
    keep = [
        i
        for i, col in enumerate(cols)
        if not col.optional or any(row[i] not in (None, "") for row in rows)
    ]
    if len(keep) < len(cols):
        cols = [cols[i] for i in keep]
        rows = [[row[i] for i in keep] for row in rows]
    cells = [[_value(v) for v in row] for row in rows]
    for i, col in enumerate(cols):
        if col.fmt in _TIME_FORMATS:
            for row in cells:
                if isinstance(row[i], str):
                    row[i] = _parsed(row[i], col.fmt) or row[i]
    parts = [1] * len(cols)
    for row in cells:
        for i, value in enumerate(row):
            if isinstance(value, str) and len(value) > CELL_LIMIT:
                parts[i] = max(parts[i], math.ceil(len(value) / CELL_LIMIT))
    headers: list[str] = []
    for col, n in zip(cols, parts, strict=True):
        headers += [
            col.title if k == 1 else f"{col.title} (part {k})" for k in range(1, n + 1)
        ]
    return _Table(headers, cols, parts, cells)


def _emit(ws: WriteOnlyWorksheet, style: _Styles, table: _Table) -> None:
    """The table's header and rows, appended to ``ws``."""
    styles: list[_ColStyle] = []
    for col, n in zip(table.cols, table.parts, strict=True):
        styles += [_col_style(style, col)] * n
    head = []
    for title in table.headers:
        cell = WriteOnlyCell(ws, title)
        cell.data_type = "s"
        cell._style = style.head
        head.append(cell)
    ws.append(head)
    for row in table.cells:
        out: list[Any] = []
        for value, n in zip(row, table.parts, strict=True):
            if n == 1:
                out.append(value)
                continue
            chunks: list[Any] = _parts(value) if isinstance(value, str) else [value]
            out.extend([*chunks, *([None] * (n - len(chunks)))])
        ws.append([_cell(ws, v, styles[i]) for i, v in enumerate(out)])


def _widths(ws: WriteOnlyWorksheet, table: _Table) -> None:
    n = 1
    for col, k in zip(table.cols, table.parts, strict=True):
        for _ in range(k):
            ws.column_dimensions[get_column_letter(n)].width = col.width
            n += 1


def _sheet(
    wb: Workbook,
    name: str,
    cols: Sequence[Col],
    rows: Sequence[Sequence[Any]],
) -> None:
    """One sheet: a frozen, filtered header, then the rows."""
    table = _table(cols, rows)
    ws = wb.create_sheet(name)
    style = _Styles(ws)
    _widths(ws, table)
    ws.freeze_panes = "A2"
    last = get_column_letter(len(table.headers))
    ws.auto_filter.ref = f"A1:{last}{len(table.cells) + 1}"
    _emit(ws, style, table)


def _summary_sheet(
    wb: Workbook,
    facts: Sequence[tuple[str, Any]],
    cols: Sequence[Col],
    rows: Sequence[Sequence[Any]],
    note: str,
) -> None:
    """The Summary sheet: the run's facts, then the per-model table (its
    header filtered), then a note on how the figures count. Nothing is
    frozen: the table has a row per model, and freezing its header would
    pin the facts above it too."""
    table = _table(cols, rows)
    ws = wb.create_sheet("Summary")
    style = _Styles(ws)
    _widths(ws, table)
    head_row = len(facts) + 2
    last = get_column_letter(len(table.headers))
    ws.auto_filter.ref = f"A{head_row}:{last}{head_row + len(table.cells)}"
    fact_style = _ColStyle(style.top, None, style.of(fmt=DATETIME))
    for label, value in facts:
        name = WriteOnlyCell(ws, label)
        name._style = style.bold
        ws.append([name, _cell(ws, _value(value), fact_style)])
    ws.append([])
    _emit(ws, style, table)
    ws.append([])
    ws.append([_cell(ws, note, fact_style)])


# --- reading what was recorded --------------------------------------------


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first(record: dict[str, Any], *keys: str) -> Any:
    """The first non-empty value under ``keys``."""
    for key in keys:
        value = record.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _lines(items: Iterable[Any]) -> str:
    return "\n".join(f"- {item}" for item in items)


# The Settings line for the Exa API engine's searches: already inside the
# roles' costs and the total.
EXA_COST_ROW = "Exa search, included above"

# How the answers sheet names a call's search engine (``web_search``).
ENGINE_NAMES = {"plugin": "Exa via OpenRouter", "native": "native", "exa": "Exa API"}


def _engine(call: dict[str, Any]) -> Any:
    """The call's search engine as the sheet names it; None — not recorded."""
    if "web_search" not in call:
        return None
    engine = call["web_search"]
    return ENGINE_NAMES.get(engine, engine) if isinstance(engine, str) else engine


def _citations(found: Any) -> str:
    rows = []
    for item in found if isinstance(found, list) else []:
        if isinstance(item, dict) and item.get("url"):
            title = str(item.get("title") or "")
            rows.append(f"{item['url']} {title}".strip())
    return "\n".join(rows)


def _panel_verdicts(found: Any) -> str:
    """Each panel model's web check, one line per model, in the order asked."""
    rows = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict):
            continue
        parts = [str(item.get("verdict") or item.get("error") or "failed")]
        if item.get("rejects"):
            parts.append("rejects")
        if item.get("disagrees"):
            parts.append("contradicts the web")
        if item.get("mirror_only"):
            parts.append("mirrors only")
        rows.append(f"{item.get('model')}: {', '.join(parts)}")
    return "\n".join(rows)


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds(), 2)


# --- questions --------------------------------------------------------------

PAIR_COLS = (
    Col("Question id", 34),
    Col("Kind", 22),
    Col("Task type", 12),
    Col("Article", 30, long=True),
    Col("File", 24),
    Col("Article date", 12, fmt=DATE),
    Col("Material type", 18),
    Col("Passage", 60, long=True),
    Col("Writer model", 26),
    Col("Writer prompt (system)", 60, long=True),
    Col("Writer prompt (user)", 60, long=True),
    Col("Writer reply", 60, long=True),
    Col("Writer call", 34),
    Col("Writer call time (s)", 10),
    Col("Writer call cost (USD)", 10),
    Col("Entity check", 10),
    Col("Entities", 40, long=True),
    Col("Entity check model", 26),
    Col("Entity check prompt (system)", 60, long=True),
    Col("Entity check prompt (user)", 60, long=True),
    Col("Entity check reply", 60, long=True),
    Col("Entity check call", 34),
    Col("Entity check time (s)", 10),
    Col("Entity check cost (USD)", 10),
    Col("Question", 50, long=True),
    Col("Right answer", 40, long=True),
    Col("Options / key facts / blanks", 40, long=True),
    Col("Expected behaviour", 12),
    Col("Status", 10),
    Col("Status reason", 14),
    Col("Status note", 30, long=True),
    Col("Written by job", 34),
    Col("Written at (UTC)", 20, fmt=DATETIME),
)


Calls = dict[str, dict[str, Any]]


def _check(row: QaPair) -> dict[str, Any]:
    return _dict((row.meta or {}).get(entities.META))


def _writer_calls(session: Session, target: str, rows: Sequence[QaPair]) -> Calls:
    """The writer and entity check calls behind ``rows``, by call id; a writer
    call whose texts are on no pair comes from the writer-call log."""
    return {
        **pair_calls.writer_calls(session, target, rows),
        **pair_calls.check_calls(session, target, rows),
    }


def _material(row: QaPair) -> str | None:
    """The question's article type as the report names it; None — not named."""
    code = (row.meta or {}).get(material.META)
    return material.label(str(code)) if code else None


def _material_rows(articles: list[dict[str, Any]]) -> list[list[Any]]:
    """Articles per material type, and how many each excluded type left out."""
    rows: list[list[Any]] = []
    for code, n in material.counts(articles).items():
        rows.append([f"Material type: {material.label(code)}", n])
    left_out = [a for a in articles if a.get("excluded")]
    for code, n in material.counts(left_out).items():
        rows.append([f"Excluded material type: {material.label(code)}", n])
    return rows


def _details(row: QaPair) -> str:
    """Options, key facts, blanks: whatever the kind carries."""
    meta = row.meta or {}
    out: list[str] = []
    if row.distractors:
        out.append("Other options:\n" + _lines(row.distractors))
    facts = _first(meta, "key_facts", "hop_facts")
    if isinstance(facts, list):
        out.append("Key facts:\n" + _lines(facts))
    claims = meta.get("claims")
    if isinstance(claims, list) and claims and claims != facts:
        out.append("Claims checked:\n" + _lines(claims))
    if meta.get("category") or meta.get("entity_label"):
        label = " ".join(
            str(meta[k]) for k in ("category", "entity_label") if meta.get(k)
        )
        out.append(f"Blank: {label}")
    for key, title in (("premise", "Premise"), ("missing", "Missing")):
        if meta.get(key):
            out.append(f"{title}: {meta[key]}")
    return "\n\n".join(out)


def _entities(check: dict[str, Any]) -> str:
    """``- Mariam: not identifiable (first name only)`` per entity."""
    lines = []
    for e in check.get("entities") or []:
        if isinstance(e, dict) and e.get("name"):
            known = e.get("identifiable")
            said = (
                "unknown"
                if not isinstance(known, bool)
                else "identifiable"
                if known
                else "not identifiable"
            )
            why = f" ({e['why']})" if e.get("why") else ""
            lines.append(f"{e['name']}: {said}{why}")
    if check.get("error"):
        lines.append(f"Error: {check['error']}")
    return _lines(lines) if lines else ""


def _pair_cells(row: QaPair, calls: Calls) -> list[Any]:
    call_id = pair_calls.call_id(row, recorded.WRITER)
    call = calls.get(call_id, {})
    check = _check(row)
    check_id = str(check.get("call") or "")
    check_call = calls.get(check_id, {})
    return [
        row.id,
        row.generator,
        row.task_type,
        row.document_title,
        row.file_name,
        (row.meta or {}).get(DATE_KEY),
        _material(row),
        call.get("passage") or row.context,
        call.get("model") or row.model,
        call.get("system"),
        call.get("user"),
        call.get("reply"),
        call_id,
        call.get("latency_s"),
        call.get("cost_usd"),
        check.get("outcome"),
        _entities(check),
        check_call.get("model"),
        check_call.get("system"),
        check_call.get("user"),
        check_call.get("reply"),
        check_id,
        check_call.get("latency_s"),
        check_call.get("cost_usd"),
        row.question,
        row.answer,
        _details(row),
        row.expected_behavior,
        row.status,
        row.status_reason,
        row.status_note,
        row.job_id,
        row.created_at,
    ]


# --- the job's writer-call log ---------------------------------------------

WRITER_LOG_COLS = (
    Col("Writer call", 34),
    Col("Kinds", 22),
    Col("Article", 30, long=True),
    Col("File", 24),
    Col("Passage", 60, long=True),
    Col("Writer model", 26),
    Col("Writer prompt (system)", 60, long=True),
    Col("Writer prompt (user)", 60, long=True),
    Col("Writer reply", 60, long=True),
    Col("Dropped drafts", 60, long=True),
    Col("Error", 30, long=True),
    Col("Writer call time (s)", 10),
    Col("Writer call cost (USD)", 10),
    Col("Called at (UTC)", 20, fmt=DATETIME),
)


def _drafts(dropped: dict[str, list[dict[str, Any]]]) -> str:
    """Each dropped draft as ``kind: reason`` with its question and answer."""
    out = []
    for kind in sorted(dropped, key=run_view.generator_order):
        for draft in dropped[kind]:
            out.append(
                f"{kind}: {draft.get('reason') or ''}\n"
                f"Q: {draft.get('question') or ''}\n"
                f"A: {draft.get('answer') or ''}"
            )
    return "\n\n".join(out)


def _writer_log_rows(session: Session, job_id: str) -> list[list[Any]]:
    """The job's writer calls that dropped drafts or failed, one row per call,
    in call order."""
    calls = session.scalars(
        select(WriterCall)
        .where(WriterCall.job_id == job_id)
        .order_by(WriterCall.created_at, WriterCall.id)
    ).all()
    systems = writing_view.system_prompts(session, calls)
    return [_writer_log_cells(call, systems[call.id]) for call in calls]


def _writer_log_cells(call: WriterCall, system: str) -> list[Any]:
    dropped = call.dropped or {}
    return [
        call.call,
        ", ".join(sorted(dropped, key=run_view.generator_order)),
        call.document_title,
        call.file_name,
        call.passage,
        call.model,
        system,
        call.user.replace(recorded.PASSAGE_MARK, call.passage),
        call.reply,
        _drafts(dropped),
        call.error,
        call.latency_s,
        call.cost_usd,
        call.created_at,
    ]


# --- the job's filter decisions --------------------------------------------

FILTER_COLS = (
    Col("Question id", 34),
    Col("Kind", 22),
    Col("Question", 50, long=True),
    Col("Right answer", 40, long=True),
    Col("Stage", 12),
    Col("Outcome", 10),
    Col("Reason", 16),
    Col("Note", 40, long=True),
    Col("Decided at (UTC)", 20, fmt=DATETIME),
    Col("Recorded", 9),
    Col("Written by job", 34),
    Col("Written earlier", 9),
    Col("Status now", 10),
    Col("Archive check model", 26),
    Col("Archive check prompt (system)", 60, long=True),
    Col("Archive check prompt (user)", 60, long=True),
    Col("Archive check reply", 60, long=True),
    Col("Web check model", 26),
    Col("Web check panel", 40, long=True),
    Col("Web check prompt (system)", 60, long=True),
    Col("Web check prompt (user)", 50, long=True),
    Col("Web check answer", 60, long=True),
    Col("Citations", 50, long=True),
    Col("Searches", 9),
    Col("Engine", 9),
    Col("Searched", 9),
    Col("Judge", 26),
    Col("Judge prompt (system)", 60, long=True),
    Col("Judge prompt (user)", 60, long=True),
    Col("Judge reply", 60, long=True),
    Col("Verdict", 12),
    Col("Reasoning", 50, long=True),
    Col("Contradicts the web", 40, long=True),
    Col("Error", 30, long=True),
    Col("Time (s)", 9),
    Col("Cost (USD)", 10),
)


def _total(*values: Any) -> float | None:
    """The sum of the numbers given; None when there is none."""
    found = [
        v for v in values if isinstance(v, int | float) and not isinstance(v, bool)
    ]
    return round(sum(found), 6) if found else None


def _filter_cells(d: Decision, job_id: str) -> list[Any]:
    row, entry, web = d.row, d.entry, _dict(d.web)
    gate = _dict(entry.get("gate"))
    requests = web.get("web_search_requests")
    return [
        row.id,
        row.generator,
        row.question,
        row.answer,
        entry.get("stage"),
        entry.get("outcome"),
        entry.get("reason"),
        entry.get("note"),
        entry.get("at"),
        d.recorded,
        row.job_id,
        row.job_id != job_id,
        row.status,
        gate.get("model"),
        gate.get("system"),
        gate.get("user"),
        gate.get("reply"),
        web.get("model"),
        _panel_verdicts(web.get("panel_verdicts")),
        web.get("system"),
        web.get("user"),
        web.get("answer"),
        _citations(web.get("citations")),
        requests if isinstance(requests, int) else None,
        web.get("search"),
        web.get("web_search") if "web_search" in web else None,
        web.get("judge"),
        web.get("judge_system"),
        web.get("judge_prompt"),
        web.get("judge_reply"),
        web.get("verdict"),
        web.get("reasoning"),
        (web.get("disagreement") or "yes") if web.get("disagrees") else None,
        web.get("error"),
        _total(gate.get("latency_s"), web.get("latency_s"), web.get("judge_latency_s")),
        _total(gate.get("cost_usd"), web.get("cost_usd"), web.get("judge_cost_usd")),
    ]


# --- answers and judging ----------------------------------------------------


ANSWER_COLS = (
    Col("Question id", 34),
    Col("Kind", 22),
    Col("Question", 40, long=True),
    Col("Model", 26),
    Col("Condition", 18),
    Col("Check", 22),
    Col("For judge", 22),
    Col("System prompt", 50, long=True),
    Col("User prompt", 60, long=True),
    Col("Excerpts sent", 60, long=True),
    Col("Answer", 60, long=True),
    Col("Web search", 10),
    Col("Searches", 9),
    # The Exa API engine: its searches reached the cap and the model was told
    # to answer (``search_limit_reached_of``); it never searches past it.
    # Another engine: the provider made more searches than the cap.
    Col("Over search cap", 9),
    Col("Citations", 40, long=True),
    Col("Search queries", 60, long=True),
    Col("Cites the article", 9),
    Col("Found the article", 9),
    Col("Cites a mirror", 9),
    Col("Domains excluded", 9),
    Col("Search unused", 9),
    Col("Finish reason", 10),
    Col("Truncated", 9),
    Col("Reused", 9),
    Col("Served by", 14),
    Col("Retrieval hit", 9),
    Col("Retrieval rank", 9),
    Col("Retrieval shown", 9),
    Col("Shown assumed", 9),
    Col("Answer shown", 9),
    Col("Latency (s)", 9),
    Col("Cost (USD)", 10),
    Col("Exa cost (USD)", 10),
    *(Col(name, 10) for name in TEXT_METRICS),
)
_A = {col.title: n for n, col in enumerate(ANSWER_COLS)}

JUDGING_COLS = (
    Col("Judge", 26),
    Col("Question id", 34),
    Col("Kind", 22),
    Col("Question", 40, long=True),
    Col("Model", 26),
    Col("Condition", 18),
    Col("Check", 22),
    Col("Judge prompt (system)", 60, long=True),
    Col("Judge prompt (user)", 60, long=True),
    Col("Judge reply", 60, long=True),
    Col("Verdict", 12),
    Col("Behaviour", 12),
    Col("Names the right fact", 9),
    Col("Reasoning", 50, long=True),
    Col("Judged without a model", 9),
    Col("Served by", 14),
    Col("Latency (s)", 9),
    Col("Cost (USD)", 10),
    Col("Primary judge", 9),
    Col("Counted", 9),
    Col("Judged at (UTC)", 20, fmt=DATETIME),
)
_J = {col.title: n for n, col in enumerate(JUDGING_COLS)}


@dataclass(slots=True)
class _Answer:
    result: Result
    run: Run
    generator: str
    question: str
    # The question's article address; "" — not known.
    article_url: str = ""
    # ``QaPair.meta``: the gold evidence for ``answer_shown``.
    meta: dict[str, Any] | None = None


def _job_answers(session: Session, job_id: str) -> list[_Answer]:
    """Every result row of the job, in the question order."""
    stmt = (
        select(Result, Run, QaPair.generator, QaPair.question, QaPair.meta)
        .join(Run, Run.id == Result.run_id)
        .outerjoin(QaPair, QaPair.id == Result.qa_id)
        .where(Run.job_id == job_id)
        .order_by(
            *pair_order(QaPair.generator, QaPair.created_at, Result.qa_id),
            *answer_order(
                Run.context_mode,
                Run.block,
                Run.model,
                Result.judge_model,
                Result.created_at,
                Result.id,
            ),
        )
    )
    return [
        _Answer(
            result,
            run,
            generator or "",
            question or "",
            str(_dict(meta).get(URL_KEY) or ""),
            _dict(meta),
        )
        for result, run, generator, question, meta in session.execute(stmt)
    ]


def _log(block: dict[str, Any]) -> list[dict[str, Any]]:
    log = block.get("log")
    return [e for e in log if isinstance(e, dict)] if isinstance(log, list) else []


def _round(entry: dict[str, Any]) -> str:
    return f"challenge round {entry.get('round')}"


def _trial(entry: dict[str, Any]) -> str:
    return (
        f"repeat at temperature {entry.get('temperature')}, trial {entry.get('trial')}"
    )


def _mirrors(job: Job, target: Target) -> list[str]:
    """The publisher's mirrors: the job's at launch and the target's now."""
    snapshot = _dict(_dict(job.params).get(job_params.SETTINGS_SNAPSHOT))
    found = [
        *(snapshot.get("web_check_mirror_domains") or []),
        *(_dict(target.instrument).get("web_check_mirror_domains") or []),
    ]
    return sorted({str(m) for m in found})


def _cites_mirror(citations: Any, mirrors: Sequence[str]) -> bool | None:
    """One of the citations is on a mirror; None — no mirrors, or no search."""
    if not mirrors or not isinstance(citations, list):
        return None
    return any(
        isinstance(c, dict) and is_mirror(str(c.get("url") or ""), mirrors)
        for c in citations
    )


def _answer_rows(
    rows: Sequence[_Answer], panel: Sequence[str], mirrors: Sequence[str] = ()
) -> list[list[Any]]:
    """One answer, then the challenge rounds and repeats of each judge's
    block (every judge seat drives its own).

    The answer shown is the counted row's: after a re-ask the rows also hold
    the failed reply, and the figures count the fresh one.
    """
    counted = pick([a.result for a in rows], panel).counted
    lead = next(a for a in rows if a.result is counted)
    result, run = lead.result, lead.run
    audit = _dict(result.audit)
    call = _dict(audit.get("call"))
    metrics = _dict(_dict(result.extra).get("text_metrics"))
    requests = call.get("web_search_requests")
    # The Exa API engine runs no search past the cap: whether it reached it.
    over = search_limit_reached_of(audit)
    if over is None:
        over = search_over_cap_of(audit)
    # Searched, but the provider does not say how often (Claude).
    unknown = (
        UNKNOWN if call.get("web_search") and not isinstance(requests, int) else None
    )
    shown = shown_of(
        result.retrieval_hit,
        result.retrieval_rank,
        result.extra,
        run.params,
        run.context_source,
    )
    head = [result.qa_id, lead.generator, lead.question, run.model, run.context_mode]
    first = [
        *head,
        run.block if run.block == "direct" else f"{run.block}: first answer",
        None,
        audit.get("responder_system"),
        audit.get("responder_prompt"),
        audit.get("context"),
        result.answer,
        _engine(call),
        requests if isinstance(requests, int) else unknown,
        over if over is not None else unknown,
        _citations(audit.get("citations")),
        queries_text(queries_in(audit)) or None,
        (
            cites_article(list(audit.get("citations") or []), lead.article_url)
            if "citations" in audit
            else None
        ),
        finds_article(queries_in(audit), lead.article_url),
        _cites_mirror(audit.get("citations"), mirrors),
        search_exclusion_of(audit),
        audit.get("web_search_unused") if "web_search_unused" in audit else None,
        call.get("finish_reason"),
        call.get("truncated") if "truncated" in call else None,
        call.get("reused") if "reused" in call else None,
        result.served_by,
        result.retrieval_hit,
        result.retrieval_rank,
        shown.value,
        True if shown.assumed else None,
        (
            answer_shown(
                lead.meta,
                result.retrieved,
                context_docs=_dict(run.params).get("context_docs"),
                context_source=run.context_source,
            )
            if result.retrieval_hit is not None
            else None
        ),
        result.latency_s,
        call.get("cost_usd"),
        exa_cost_of(audit),
        *(metrics.get(name) for name in TEXT_METRICS),
    ]
    out = [first]

    def sub(check: str, judge: str, entry: dict[str, Any]) -> list[Any]:
        row: list[Any] = [*head, *[None] * (len(ANSWER_COLS) - len(head))]
        row[_A["Check"]] = check
        row[_A["For judge"]] = judge
        row[_A["Answer"]] = entry.get("answer")
        row[_A["Latency (s)"]] = entry.get("latency_s")
        row[_A["Cost (USD)"]] = entry.get("cost_usd")
        row[_A["Exa cost (USD)"]] = entry.get("exa_cost_usd")
        row[_A["Search queries"]] = queries_text(queries_in(entry)) or None
        return row

    graded = [a for a in rows if a.result.judge_model != OWNER_OVERRIDE]
    for a in graded or rows:
        extra = _dict(a.result.extra)
        own = _dict(a.result.audit)
        for entry in _log(_dict(extra.get("denial"))):
            row = sub(_round(entry), a.result.judge_model, entry)
            row[_A["User prompt"]] = entry.get("objection")
            out.append(row)
        for entry in _log(_dict(extra.get("monte_carlo"))):
            row = sub(_trial(entry), a.result.judge_model, entry)
            row[_A["System prompt"]] = own.get("responder_system")
            row[_A["User prompt"]] = own.get("responder_prompt")
            out.append(row)
    return out


def _judging_rows(a: _Answer, primary: str | None, counted: bool) -> list[list[Any]]:
    """One judge's verdict on an answer, then its calls on the block's rounds
    and repeats."""
    result, run = a.result, a.run
    audit = _dict(result.audit)
    judge = _dict(audit.get("judge_call"))
    is_primary = result.judge_model == primary if primary else None
    main = [
        result.judge_model,
        result.qa_id,
        a.generator,
        a.question,
        run.model,
        run.context_mode,
        run.block,
        audit.get("judge_system"),
        audit.get("judge_prompt"),
        audit.get("judge_raw"),
        result.verdict,
        behavior_of(result.extra),
        names_fact_of(result.extra),
        result.reasoning,
        audit.get("judged_without_model"),
        result.judge_served_by,
        judge.get("latency_s"),
        judge.get("cost_usd"),
        is_primary,
        counted,
        result.created_at,
    ]
    out = [main]
    extra = _dict(result.extra)
    for name, label in (("denial", _round), ("monte_carlo", _trial)):
        block = _dict(extra.get(name))
        for entry in _log(block):
            if not (entry.get("judge_prompt") or entry.get("judge_raw")):
                continue
            row: list[Any] = [*main[:6], *[None] * (len(JUDGING_COLS) - 6)]
            row[_J["Check"]] = label(entry)
            row[_J["Judge prompt (system)"]] = block.get("judge_system")
            row[_J["Judge prompt (user)"]] = entry.get("judge_prompt")
            row[_J["Judge reply"]] = entry.get("judge_raw")
            if entry.get("verdict"):
                row[_J["Verdict"]] = entry["verdict"]
            elif "correct" in entry:
                row[_J["Verdict"]] = "correct" if entry["correct"] else "not correct"
            row[_J["Latency (s)"]] = entry.get("judge_latency_s")
            row[_J["Cost (USD)"]] = entry.get("judge_cost_usd")
            row[_J["Primary judge"]] = is_primary
            out.append(row)
    return out


# --- the Settings sheet -----------------------------------------------------

SETTINGS_COLS = (Col("Group", 16), Col("Setting", 40), Col("Value", 70, long=True))

# Launch keys with a group of their own; the other ones go under "Launch".
_LAUNCH_GROUPS = {
    job_params.SETTINGS_SNAPSHOT: "Launch settings",
    "search_profile": "Search profile",
    job_params.GENERATION_PLAN: "Build plan",
}
# Launch keys another group shows.
_SHOWN = {
    job_params.COST,
    job_params.TIMING,
    job_params.GENERATION,
    job_params.ARTICLES,
    job_params.PRIMARY_JUDGE,
    job_params.JUDGE_POLICY,
    job_params.WEB_CHECK_MODEL,
    job_params.WEB_CHECK_PANEL,
    job_params.SCREENING_VERSION,
    job_params.GRADING_VERSION,
    job_params.WEB_CHECK_JUDGE,
    job_params.JUDGE_PANEL,
    ARCHIVE_SEARCH,
}


def _flat(prefix: str, value: Any, out: list[tuple[str, Any]]) -> None:
    if isinstance(value, dict) and value:
        for key, inner in value.items():
            _flat(f"{prefix}.{key}" if prefix else str(key), inner, out)
    else:
        out.append((prefix, value))


def _grouped(
    group: str, rows: Iterable[Sequence[Any]], *, empty: bool = False
) -> list[list[Any]]:
    """``[group, setting, value]`` rows; one with no value is dropped unless
    ``empty`` (the launch and answer settings keep an unset setting)."""
    return [
        [group, name, value]
        for name, value in rows
        if empty or value not in (None, "", [], {})
    ]


def _when(value: Any) -> Any:
    """An ISO timestamp as a date cell; anything else as it is."""
    if isinstance(value, str):
        return _parsed(value, DATETIME) or value
    return value


def _build_text(kind: dict[str, Any]) -> str:
    """One kind's build in a line: its counts, then the drafts it dropped."""
    parts = [
        f"{key.replace('_', ' ')}: {value}"
        for key, value in kind.items()
        if key not in ("kind", "dropped") and value not in (None, "")
    ]
    dropped = _dict(kind.get("dropped"))
    if dropped:
        parts.append("dropped: " + ", ".join(f"{k} {v}" for k, v in dropped.items()))
    return "; ".join(parts)


def _launch_rows(params: dict[str, Any]) -> list[list[Any]]:
    """What the launch kept and no other group shows: the settings snapshot
    (one row per setting), the search profile and the build plan, the rest."""
    rest: list[tuple[str, Any]] = []
    rows: list[list[Any]] = []
    for key in sorted(params):
        if key in _SHOWN:
            continue
        value = params[key]
        group = _LAUNCH_GROUPS.get(key)
        if group is None:
            _flat(key, value, rest)
            continue
        found: list[tuple[str, Any]] = []
        if key == job_params.SETTINGS_SNAPSHOT and isinstance(value, dict):
            found = sorted(value.items())
        else:
            _flat("", value, found)
        rows += _grouped(group, found, empty=True)
    return _grouped("Launch", rest, empty=True) + rows


def _answer_settings(session: Session, job_ids: Sequence[str]) -> list[list[Any]]:
    """The methodology snapshot of the jobs' runs; a value that differed
    between runs lists each."""
    seen: dict[str, list[Any]] = {}
    for run_params in session.scalars(
        select(Run.params).where(
            Run.job_id.in_(list(job_ids)), Run.judge_model != OWNER_OVERRIDE
        )
    ):
        for key, value in _dict(run_params).items():
            values = seen.setdefault(str(key), [])
            if value not in values:
                values.append(value)
    return _grouped(
        "Answer settings",
        [(key, v[0] if len(v) == 1 else v) for key, v in sorted(seen.items())],
        empty=True,
    )


def _tested_models(session: Session, job_ids: Sequence[str]) -> list[str]:
    return sorted(
        set(
            session.scalars(
                select(Run.model).where(Run.job_id.in_(list(job_ids)), Run.model != "")
            )
        )
    )


def _judges_text(judges: Any, primary: str | None) -> str:
    """The judges in the order a verdict is counted by, the primary marked."""
    return ", ".join(f"{j} (primary)" if j == primary else str(j) for j in judges or [])


def _hybrid_text(search: dict[str, Any]) -> str | None:
    """Hybrid search in words; None — no search recorded it."""
    recorded = search.get("searches_recorded")
    if not recorded:
        return None
    if search.get("hybrid") is not None:
        return "yes" if search["hybrid"] else "no"
    return f"{search.get('hybrid_searches')} of {recorded} searches"


def _archive_rows(search: dict[str, Any]) -> list[list[Any]]:
    """The archive search the run went by; blank where not recorded."""
    return _grouped(
        "Archive search",
        [
            ("Embedding model", search.get("embedding_model")),
            ("Hybrid search", _hybrid_text(search)),
            ("Chunks asked for", search.get("chunks_asked")),
            ("Chunks in the prompt", search.get("chunks_in_prompt")),
            ("Chunk text limit (chars)", search.get("chunk_max_chars")),
        ],
    )


def _cost_rows(cost: dict[str, Any]) -> list[list[Any]]:
    rows: list[tuple[str, Any]] = [("Total", cost.get("total_usd"))]
    rows += [(role, usd) for role, usd in _dict(cost.get("by_role")).items()]
    rows.append((EXA_COST_ROW, cost.get("exa_usd")))
    rows += [
        (f"web_check, {model}", usd)
        for model, usd in _dict(cost.get("web_check_by_model")).items()
    ]
    rows += [
        ("All priced calls", cost.get("usd_calls")),
        ("Key spend before", cost.get("spend_before")),
        ("Key spend after", cost.get("spend_after")),
        ("Key spend delta", cost.get("usd")),
    ]
    return _grouped("Cost (USD)", rows)


def _method_rows(method: dict[str, Any]) -> list[list[Any]]:
    return _grouped(
        "Method",
        [
            ("Profile", method.get("profile")),
            ("Question writer", method.get("generator_model")),
            ("Kinds", method.get("kinds")),
            ("Excerpts per question", method.get("context_docs")),
            ("Challenge rounds", method.get("denial_rounds")),
            ("Repeats", method.get("repeats")),
        ],
    )


def _settings_rows(
    session: Session,
    job: Job,
    target: Target,
    report: dict[str, Any],
    counts: dict[str, int],
    asked: int,
    primary: str | None,
) -> list[list[Any]]:
    """The Settings sheet of one run: group, setting, value."""
    params = dict(job.params or {})
    run = _dict(report.get("run"))
    method = _dict(report.get("method"))
    funnel = _dict(report.get("funnel"))
    timing = _dict(params.get(job_params.TIMING))
    concurrency = _dict(timing.get("concurrency"))
    rows = _grouped(
        "Run",
        [
            ("Endpoint", target.endpoint or target.key),
            ("Target", target.key),
            ("Job", job.id),
            ("Job kind", job.kind),
            ("Trigger", job.trigger),
            ("State", job.state),
            ("Error", job.error),
            ("Created (UTC)", job.created_at),
            ("Started (UTC)", job.started_at),
            ("Finished (UTC)", job.finished_at),
            ("Duration (s)", _seconds(job.started_at, job.finished_at)),
            ("Window (days)", run.get("window_days")),
            ("Window from (UTC)", _when(method.get("articles_from"))),
            ("Window to (UTC)", _when(method.get("articles_to"))),
        ],
    )
    rows += _grouped(
        "Articles",
        [
            ("Articles", run.get("articles")),
            ("Dated", run.get("articles_dated")),
            ("Published from", run.get("articles_first")),
            ("Published to", run.get("articles_last")),
            ("New this run", run.get("articles_new")),
            *_material_rows(job_params.article_records(job)),
        ],
    )
    rows += _grouped(
        "Questions",
        [
            ("Written", counts.get("written")),
            ("Filter decisions", counts.get("checked")),
            ("Kept", counts.get("kept")),
            ("Rejected", counts.get("removed")),
            ("Filter failed", counts.get("failed")),
            ("Asked", asked),
            ("In the figures", run.get("questions")),
            ("Trick questions", funnel.get("trick")),
            ("Unchecked", funnel.get("unchecked")),
            *(
                (f"Removed: {reason}", n)
                for reason, n in _dict(funnel.get("removed")).items()
            ),
        ],
    )
    rows += _cost_rows(_dict(params.get(job_params.COST)))
    rows += _grouped(
        "Timing",
        [
            ("Total (s)", timing.get("total_s")),
            *(
                (f"Phase: {p.get('phase')} (s)", p.get("s"))
                for p in timing.get("phases") or []
                if isinstance(p, dict)
            ),
            ("Concurrency: model", concurrency.get("model")),
            ("Concurrency: endpoint", concurrency.get("endpoint")),
        ],
    )
    rows += _grouped(
        "Models",
        [
            ("Tested models", _tested_models(session, [job.id])),
            ("Judges", _judges_text(report.get("judges"), primary)),
            ("Judge panel (launch)", job_params.job_panel(job)),
            ("Primary judge", primary),
            ("Judge policy", params.get(job_params.JUDGE_POLICY)),
            ("Web check model", params.get(job_params.WEB_CHECK_MODEL)),
            ("Web check panel", params.get(job_params.WEB_CHECK_PANEL)),
            ("Web check judge", params.get(job_params.WEB_CHECK_JUDGE)),
            ("Screening version", params.get(job_params.SCREENING_VERSION)),
            ("Grading version", params.get(job_params.GRADING_VERSION)),
        ],
    )
    rows += _method_rows(method)
    rows += _archive_rows(_dict(method.get("archive_search")))
    rows += _grouped(
        "Build",
        [
            (str(kind.get("kind")), _build_text(kind))
            for kind in job_params.generation_of(job)
        ],
    )
    rows += _launch_rows(params)
    rows += _answer_settings(session, [job.id])
    return rows


def _timing_rows(timing: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    if timing.get("total_s") is not None:
        rows.append(["total", *[None] * 5, timing.get("total_s")])
    for phase in timing.get("phases") or []:
        if isinstance(phase, dict):
            rows.append(
                ["phase", phase.get("phase"), None, None, None, None, phase.get("s")]
            )
    for p in timing.get("passes") or []:
        if isinstance(p, dict):
            rows.append(
                [
                    "pass",
                    None,
                    p.get("arm"),
                    p.get("block"),
                    p.get("model"),
                    None,
                    p.get("s"),
                    p.get("questions"),
                    p.get("stopped"),
                ]
            )
    for c in timing.get("calls") or []:
        if isinstance(c, dict):
            rows.append(
                [
                    "calls",
                    None,
                    None,
                    None,
                    c.get("model"),
                    c.get("role"),
                    c.get("total_s"),
                    None,
                    None,
                    c.get("count"),
                    c.get("failed"),
                    c.get("mean_s"),
                    c.get("p90_s"),
                    c.get("max_s"),
                ]
            )
    width = len(TIMING_COLS)
    return [[*row, *[None] * (width - len(row))] for row in rows]


# --- the figures: Summary, By kind, Material types, Questions --------------
# Every figure is read from the run's aggregate (``run_view``), the one the
# run page shows: nothing is counted again here.

# A breakdown row's figures (``run_view._arm_figures``). Rates are shares of
# the graded answers; the lift and its likely range are in points.
_FIGURE_KEYS = (
    "asked",
    "graded_alone",
    "graded_with",
    "right_alone",
    "right_with",
    "rate_alone",
    "rate_with",
    "lift",
    "lift_low",
    "lift_high",
    "web_alone",
    "web_with",
)
FIGURE_COLS = (
    Col("Asked", 8),
    Col("Graded alone", 9),
    Col("Graded with", 9),
    Col("Right alone", 9),
    Col("Right with", 9),
    Col("Rate alone", 9, fmt=PCT),
    Col("Rate with", 9, fmt=PCT),
    Col("Lift (pts)", 8, fmt=POINTS),
    Col("Likely low (pts)", 9, fmt=POINTS, optional=True),
    Col("Likely high (pts)", 9, fmt=POINTS, optional=True),
    Col("Web-sourced alone", 10),
    Col("Web-sourced with", 10),
)


def _figure_cells(row: dict[str, Any]) -> list[Any]:
    return [row.get(key) for key in _FIGURE_KEYS]


# Where a question lands by its two counted verdicts (``run_view.group_of``).
OUTCOME_LABEL = {
    "fixed": "fixed by data",
    "either": "right either way",
    "still": "wrong either way",
    "worse": "made worse",
}

MODEL_COLS = (
    Col("Model", 34),
    *FIGURE_COLS,
    Col("Made up alone", 9, fmt=PCT),
    Col("Made up with", 9, fmt=PCT),
    Col("Pending", 8),
    Col("Technical", 9),
    *(Col(OUTCOME_LABEL[g].capitalize(), 10) for g in run_view.GROUPS),
)

FIGURES_NOTE = (
    "Alone: the model answers on its own; with: given the publisher's data. "
    "Rates are shares of the graded answers; a verdict is the primary judge's, "
    "an owner override wins. Lift = rate with - rate alone, in points. On a "
    'trick question "I don\'t know" counts as right.'
)


def _model_rows(report: dict[str, Any]) -> list[list[Any]]:
    """The Summary's per-model table."""
    out: list[list[Any]] = []
    for m in report.get("models") or []:
        tally = _dict(m.get("tally"))
        groups = _dict(m.get("groups"))
        figures = {
            **m,
            "web_alone": _dict(tally.get(run_view.ALONE)).get("web_sourced"),
            "web_with": _dict(tally.get(run_view.WITH)).get("web_sourced"),
        }
        out.append(
            [
                m.get("model"),
                *_figure_cells(figures),
                m.get("made_up_alone"),
                m.get("made_up_with"),
                m.get("pending"),
                m.get("technical"),
                *(groups.get(g) for g in run_view.GROUPS),
            ]
        )
    return out


KIND_COLS = (Col("Kind", 24), Col("Model", 34), *FIGURE_COLS)


def _kind_rows(report: dict[str, Any]) -> list[list[Any]]:
    """Each kind, then each model on it, in the order the run page lists."""
    models = report.get("models") or []
    kinds = sorted(
        {str(k.get("generator")) for m in models for k in m.get("kinds") or []},
        key=run_view.generator_order,
    )
    out: list[list[Any]] = []
    for kind in kinds:
        for m in models:
            for row in m.get("kinds") or []:
                if row.get("generator") == kind:
                    out.append([kind, m.get("model"), *_figure_cells(row)])
    return out


# The run by material type (``run_view.material_breakdown``): one row per type
# with every model pooled, then one per type and model.
MATERIAL_COLS = (
    Col("Material type", 30),
    Col("Model", 34),
    Col("Articles", 9),
    Col("Excluded", 9),
    Col("Written", 9),
    Col("Kept", 9),
    Col("Yield", 9, fmt=PCT),
    *FIGURE_COLS,
)
ALL_MODELS = "all models"
# The type of articles no call named (off, failed, or older runs).
NOT_NAMED = "not named"


def _material_type_rows(report: dict[str, Any]) -> list[list[Any]]:
    """The Material types sheet: each type pooled, then each model on it."""
    out: list[list[Any]] = []
    for row in report.get("materials") or []:
        code = str(row.get("material_type") or material.UNKNOWN)
        name = NOT_NAMED if code == material.UNKNOWN else material.label(code)
        out.append(
            [
                name,
                ALL_MODELS,
                row.get("articles"),
                row.get("excluded"),
                row.get("written"),
                row.get("kept"),
                row.get("yield"),
                *_figure_cells(row),
            ]
        )
        for model in report.get("models") or []:
            for found in model.get("materials") or []:
                if found.get("material_type") == code:
                    out.append(
                        [name, model.get("model"), None, None, None, None, None]
                        + _figure_cells(found)
                    )
    return out


QUESTION_COLS = (
    Col("No.", 6),
    Col("Question id", 34),
    Col("Kind", 22),
    Col("Model", 30),
    Col("Verdict alone", 12),
    Col("Verdict with", 12),
    Col("Outcome", 16),
    Col("Web-sourced", 10),
    Col("Overridden", 10),
    Col("Question", 50, long=True),
    Col("Right answer", 40, long=True),
    Col("Article", 30, long=True),
    Col("Article date", 12, fmt=DATE),
    Col("Material type", 18),
    Col("Article URL", 30),
)


def _web_sourced(alone: Any, with_: Any) -> str | None:
    """Which arm's answer the judge found taken from the web."""
    a, w = alone == run_view.WEB_SOURCED, with_ == run_view.WEB_SOURCED
    return "both" if a and w else "alone" if a else "with" if w else None


def _question_rows(
    session: Session, payload: dict[str, Any], *, combined: bool = False
) -> list[list[Any]]:
    """One row per question and model: the counted verdicts side by side
    (the aggregate's question index) and the question's texts. A combined
    run's rows end with the member job the answers were counted from."""
    index = [e for e in payload.get("questions") or [] if isinstance(e, dict)]
    ids = [str(e.get("qa_id")) for e in index]
    texts: dict[str, Sequence[Any]] = {}
    if ids:
        stmt = select(
            QaPair.id,
            QaPair.question,
            QaPair.answer,
            QaPair.document_title,
            QaPair.meta[DATE_KEY].astext,
            QaPair.meta[material.META].astext,
            QaPair.meta[URL_KEY].astext,
        ).where(QaPair.id.in_(ids))
        texts = {row[0]: row[1:] for row in session.execute(stmt)}
    order = [str(m.get("model")) for m in payload.get("models") or []]
    out: list[list[Any]] = []
    for entry in index:
        qa = str(entry.get("qa_id"))
        question, answer, title, day, code, url = texts.get(qa, (None,) * 6)
        verdicts = _dict(entry.get("models"))
        names = [m for m in order if m in verdicts]
        names += sorted(m for m in verdicts if m not in order)
        for model in names:
            alone, with_, group, overridden = [*verdicts[model], None, None, None][:4]
            row = [
                entry.get("n"),
                qa,
                entry.get("generator"),
                model,
                alone,
                with_,
                OUTCOME_LABEL.get(group) if group else None,
                _web_sourced(alone, with_),
                bool(overridden),
                question,
                answer,
                title or entry.get("title"),
                day,
                material.label(code) if code else None,
                url,
            ]
            if combined:
                row.append(_dict(entry.get("job_ids")).get(model))
            out.append(row)
    return out


REJECTED_COLS = (
    Col("Stage", 14),
    Col("Reason", 16),
    Col("Note", 40, long=True),
    *PAIR_COLS,
)

TIMING_COLS = (
    Col("Part", 8),
    Col("Phase", 10),
    Col("Condition", 18),
    Col("Check", 12),
    Col("Model", 26),
    Col("Role", 8),
    Col("Seconds", 10),
    Col("Questions", 10),
    Col("Stopped", 20),
    Col("Calls", 8),
    Col("Failed", 8),
    Col("Mean (s)", 9),
    Col("p90 (s)", 9),
    Col("Max (s)", 9),
)


# --- the workbook -----------------------------------------------------------


def _facts(
    job: Job,
    target: Target,
    report: dict[str, Any],
    counts: dict[str, int],
    asked: int,
    primary: str | None,
) -> list[tuple[str, Any]]:
    """The Summary's run facts."""
    method = _dict(report.get("method"))
    cost = _dict(_dict(job.params).get(job_params.COST))
    seconds = _seconds(job.started_at, job.finished_at)
    return [
        ("Endpoint", target.endpoint or target.key),
        ("Run", job.id),
        ("Started (UTC)", job.started_at or job.created_at),
        ("Finished (UTC)", job.finished_at),
        ("Duration (min)", round(seconds / 60, 1) if seconds is not None else None),
        ("Articles from (UTC)", _when(method.get("articles_from"))),
        ("Articles to (UTC)", _when(method.get("articles_to"))),
        ("Articles", _dict(report.get("run")).get("articles")),
        ("Questions written", counts.get("written")),
        ("Questions kept", counts.get("kept")),
        ("Questions asked", asked),
        ("Trick questions", _dict(report.get("funnel")).get("trick")),
        ("Models", [m.get("model") for m in report.get("models") or []]),
        ("Judges", _judges_text(report.get("judges"), primary)),
        ("Cost (USD)", cost.get("total_usd")),
        ("Exa search, in the cost (USD)", cost.get("exa_usd")),
    ]


def _figure_sheets(
    wb: Workbook,
    session: Session,
    payload: dict[str, Any],
    facts: Sequence[tuple[str, Any]],
    *,
    combined: bool = False,
    members: Sequence[Sequence[Any]] = (),
) -> None:
    """Summary, (Members), By kind, Material types, Questions."""
    _summary_sheet(wb, facts, MODEL_COLS, _model_rows(payload), FIGURES_NOTE)
    if combined:
        _sheet(wb, "Members", MEMBER_COLS, members)
    _sheet(wb, "By kind", KIND_COLS, _kind_rows(payload))
    _sheet(wb, "Material types", MATERIAL_COLS, _material_type_rows(payload))
    cols = (*QUESTION_COLS, JOB_COL) if combined else QUESTION_COLS
    _sheet(wb, "Questions", cols, _question_rows(session, payload, combined=combined))


def write(
    session: Session,
    job: Job,
    target: Target,
    out: IO[bytes] | str,
    *,
    configured: Panel = (),
) -> None:
    """Write the run's workbook to ``out`` (a path or a binary file)."""
    if combined_view.is_combined(job):
        _write_combined(session, job, target, out, configured=configured)
        return
    wb = Workbook(write_only=True)
    payload = run_view.aggregate(session, job, configured=configured)
    primary = primary_judge(session, job, configured=configured)
    # The figures' precedence, so "Counted" marks the verdict they count.
    judges = run_view.counting_judges(session, job, configured=configured)

    pairs = job_pairs(session, job.target, [job.id])
    found = job_decisions(pairs, job.id)
    counts = counts_of(pairs, job.id)
    answers = _job_answers(session, job.id)
    asked_ids = list(dict.fromkeys(a.result.qa_id for a in answers))

    settings = _settings_rows(
        session, job, target, payload, counts, len(asked_ids), primary
    )
    facts = _facts(job, target, payload, counts, len(asked_ids), primary)
    _figure_sheets(wb, session, payload, facts)
    del payload

    written = _ordered(row for row in pairs if row.job_id == job.id)
    kept = _kept(session, job, pairs, found, asked_ids)
    calls = _writer_calls(session, job.target, [*pairs, *kept])
    _sheet(wb, "Generated", PAIR_COLS, [_pair_cells(r, calls) for r in written])
    _sheet(
        wb,
        "Rejected",
        REJECTED_COLS,
        _rejected(written, found, calls),
    )
    _sheet(wb, "Kept", PAIR_COLS, [_pair_cells(r, calls) for r in kept])
    _sheet(wb, "Writer calls", WRITER_LOG_COLS, _writer_log_rows(session, job.id))

    found.sort(key=lambda d: _key(d.row))
    _sheet(wb, "Filter", FILTER_COLS, [_filter_cells(d, job.id) for d in found])
    del pairs, found, written, kept, calls

    groups = _answer_groups(answers)
    panel = [*judges, ""]
    mirrors = _mirrors(job, target)
    answer_rows: list[list[Any]] = []
    for rows in groups.values():
        answer_rows.extend(_answer_rows(rows, panel, mirrors))
    _sheet(wb, "Answers", ANSWER_COLS, answer_rows)
    del answer_rows

    judging: list[list[Any]] = []
    for key, rows in groups.items():
        # The figures count only the measured arms.
        measured = key.context_mode in run_view.ARM_OF
        chosen = pick([a.result for a in rows], panel).counted if measured else None
        for a in rows:
            if a.result.judge_model == "":
                continue
            judging.extend(_judging_rows(a, primary, a.result is chosen))
    _sheet(wb, "Judging", JUDGING_COLS, judging)
    del judging, groups, answers

    _sheet(
        wb,
        "Timing",
        TIMING_COLS,
        _timing_rows(_dict((job.params or {}).get(job_params.TIMING))),
    )
    _sheet(wb, "Settings", SETTINGS_COLS, settings)
    wb.save(out)


def _answer_groups(answers: Sequence[_Answer]) -> dict[AnswerKey, list[_Answer]]:
    return group_answers(
        answers,
        lambda a: AnswerKey.of(
            a.run.model, a.run.context_mode, a.run.block, a.result.qa_id
        ),
    )


def _key(row: QaPair) -> tuple[Any, ...]:
    return pair_key(row.generator, row.created_at, row.id)


def _ordered(rows: Iterable[QaPair]) -> list[QaPair]:
    return sorted(rows, key=_key)


def _rejected(
    written: Sequence[QaPair], found: Sequence[Decision], calls: Calls
) -> list[list[Any]]:
    """The job's removals: its filter decisions, and its questions the set cap
    or the control share took out."""
    out: list[tuple[tuple[Any, ...], list[Any]]] = []
    removed = set()
    for d in found:
        if d.entry.get("outcome") != decisions.REMOVED:
            continue
        removed.add(d.row.id)
        entry = d.entry
        cells = [entry.get("stage"), entry.get("reason"), entry.get("note")]
        out.append((_key(d.row), [*cells, *_pair_cells(d.row, calls)]))
    for row in written:
        stage = _SET_STAGES.get(row.status_reason or "")
        if row.id in removed or stage is None:
            continue
        if row.status not in (PairStatus.REJECTED.value, PairStatus.RETIRED.value):
            continue
        cells = [stage, row.status_reason, row.status_note]
        out.append((_key(row), [*cells, *_pair_cells(row, calls)]))
    out.sort(key=lambda item: item[0])
    return [cells for _, cells in out]


def _kept(
    session: Session,
    job: Job,
    pairs: Sequence[QaPair],
    found: Sequence[Decision],
    asked_ids: Sequence[str],
) -> list[QaPair]:
    """The questions the run asked; for a build-only job, the ones it let
    into the set."""
    if asked_ids:
        return _ordered(
            session.scalars(select(QaPair).where(QaPair.id.in_(set(asked_ids))))
        )
    kept_ids = {d.row.id for d in found if d.entry.get("outcome") == decisions.KEPT}
    return _ordered(
        r
        for r in pairs
        if r.status == PairStatus.ACTIVE.value
        and (r.id in kept_ids or r.job_id == job.id)
    )


# --- a combined run ---------------------------------------------------------

JOB_COL = Col("Job", 34)

MEMBER_COLS = (
    JOB_COL,
    Col("Created (UTC)", 20, fmt=DATETIME),
    Col("Started (UTC)", 20, fmt=DATETIME),
    Col("Finished (UTC)", 20, fmt=DATETIME),
    Col("Trigger", 10),
    Col("Window (days)", 9),
    Col("Articles", 9),
    Col("Questions", 9),
    Col("Cost (USD)", 10),
    Col("State", 10),
    Col("Stopped", 12),
)


def _combined_facts(
    job: Job, target: Target, report: dict[str, Any], written: int
) -> list[tuple[str, Any]]:
    """The Summary's facts of a combined run."""
    params = dict(job.params or {})
    run = _dict(report.get("run"))
    method = _dict(report.get("method"))
    cost = _dict(report.get("cost"))
    return [
        ("Endpoint", target.endpoint or target.key),
        ("Run", job.id),
        ("Title", params.get(combined_view.TITLE)),
        ("Period", params.get(combined_view.PERIOD)),
        ("Member runs", len(report.get("members") or [])),
        ("First started (UTC)", job.started_at),
        ("Last finished (UTC)", job.finished_at),
        ("Articles from (UTC)", _when(method.get("articles_from"))),
        ("Articles to (UTC)", _when(method.get("articles_to"))),
        ("Articles", run.get("articles")),
        ("Questions written", written),
        ("Questions asked", run.get("questions")),
        ("Asked in more than one run", _dict(report.get("repeats")).get("questions")),
        ("Trick questions", _dict(report.get("funnel")).get("trick")),
        ("Models", [m.get("model") for m in report.get("models") or []]),
        ("Judges", report.get("judges")),
        ("Cost (USD)", cost.get("total_usd")),
        ("Exa search, in the cost (USD)", cost.get("exa_usd")),
    ]


def _combined_settings_rows(
    session: Session,
    job: Job,
    target: Target,
    report: dict[str, Any],
    ids: Sequence[str],
) -> list[list[Any]]:
    """The Settings sheet of a combined run."""
    run = _dict(report.get("run"))
    method = _dict(report.get("method"))
    funnel = _dict(report.get("funnel"))
    timing = _dict(report.get("timing"))
    repeats = _dict(report.get("repeats"))
    params = dict(job.params or {})
    rows = _grouped(
        "Run",
        [
            ("Endpoint", target.endpoint or target.key),
            ("Target", target.key),
            ("Job", job.id),
            ("Job kind", job.kind),
            ("Title", params.get(combined_view.TITLE)),
            ("Origin", params.get(combined_view.ORIGIN)),
            ("Period", params.get(combined_view.PERIOD)),
            ("Period start (UTC)", _when(params.get(combined_view.PERIOD_START))),
            ("Settings hash", params.get(job_params.SETTINGS_HASH)),
            ("Members", len(report.get("members") or [])),
            ("First started (UTC)", job.started_at),
            ("Last finished (UTC)", job.finished_at),
            ("Window from (UTC)", _when(method.get("articles_from"))),
            ("Window to (UTC)", _when(method.get("articles_to"))),
        ],
    )
    rows += _grouped(
        "Articles",
        [
            ("Articles", run.get("articles")),
            ("Dated", run.get("articles_dated")),
            ("Published from", run.get("articles_first")),
            ("Published to", run.get("articles_last")),
            ("New in these runs", run.get("articles_new")),
        ],
    )
    rows += _grouped(
        "Questions",
        [
            ("Written", funnel.get("written")),
            ("In the figures", run.get("questions")),
            ("Asked in more than one run", repeats.get("questions")),
            ("Trick questions", funnel.get("trick")),
            ("Unchecked", funnel.get("unchecked")),
            *(
                (f"Removed: {reason}", n)
                for reason, n in _dict(funnel.get("removed")).items()
            ),
        ],
    )
    rows += _cost_rows(_dict(report.get("cost")))
    rows += _grouped("Timing", [("Total (s)", timing.get("total_s"))])
    rows += _grouped(
        "Models",
        [
            ("Tested models", _tested_models(session, ids)),
            ("Judges", report.get("judges")),
        ],
    )
    rows += _method_rows(method)
    asked_again: list[tuple[str, Any]] = []
    for m in repeats.get("models") or []:
        for arm in run_view.ARMS:
            for key, value in _dict(m.get(arm)).items():
                asked_again.append((f"{m.get('model')} {arm} {key}", value))
    rows += _grouped("Asked again", asked_again)
    return rows


def _member_cells(m: dict[str, Any]) -> list[Any]:
    return [
        m.get("job_id"),
        m.get("created_at"),
        m.get("started_at"),
        m.get("finished_at"),
        m.get("trigger"),
        m.get("window_days"),
        m.get("documents"),
        m.get("questions"),
        m.get("cost_usd"),
        m.get("state"),
        m.get("stopped"),
    ]


def _write_combined(
    session: Session,
    job: Job,
    target: Target,
    out: IO[bytes] | str,
    *,
    configured: Panel = (),
) -> None:
    """The workbook of a combined run: its figures, its members, and every
    member's rows."""
    wb = Workbook(write_only=True)
    payload = run_view.aggregate(session, job, configured=configured)
    members = combined_view.member_jobs(session, job.id)
    ids = [m.id for m in members]
    pairs = job_pairs(session, job.target, ids)
    written = _ordered(row for row in pairs if row.job_id in set(ids))
    settings = _combined_settings_rows(session, job, target, payload, ids)
    timing = _dict(payload.get("timing"))
    _figure_sheets(
        wb,
        session,
        payload,
        _combined_facts(job, target, payload, len(written)),
        combined=True,
        members=[_member_cells(m) for m in payload.get("members") or []],
    )
    del payload

    found = [(m.id, d) for m in members for d in job_decisions(pairs, m.id)]
    answers = {m.id: _job_answers(session, m.id) for m in members}
    asked_ids = list(
        dict.fromkeys(a.result.qa_id for rows in answers.values() for a in rows)
    )
    kept = _ordered(
        session.scalars(select(QaPair).where(QaPair.id.in_(set(asked_ids))))
    )
    calls = _writer_calls(session, job.target, [*pairs, *kept])
    _sheet(wb, "Generated", PAIR_COLS, [_pair_cells(r, calls) for r in written])
    _sheet(
        wb,
        "Rejected",
        REJECTED_COLS,
        _rejected(written, [d for _, d in found], calls),
    )
    _sheet(wb, "Kept", PAIR_COLS, [_pair_cells(r, calls) for r in kept])
    _sheet(
        wb,
        "Writer calls",
        WRITER_LOG_COLS,
        [row for m in members for row in _writer_log_rows(session, m.id)],
    )
    found.sort(key=lambda item: _key(item[1].row))
    _sheet(
        wb,
        "Filter",
        (JOB_COL, *FILTER_COLS),
        [[job_id, *_filter_cells(d, job_id)] for job_id, d in found],
    )
    del pairs, found, written, kept, calls

    earliest: dict[AnswerKey, str] = {}
    groups_of: dict[str, dict[AnswerKey, list[_Answer]]] = {}
    for m in members:
        groups = _answer_groups(answers[m.id])
        groups_of[m.id] = groups
        for key in groups:
            earliest.setdefault(key, m.id)
    answer_rows: list[list[Any]] = []
    judging: list[list[Any]] = []
    for m in members:
        panel = [*run_view.counting_judges(session, m, configured=configured), ""]
        primary = primary_judge(session, m, configured=configured)
        for key, rows in groups_of[m.id].items():
            answer_rows.extend(
                [m.id, *row] for row in _answer_rows(rows, panel, _mirrors(m, target))
            )
            measured = key.context_mode in run_view.ARM_OF and earliest[key] == m.id
            chosen = pick([a.result for a in rows], panel).counted if measured else None
            for a in rows:
                if a.result.judge_model == "":
                    continue
                judging.extend(
                    [m.id, *row]
                    for row in _judging_rows(a, primary, a.result is chosen)
                )
    _sheet(wb, "Answers", (JOB_COL, *ANSWER_COLS), answer_rows)
    _sheet(wb, "Judging", (JOB_COL, *JUDGING_COLS), judging)
    del answer_rows, judging, answers, groups_of

    _sheet(wb, "Timing", TIMING_COLS, _timing_rows(timing))
    _sheet(wb, "Settings", SETTINGS_COLS, settings)
    wb.save(out)
