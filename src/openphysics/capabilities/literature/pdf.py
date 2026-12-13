"""PDF text extraction for literature papers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openphysics.oscompat.regular_files import path_kind

from ..base import inspection_reason


class PdfError(RuntimeError):
    pass


def extract_text(pdf_path: Path, *, max_pages: int | None = None) -> dict[str, Any]:
    found = path_kind(pdf_path)
    if found.error is not None:
        raise PdfError(
            f"PDF {pdf_path} could not be accessed ({inspection_reason(found.error)})."
        )
    if not found.is_file:
        raise PdfError(f"PDF not found: {pdf_path}")
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise PdfError("pypdf is not installed; install the OpenPhysics runtime dependencies.") from exc
    try:
        reader = PdfReader(str(pdf_path))
    except Exception as exc:
        raise PdfError(f"Failed to open PDF {pdf_path}: {exc}") from exc

    page_count = len(reader.pages)
    pages_to_read = page_count if max_pages is None else max(0, min(int(max_pages), page_count))
    chunks: list[str] = []
    warnings: list[str] = []
    blank_pages = 0
    for index in range(pages_to_read):
        try:
            text = reader.pages[index].extract_text() or ""
        except Exception as exc:
            warnings.append(f"page {index + 1}: extraction failed ({exc})")
            text = ""
        if not text.strip():
            blank_pages += 1
        chunks.append(text)
    if pages_to_read > 0 and blank_pages == pages_to_read:
        warnings.append("all extracted pages were blank; this PDF may require OCR")
    elif pages_to_read > 0 and blank_pages > pages_to_read // 2:
        warnings.append(f"{blank_pages} of {pages_to_read} pages extracted as blank")
    return {
        "text": "\f".join(chunks),
        "page_count": page_count,
        "extracted_pages": pages_to_read,
        "warnings": warnings,
    }
