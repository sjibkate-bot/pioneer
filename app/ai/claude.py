"""Claude-backed AI provider (copied from Maestro-SC, adapted for Pioneer).

Jobs:
  0. detect_layout    - find where the real table(s) sit in a messy spreadsheet.
  1. map_columns      - decide what kind of data a table is and map its columns to an entity.
  2. extract_document - read an unstructured document and pull out structured records.
  3. answer           - answer a question from governed data.

Every call goes through `_call`, and `_call` goes through the classification gate
(app/ai/gate.py): the gate refuses CUI / ITAR / sealed / unknown-classification content before
anything leaves, and logs every call with what was sent and what came back.
"""
import base64
import io
import json
from typing import Any, Type, TypeVar

import anthropic
from pydantic import BaseModel

from .. import config
from ..models import ENTITIES, AnalystAnswer, DocumentExtraction, MappingResult, SheetLayout
from . import gate
from .gate import AIError, AIRefused  # noqa: F401  (re-exported: callers import AIError from here)

T = TypeVar("T", bound=BaseModel)

# Server-side refusal fallbacks: if the model declines, the API retries on a
# fallback model within the same call.
_BETAS = ["server-side-fallback-2026-07-01"]


def _pdf_text(pdf_bytes: bytes) -> str:
    """Text layer of a PDF, read locally, so the gate can scan it for markings before sending."""
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages[:200])
    except Exception:
        return ""


class ClaudeProvider:
    name = "claude"

    def __init__(self, model: str | None = None):
        self.model = model or config.AI_MODEL
        self.client = anthropic.Anthropic()

    # ---------- low-level ----------
    def _call(self, content, schema: Type[T], system: str, effort: str, purpose: str, data: Any) -> T:
        call_id = gate.guard(purpose, self.model, content, system=system, data=data)   # raises AIRefused
        try:
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=64000,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_format=schema,
                output_config={"effort": effort},
                betas=_BETAS,
                fallbacks="default",
            ) as stream:
                msg = stream.get_final_message()
        except anthropic.APIStatusError as e:
            gate.log_response(call_id, error=f"API error {e.status_code}")
            raise AIError(f"Claude API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            gate.log_response(call_id, error="connection error")
            raise AIError(f"Cannot reach Claude API: {e}") from e

        text = next((b.text for b in msg.content if b.type == "text"), None)
        gate.log_response(call_id, {"stop_reason": msg.stop_reason, "text": text})
        if msg.stop_reason == "refusal":
            raise AIError("The model declined this request.")
        if msg.stop_reason == "max_tokens":
            raise AIError("Response truncated (max_tokens). Split the document into smaller parts.")
        if text is None:
            raise AIError("No text in model response.")
        return schema.model_validate_json(text)

    # ---------- jobs ----------
    def detect_layout(self, grid: list[list]) -> SheetLayout:
        system = (
            "You read spreadsheet sheets exported from business systems and hand-built "
            "trackers. Find the data table(s): the header row and column span of each. "
            "Ignore titles, notes and data-dictionary blocks that describe columns (they are "
            "context, not data). If two tables sit side by side, list both. If the sheet is a "
            "form or report (labels next to values, no repeating rows), return kind='form'."
        )
        rows = "\n".join(f"{i}: " + json.dumps(r, ensure_ascii=False, default=str) for i, r in enumerate(grid[:60]))
        return self._call(f"Sheet rows (0-based index: cell values):\n{rows}", SheetLayout, system, "low",
                          "detect_layout", rows)

    def map_columns(self, columns: list[str], sample_rows: list[dict], context: str = "") -> MappingResult:
        entities = "\n".join(
            f"- {name}: " + ", ".join(f"{f} ({d})" for f, (_, d) in fields.items())
            for name, fields in ENTITIES.items() if fields)
        system = (
            "You are a data engineer for bid management: requests for quotation, tenders, "
            "supplier quotes, work cards, rates, material and capability data. You map columns "
            "from arbitrary sources (Excel sheets, ERP tables, CSV files, API payloads) onto a "
            "canonical schema. Column names may be abbreviated, in another language, or ERP "
            "technical names. Use the sample values, not just the headers. First pick the "
            "record type, then map each column to a field of that type, using each field at "
            "most once; leave a column unmapped (null) when nothing fits - unmapped columns are "
            "kept as extra attributes."
        )
        data = {"columns": columns, "sample_rows": sample_rows, "context": context}
        prompt = (
            f"Record types and their fields:\n{entities}\n\n"
            f"Source columns: {json.dumps(columns, ensure_ascii=False)}\n\n"
            f"Sample rows:\n{json.dumps(sample_rows, ensure_ascii=False, default=str, indent=1)}\n\n"
            + (f"Notes found near the table (may describe the columns):\n{context}\n\n" if context else "")
            + "Return the record type and a mapping for every source column."
        )
        result = self._call(prompt, MappingResult, system, "low", "map_columns", data)
        if result.record_type not in ENTITIES:
            result.record_type = "other"
        valid = set(ENTITIES[result.record_type])
        for m in result.mappings:
            if m.canonical_field not in valid:
                m.canonical_field = None
        return result

    def extract_document(self, *, text: str | None = None, pdf_bytes: bytes | None = None,
                         filename: str = "") -> DocumentExtraction:
        entities = "\n".join(f"- {name}: " + ", ".join(fields) for name, fields in ENTITIES.items() if fields)
        system = (
            "You extract structured data from business documents (requests for quotation, "
            "solicitations, statements of work, supplier quotes, letters). Put one entry per "
            "record in `records`, choosing record_type from the list given, and give each value "
            "as written in the document under the field it belongs to. Use null for anything not "
            "stated and never invent values. Dates as ISO 8601 with the time zone when stated."
        )
        content: list[dict] = []
        scan = [filename]
        if pdf_bytes is not None:
            content.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                           "data": base64.standard_b64encode(pdf_bytes).decode()}})
            scan.append(_pdf_text(pdf_bytes))
        if text is not None:
            if len(text) > config.MAX_DOC_CHARS:
                raise AIError(
                    f"Document is {len(text):,} characters, above MAX_DOC_CHARS="
                    f"{config.MAX_DOC_CHARS:,}. Split it or raise the limit.")
            content.append({"type": "text", "text": f"<document name=\"{filename}\">\n{text}\n</document>"})
            scan.append(text)
        content.append({"type": "text", "text": f"Record types and fields:\n{entities}\n\nExtract every record."})
        return self._call(content, DocumentExtraction, system, "medium", "extract_document", scan)

    def answer(self, question: str, context: dict) -> AnalystAnswer:
        system = (
            "You are a bid and proposal analyst. Answer using only the data provided (governed "
            "records from the organisation's own systems). Quote concrete numbers and names. If "
            "the data cannot answer the question, say what data is missing. Keep the answer under "
            "250 words. List the specific data points you relied on as evidence. Set confidence "
            "(0-1) to how strongly the data supports your recommended actions: below 0.6 when the "
            "data is thin, contradictory or the question goes beyond it; 0.8 or more only when "
            "several independent data points agree. Each data block carries a trust grade (A-D); "
            "state any caveat it implies."
        )
        prompt = (
            f"<data>\n{json.dumps(context, ensure_ascii=False, default=str, indent=1)}\n</data>\n\n"
            f"Question: {question}"
        )
        return self._call(prompt, AnalystAnswer, system, "high", "answer", {"question": question, "context": context})
