"""AI provider selection.

`get_provider()` returns Claude when AI is enabled and credentials exist,
otherwise a rule-based fallback so the platform still works offline. Even with Claude,
every call passes the classification gate (gate.py) and falls back to rules when refused. To add
another model vendor, implement the same methods (map_columns, detect_layout,
extract_document, answer) and return it here.
"""
import os
import re
from functools import lru_cache

from .. import config
from ..models import (ENTITIES, AnalystAnswer, ColumnMapping, DocumentExtraction,
                      MappingResult, SheetLayout, SheetTable)
from .gate import AIError  # noqa: F401

# Header synonyms per canonical field (normalised: lowercase alphanumerics). In Pioneer every
# entity comes from a pack or the registry, and each field brings its own synonyms, which
# registry._apply() adds here. The built-in set is therefore empty.
_SYNONYMS: dict[str, list[str]] = {}
_LOOKUP: dict[str, list[str]] = {}
for _field, _syns in _SYNONYMS.items():
    for _s in _syns:
        _LOOKUP.setdefault(_s, []).append(_field)


def _norm(col: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(col).lower())


def _map_for(entity: str, columns: list[str]) -> list[ColumnMapping]:
    fields = ENTITIES[entity]
    used: set[str] = set()
    out = []
    for c in columns:
        target = next((f for f in _LOOKUP.get(_norm(c), []) if f in fields and f not in used), None)
        if target:
            used.add(target)
        out.append(ColumnMapping(source_column=c, canonical_field=target))
    return out


class RuleBasedProvider:
    """Deterministic fallback used when no AI credentials are configured."""
    name = "rules"

    def map_columns(self, columns, sample_rows, context: str = "") -> MappingResult:
        """Same classifier as Mapping Studio: an entity is chosen only when its required fields
        are covered; otherwise the table is 'other' and stays in Bronze for a person to map."""
        from .. import studio
        fields = studio.profile_columns(list(columns), list(sample_rows or []))
        cl = studio.classify(context or "", fields)
        if cl["entity"] == "other":
            return MappingResult(record_type="other", mappings=[ColumnMapping(source_column=c, canonical_field=None) for c in columns],
                                 notes="No entity matched well enough: map it in Mapping Studio or register a new entity.")
        maps = [ColumnMapping(source_column=c, canonical_field=(cl["picks"].get(c) or {}).get("field")
                              if (cl["picks"].get(c) or {}).get("score", 0) >= 75 else None) for c in columns]
        return MappingResult(record_type=cl["entity"], mappings=maps,
                             notes=f"Rule-based matching (AI disabled), {cl['confidence']}% confidence.")

    def detect_layout(self, grid: list[list]) -> SheetLayout:
        return heuristic_layout(grid)

    def extract_document(self, *, text=None, pdf_bytes=None, filename="") -> DocumentExtraction:
        return DocumentExtraction(document_kind="unknown (AI not used)", records=[])

    def answer(self, question, context) -> AnalystAnswer:
        k = context.get("kpis", {})
        findings = [f"{name}: {val}" for name, val in k.items()]
        return AnalystAnswer(
            answer="AI is not used for this question (disabled, or refused by the classification gate), "
                   "so here are the computed figures.",
            key_findings=findings, recommended_actions=[])


# ---------------- sheet layout heuristics ----------------

def _filled(v) -> bool:
    return v is not None and not (isinstance(v, str) and not v.strip())


def heuristic_layout(grid: list[list]) -> SheetLayout:
    """Find the header row of the main table inside a messy sheet.

    A header row is all-text, has >= 2 cells, and is followed by the longest run
    of rows that fill most of its columns (so a data-dictionary block above the
    real table loses to the table). Side-by-side tables split by an empty column
    are returned separately.
    """
    best: tuple[int, int, list[tuple[int, int]]] = (0, -1, [])
    for r, row in enumerate(grid):
        cols = [c for c, v in enumerate(row) if _filled(v)]
        if len(cols) < 2 or not all(isinstance(row[c], str) for c in cols):
            continue
        spans, start = [], cols[0]
        for a, b in zip(cols, cols[1:] + [None]):
            if b is None or b != a + 1:
                spans.append((start, a))
                start = b
        spans = [sp for sp in spans if sp[1] > sp[0]]
        runs = []
        for a, b in spans:
            width, run = b - a + 1, 0
            for nxt in grid[r + 1:]:
                filled = sum(1 for c in range(a, b + 1) if c < len(nxt) and _filled(nxt[c]))
                if filled < max(1, (width + 1) // 2):
                    break
                run += 1
            runs.append(run)
        if runs and max(runs) > best[0]:
            best = (max(runs), r, [sp for sp, n in zip(spans, runs) if n > 0])
    run, header, spans = best
    if header < 0:
        has_data = any(any(_filled(v) for v in row) for row in grid)
        return SheetLayout(kind="form" if has_data else "empty", tables=[], notes="No table header found")
    tables = [SheetTable(header_row=header, first_col=a, last_col=b) for a, b in spans]
    return SheetLayout(kind="table", tables=tables, notes=f"Header at row {header}, {run} data rows")


def _has_credentials() -> bool:
    keys = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")
    if any(os.getenv(k) for k in keys):
        return True
    return os.path.isdir(os.path.expanduser("~/.config/anthropic"))


@lru_cache
def get_provider():
    if config.AI_ENABLED and _has_credentials():
        from .claude import ClaudeProvider
        return ClaudeProvider()
    return RuleBasedProvider()
