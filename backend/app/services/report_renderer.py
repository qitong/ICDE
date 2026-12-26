"""Render and independently re-read F10-R1a DOCX/PDF report bytes."""

from io import BytesIO
import re

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.lib.pagesizes import landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from app.services.report_format import render_bound_text, render_report_title


class ReportRenderError(ValueError):
    pass


CURRENT_TEMPLATE_VERSIONS = {"zh": "zh-academic-v1", "en": "en-academic-v1"}
CURRENT_FORMAT_VERSION = "f10-display-v1"


def render_report_content(title: str, body: str, table: dict, catalog: dict,
                          cohort: dict, table1: dict) -> dict:
    rendered_title = render_report_title(title)
    rendered_body = [render_bound_text(line, catalog) for line in body.splitlines() if line.strip()]
    headers = [render_bound_text(cell, catalog) for cell in table["headers"]]
    rows = [{"label": render_bound_text(row["label"], catalog),
             "cells": [render_bound_text(cell, catalog) for cell in row["cells"]]}
            for row in table["rows"]]
    caption = table.get("caption")
    if caption not in {"表 1. 基线特征", "Table 1. Baseline characteristics"}:
        raise ReportRenderError("INVALID_TABLE_CAPTION")
    template_version = CURRENT_TEMPLATE_VERSIONS["zh" if caption == "表 1. 基线特征" else "en"]
    footer = (f"F06 {cohort['snapshot_id']} | F08 {table1['result_id']} | "
              f"{template_version} | {CURRENT_FORMAT_VERSION} | SYN only")
    return {"title": rendered_title, "body": rendered_body, "caption": caption, "headers": headers,
            "rows": rows, "footer": footer}


def _docx_border(table) -> None:
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "bottom"):
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:val"), "single")
        edge.set(qn("w:sz"), "12")
        borders.append(edge)
    for side in ("left", "right", "insideH", "insideV"):
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:val"), "nil")
        borders.append(edge)
    table._tbl.tblPr.append(borders)
    header_row = table.rows[0]
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    header_row._tr.get_or_add_trPr().append(header)
    for cell in header_row.cells:
        cell_borders = OxmlElement("w:tcBorders")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "6")
        cell_borders.append(bottom)
        cell._tc.get_or_add_tcPr().append(cell_borders)


