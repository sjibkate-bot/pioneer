"""Canonical data model.

Every source (Excel, CSV, PDF, API) is normalised into *records*. A record has a
`record_type` (an entity), the entity's canonical fields, and `attributes` holding any
source column that didn't map. MongoDB stores this without schema changes.

In Pioneer the entities are data, not code: they come from the industry packs in
app/packs/ (pioneer_core is always on; defense and commercial are optional) and from
entities a person registers. They join ENTITIES at start-up through registry.load().
The only entity defined in code is "other", the bucket for tables nobody has mapped yet.

Besides its fields, every record carries (see DESIGN.md section 3):

  classification  Public / Internal / Commercially confidential / CUI / ITAR
  scope           {"opportunity_id": ...} or {"sourcing_event_id": ...}; {} = organisation-wide
  version, supersedes
  lineage         [{entity, id, version, locator}] it was derived from
  retention       {rule, dispose_after}
"""
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

N, D, S = "number", "date", "string"

# entity -> {field: (kind, description)}; filled from the packs and the registry at start-up
ENTITIES: dict[str, dict[str, tuple[str, str]]] = {
    "other": {},
}

RecordType = Enum("RecordType", {k: k for k in ENTITIES}, type=str)

ALL_FIELDS: dict[str, tuple[str, str]] = {}
NUMERIC_FIELDS: set[str] = set()
DATE_FIELDS: set[str] = set()
COMMON_FIELDS = {"record_type", "source_id", "source_type", "attributes", "ingested_at", "batch_id",
                 "classification", "scope", "version", "supersedes", "lineage", "retention"}


def now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- Schemas Claude fills via structured outputs ----------

class ColumnMapping(BaseModel):
    source_column: str
    canonical_field: Optional[str] = Field(
        description="A field of the chosen record type, or null if no good match")


class MappingResult(BaseModel):
    record_type: str
    mappings: list[ColumnMapping]
    notes: str


class SheetTable(BaseModel):
    header_row: int = Field(description="0-based row index of the column headers")
    first_col: int = Field(description="0-based index of the table's first column")
    last_col: int = Field(description="0-based index of the table's last column (inclusive)")


class SheetLayout(BaseModel):
    kind: str = Field(description="'table', 'form' (labelled values / report layout) or 'empty'")
    tables: list[SheetTable]
    notes: str


class FieldValue(BaseModel):
    field: str = Field(description="A field of the record type")
    value: Optional[str] = Field(description="The value as written in the document, or null")


class ExtractedRecord(BaseModel):
    """One record pulled out of an unstructured document (PDF, email, text)."""
    record_type: str
    values: list[FieldValue]


class DocumentExtraction(BaseModel):
    document_kind: str = Field(description="e.g. RFQ, statement of work, drawing, supplier quote, letter")
    records: list[ExtractedRecord]


class AnalystAnswer(BaseModel):
    answer: str
    key_findings: list[str]
    recommended_actions: list[str]
    evidence: list[str] = Field(default_factory=list, description="Specific data points the answer rests on")
    confidence: Optional[float] = Field(default=None, description="0-1: how well the data supports the recommendation")

