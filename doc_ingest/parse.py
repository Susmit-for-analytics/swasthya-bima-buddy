"""Docling: a PDF -> one Markdown text per page (tables as Markdown tables).

As in the course notebook (data_parsing_docling.ipynb):
  F  InputFormat.PDF
  O  PdfPipelineOptions: OCR with Tesseract only where the page has no text
     layer (force_full_page_ocr=False), table structure with cell matching
  C  DocumentConverter(format_options={PDF: PdfFormatOption(...)})
Not needed here: page and picture images (text RAG only).

Each page is exported on its own (export_to_markdown(page_no=n)), so every
chunk cut from it keeps its page number for the citation.

In the container the models are downloaded at build time (Dockerfile:
docling-tools models download layout tableformer) and found through
DOCLING_ARTIFACTS_PATH; Tesseract is the Debian package.
"""

import functools
import os
import shutil

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import (
    PdfPipelineOptions,
    TableStructureOptions,
    TesseractCliOcrOptions,
)
from docling.document_converter import DocumentConverter, PdfFormatOption

WINDOWS_TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"


@functools.cache
def converter() -> DocumentConverter:
    """One Docling converter per process (loading its models takes seconds)."""
    options = PdfPipelineOptions()
    options.do_ocr = True
    options.ocr_options = TesseractCliOcrOptions(
        tesseract_cmd=shutil.which("tesseract") or WINDOWS_TESSERACT,
        lang=["eng"],
        force_full_page_ocr=False,  # selectable text as is; OCR only where needed
    )
    options.do_table_structure = True
    options.table_structure_options = TableStructureOptions(do_cell_matching=True)
    if artifacts := os.getenv("DOCLING_ARTIFACTS_PATH"):
        options.artifacts_path = artifacts
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


def pdf_pages(path: str) -> list[tuple[int, str]]:
    """[(page number, Markdown of that page)] for every page with text."""
    document = converter().convert(path).document
    pages = []
    for page_no in sorted(document.pages):
        markdown = document.export_to_markdown(page_no=page_no).strip()
        if markdown:
            pages.append((page_no, markdown))
    return pages