def build_docx(content: dict) -> bytes:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Mm(297 if len(content["headers"]) > 6 else 210)
    section.page_height = Mm(210 if len(content["headers"]) > 6 else 297)
    section.left_margin = section.right_margin = Mm(15)
    section.top_margin = section.bottom_margin = Mm(15)
    doc.add_heading(content["title"], level=1)
    for line in content["body"]:
        paragraph = doc.add_paragraph(line)
        paragraph.paragraph_format.space_after = Pt(6)
    if content.get("caption"):
        caption = doc.add_paragraph(content["caption"])
        caption.paragraph_format.keep_with_next = True
        caption.paragraph_format.space_after = Pt(4)
    table = doc.add_table(rows=1 + len(content["rows"]), cols=len(content["headers"]))
    table.autofit = False
    available_width = section.page_width - section.left_margin - section.right_margin
    first_width = Mm(52)
    metric_width = (available_width - first_width) // (len(content["headers"]) - 1)
    widths = [first_width] + [metric_width] * (len(content["headers"]) - 1)
    for column, width in zip(table.columns, widths):
        column.width = width
    for row in table.rows:
        for cell, width in zip(row.cells, widths):
            cell.width = width
    _docx_border(table)
    for index, text in enumerate(content["headers"]):
        table.cell(0, index).text = text
    for row_index, row in enumerate(content["rows"], 1):
        table.cell(row_index, 0).text = row["label"]
        for col_index, text in enumerate(row["cells"], 1):
            table.cell(row_index, col_index).text = text
    for row in table.rows:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(0)
                for run in paragraph.runs:
                    run.font.size = Pt(9.5)
    footer = doc.add_paragraph(content["footer"])
    footer.paragraph_format.keep_together = True
    footer.paragraph_format.space_before = Pt(6)
    for run in footer.runs:
        run.font.size = Pt(8)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    if not text:
        return [""]
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if current and pdfmetrics.stringWidth(candidate, font, size) > width:
            lines.append(current)
            current = char
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def build_pdf(content: dict) -> bytes:
    try:
        pdfmetrics.getFont("STSong-Light")
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = BytesIO()
    page_size = landscape(A4) if len(content["headers"]) > 6 else A4
    page = canvas.Canvas(output, pagesize=page_size, pageCompression=0)
    page.setTitle(content["title"])
    width, height = page_size
    left = 42
    right = width - 42
    y = height - 52
    font = "STSong-Light"

    def next_page_if_needed(needed: float) -> None:
        nonlocal y
        if y - needed < 48:
            page.showPage()
            y = height - 48

    def paragraph(value: str, size: float = 10, leading: float = 15) -> None:
        nonlocal y
        for line in _wrap(value, font, size, right - left):
            next_page_if_needed(leading)
            page.setFont(font, size)
            page.drawString(left, y, line)
            y -= leading

    paragraph(content["title"], 15, 23)
    y -= 8
    for line in content["body"]:
        paragraph(line)
        y -= 4
    y -= 10
    if content.get("caption"):
        paragraph(content["caption"])
        y -= 4
    columns = len(content["headers"])
    widths = [135] + [(right - left - 135) / (columns - 1)] * (columns - 1)
    x_positions = [left]
    for value in widths:
        x_positions.append(x_positions[-1] + value)

    def draw_row(values: list[str], header: bool = False) -> None:
        nonlocal y
        size = 7.5
        cell_lines = [_wrap(value, font, size, widths[i] - 8) for i, value in enumerate(values)]
        row_height = max(len(lines) for lines in cell_lines) * 11 + 8
        next_page_if_needed(row_height)
        if header:
            page.setLineWidth(1.3)
            page.line(left, y + 5, right, y + 5)
        for index, lines in enumerate(cell_lines):
            page.setFont(font, size)
            for line_index, line in enumerate(lines):
                page.drawString(x_positions[index] + 3, y - 9 - line_index * 11, line)
        y -= row_height
        if header:
            page.setLineWidth(.65)
            page.line(left, y + 3, right, y + 3)

    draw_row(content["headers"], header=True)
    for row in content["rows"]:
        draw_row([row["label"], *row["cells"]])
    page.setLineWidth(1.3)
    page.line(left, y + 2, right, y + 2)
    y -= 18
    paragraph(content["footer"], 7, 10)
    page.save()
    return output.getvalue()


def verify_exported_bytes(data: bytes, fmt: str, content: dict) -> None:
    """Reparse the final artifact and compare every body line and table cell."""
    if fmt == "docx":
        doc = Document(BytesIO(data))
        paragraphs = [p.text for p in doc.paragraphs]
        expected_paragraphs = [content["title"], *content["body"],
                               *([content["caption"]] if content.get("caption") else []),
                               content["footer"]]
        if paragraphs != expected_paragraphs or len(doc.tables) != 1:
            raise ReportRenderError("EXPORT_TEXT_MISMATCH")
        expected_rows = [content["headers"], *[[row["label"], *row["cells"]]
                                               for row in content["rows"]]]
        actual_rows = [[cell.text for cell in row.cells] for row in doc.tables[0].rows]
        if actual_rows != expected_rows:
            raise ReportRenderError("EXPORT_TABLE_MISMATCH")
    elif fmt == "pdf":
        extracted = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages)
        compact = re.sub(r"\s+", "", extracted)
        expected = [content["title"], *content["body"],
                    *([content["caption"]] if content.get("caption") else []),
                    *content["headers"],
                    *[cell for row in content["rows"] for cell in [row["label"], *row["cells"]]],
                    content["footer"]]
        expected_compact = "".join(re.sub(r"\s+", "", item) for item in expected)
        if compact != expected_compact:
            raise ReportRenderError("EXPORT_TEXT_MISMATCH")
    else:
        raise ReportRenderError("UNSUPPORTED_FORMAT")
