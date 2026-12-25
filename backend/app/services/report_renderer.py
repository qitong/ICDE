"""Render and independently re-read F10-R1a DOCX/PDF report bytes."""

from io import BytesIO
import re

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from app.services.report_format import render_bound_text, render_report_title


class ReportRenderError(ValueError):
    pass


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
    template_version = ("zh-academic-v1" if caption == "表 1. 基线特征"
                        else "en-academic-v1")
    footer = (f"F06 {cohort['snapshot_id']} | F08 {table1['result_id']} | "
              f"{template_version} | f10-display-v1 | SYN only")
    return {"title": rendered_title, "body": rendered_body, "caption": caption, "headers": headers,
            "rows": rows, "footer": footer}


def _docx_border(table) -> None:
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "bottom", "insideH"):
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:val"), "single")
        edge.set(qn("w:sz"), "12" if side != "insideH" else "6")
        borders.append(edge)
    for side in ("left", "right", "insideV"):
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:val"), "nil")
        borders.append(edge)
    table._tbl.tblPr.append(borders)


def build_docx(content: dict) -> bytes:
    doc = Document()
    doc.add_heading(content["title"], level=1)
    for line in content["body"]:
        doc.add_paragraph(line)
    if content.get("caption"):
        doc.add_paragraph(content["caption"])
    table = doc.add_table(rows=1 + len(content["rows"]), cols=len(content["headers"]))
    _docx_border(table)
    for index, text in enumerate(content["headers"]):
        table.cell(0, index).text = text
    for row_index, row in enumerate(content["rows"], 1):
        table.cell(row_index, 0).text = row["label"]
        for col_index, text in enumerate(row["cells"], 1):
            table.cell(row_index, col_index).text = text
    doc.add_paragraph(content["footer"])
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
    page = canvas.Canvas(output, pagesize=A4, pageCompression=0)
    page.setTitle(content["title"])
    width, height = A4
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
