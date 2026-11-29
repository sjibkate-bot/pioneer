"""Spreadsheet reader for real-world workbooks.

Operational Excel files rarely start with a clean header in row 1. This module handles, per
sheet (copied from Maestro-SC without its depot templates):

1. Tables anywhere on the sheet: the AI (or a heuristic) finds the header row and column span,
   skipping titles and data-dictionary blocks, which are passed to the column-mapping step as
   context instead.
2. Forms (labelled values, no repeating rows): sent to the AI as a document when the
   classification gate allows it; otherwise kept in Bronze.
"""
import io
import logging
import re
from datetime import datetime
from typing import Optional

import openpyxl

from ..ai.claude import AIError
from ..ai.provider import RuleBasedProvider, get_provider, heuristic_layout
from ..pipeline import ingest_document, ingest_rows, store_document_only

log = logging.getLogger(__name__)


def norm(v) -> str:
    return re.sub(r"[^a-z0-9#]", "", str(v).lower()) if v is not None else ""


def _filled(v) -> bool:
    return v is not None and not (isinstance(v, str) and not v.strip())


def load_grid(ws) -> list[list]:
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    while rows and not any(_filled(v) for v in rows[-1]):
        rows.pop()
    width = max((max((i for i, v in enumerate(r) if _filled(v)), default=-1) for r in rows), default=-1) + 1
    return [r[:width] for r in rows]


# ---------------- generic tables ----------------

def _tables_from_layout(grid, layout) -> list[tuple[list[str], list[dict], str]]:
    out = []
    for t in layout.tables:
        if t.header_row >= len(grid):
            continue
        hdr = grid[t.header_row]
        cols = list(range(t.first_col, min(t.last_col, len(hdr) - 1) + 1))
        names, seen = [], set()
        for c in cols:
            n = str(hdr[c]).strip() if _filled(hdr[c]) else f"col{c + 1}"
            while n in seen:
                n += "_"
            seen.add(n)
            names.append(n)
        rows = []
        for r in grid[t.header_row + 1:]:
            vals = [r[c] if c < len(r) else None for c in cols]
            if not any(_filled(v) for v in vals):
                if rows:
                    break
                continue
            rows.append(dict(zip(names, vals)))
        context_rows = [" | ".join(str(v) for v in r if _filled(v)) for r in grid[:t.header_row]]
        out.append((names, rows, "\n".join(x for x in context_rows if x)[:3000]))
    return _merge_overlapping(out)


def _key(name: str) -> str:
    return norm(re.sub(r"\(.*?\)", "", name))


def _merge_overlapping(tables):
    """Side-by-side tables that share their leading key columns are one dataset
    (e.g. a summary copy with an extra column): merge the extra columns into the
    larger table by key instead of loading the rows twice."""
    tables = sorted(tables, key=lambda t: -len(t[1]))
    merged = []
    for names, rows, ctx in tables:
        keys = [_key(n) for n in names]
        target = next((m for m in merged if [_key(n) for n in m[0]][:2] == keys[:2]), None)
        if target is None:
            merged.append((list(names), [dict(r) for r in rows], ctx))
            continue
        t_names, t_rows, _ = target
        t_keys = {_key(n): n for n in t_names}
        extra = [n for n in names if _key(n) not in t_keys]
        index = {(r[t_names[0]], r[t_names[1]]): r for r in t_rows}
        for r in rows:
            hit = index.get((r[names[0]], r[names[1]]))
            if hit is not None:
                for n in extra:
                    hit[n] = r[n]
        t_names.extend(extra)
    return merged


def _layout(grid):
    provider = get_provider()
    clean = heuristic_layout(grid)
    # A sheet whose first row is a full header needs no AI call.
    if clean.tables and clean.tables[0].header_row == 0:
        return clean
    if isinstance(provider, RuleBasedProvider):
        return clean
    try:
        return provider.detect_layout([[_cellstr(v) for v in r] for r in grid])
    except AIError as e:
        log.warning("AI layout detection failed, using heuristic: %s", e)
        return clean


def _cellstr(v):
    if isinstance(v, datetime):
        return v.date().isoformat()
    return v


def _ingest_sheet(ws, grid, filename, source_id, record_type_hint) -> list[dict]:
    meta = {"file": filename, "sheet": ws.title}
    layout = _layout(grid)
    out = []
    if layout.kind == "table" and layout.tables:
        for names, rows, ctx in _tables_from_layout(grid, layout):
            out.append(ingest_rows(rows, source_id=source_id, source_type="excel",
                                   record_type_hint=record_type_hint, context=ctx,
                                   meta={**meta, "header_row": layout.tables[0].header_row + 1}))
    elif layout.kind == "form":
        text = "\n".join(" | ".join(str(_cellstr(v)) for v in r if _filled(v)) for r in grid)
        try:
            out.append(ingest_document(source_id=source_id, source_type="excel",
                                       text=text, filename=f"{filename}#{ws.title}"))
        except AIError as e:
            out.append(store_document_only(source_id=source_id, source_type="excel", filename=f"{filename}#{ws.title}",
                                           text=text, reason=str(e)))
    return out


def ingest_workbook(filename: str, data: bytes, source_id: str,
                    record_type_hint: Optional[str] = None) -> list[dict]:
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    results = []
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            continue
        grid = load_grid(ws)
        if not grid:
            continue
        try:
            results.extend(_ingest_sheet(ws, grid, filename, source_id, record_type_hint))
        except AIError as e:
            # One sheet needing the AI must not block the rest of the workbook.
            log.warning("Sheet %s in %s failed: %s", ws.title, filename, e)
            results.append({"file": filename, "sheet": ws.title, "records": 0, "error": str(e)})
    return results
