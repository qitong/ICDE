"""Render and independently re-read F10-R1a DOCX/PDF report bytes."""

from io import BytesIO
import hashlib
import math
import re

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Mm, Pt
from PIL import Image
from pypdf import PdfReader
from pypdf.generic import ContentStream
from reportlab.lib.pagesizes import A4
from reportlab.lib.pagesizes import landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader

from app.services.report_format import render_bound_text, render_report_title
from app.services.report_survival_charts import build_chart_assets, SurvivalChartError


class ReportRenderError(ValueError):
    pass


CURRENT_TEMPLATE_VERSIONS = {"zh": "zh-academic-v1", "en": "en-academic-v1"}
CURRENT_FORMAT_VERSION = "f10-display-v1"


def render_report_content(title: str, body: str, table: dict, catalog: dict,
                          cohort: dict, table1: dict,
                          survival: dict | None = None, chart_spec: dict | None = None,
                          source_digest: str | None = None) -> dict:
    rendered_title = render_report_title(title)
    rendered_body = [render_bound_text(line, catalog) for line in body.splitlines() if line.strip()]
    headers = [render_bound_text(cell, catalog) for cell in table["headers"]]
    rows = [{"label": render_bound_text(row["label"], catalog),
             "cells": [render_bound_text(cell, catalog) for cell in row["cells"]]}
            for row in table["rows"]]
    caption = table.get("caption")
    if caption not in {"表 1. 基线特征", "Table 1. Baseline characteristics"}:
        raise ReportRenderError("INVALID_TABLE_CAPTION")
    locale = "zh" if caption == "表 1. 基线特征" else "en"
    if survival is not None:
        if chart_spec is None:
            raise ReportRenderError("MISSING_CHART_SPEC")
        try:
            charts = build_chart_assets(survival, chart_spec, catalog)
        except SurvivalChartError as exc:
            raise ReportRenderError(str(exc)) from exc
        from app.services.report_survival import SURVIVAL_TEMPLATE_VERSIONS, SURVIVAL_FORMAT_VERSION
        template_version = SURVIVAL_TEMPLATE_VERSIONS[locale]
        footer = (f"F06 {cohort['snapshot_id']} | F08 {table1['result_id']} | "
                  f"F09 {survival['result_id']} | {template_version} | {SURVIVAL_FORMAT_VERSION} | "
                  f"{chart_spec['version']} {chart_spec['digest']} | {source_digest} | SYN only")
    else:
        charts = []
        template_version = CURRENT_TEMPLATE_VERSIONS[locale]
        footer = (f"F06 {cohort['snapshot_id']} | F08 {table1['result_id']} | "
                  f"{template_version} | {CURRENT_FORMAT_VERSION} | SYN only")
    return {"title": rendered_title, "body": rendered_body, "caption": caption, "headers": headers,
            "rows": rows, "charts": charts, "footer": footer}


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
    for chart in content.get("charts", []):
        caption = doc.add_paragraph(chart["caption"])
        caption.paragraph_format.keep_with_next = True
        picture = doc.add_paragraph()
        picture.add_run().add_picture(BytesIO(chart["data"]),
                                      width=Inches(chart["width_inches"]),
                                      height=Inches(chart["height_inches"]))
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
    page_index = 0
    chart_placements = []

    def next_page_if_needed(needed: float) -> None:
        nonlocal y, page_index
        if y - needed < 48:
            page.showPage()
            page_index += 1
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
    for chart in content.get("charts", []):
        image_height = chart["height_inches"] * 72
        image_width = chart["width_inches"] * 72
        next_page_if_needed(image_height + 34)
        paragraph(chart["caption"], 9, 13)
        page.drawImage(ImageReader(BytesIO(chart["data"])), left, y - image_height,
                       width=image_width, height=image_height, mask="auto")
        chart_placements.append((page_index, left, y - image_height, image_width, image_height))
        y -= image_height + 15
    next_page_if_needed(len(_wrap(content["footer"], font, 7, right - left)) * 10)
    paragraph(content["footer"], 7, 10)
    page.save()
    content["_pdf_chart_placements"] = chart_placements
    return output.getvalue()


def _pdf_drawn_images(reader: PdfReader) -> tuple[list[tuple[int, float, float, float, float, bytes]], int]:
    """Read visible image calls in page order with their effective page coordinates."""
    drawn = []
    resource_count = 0
    for page_index, page in enumerate(reader.pages):
        resource_count += len(page.images)
        matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        stack = []
        for operands, operator in ContentStream(page.get_contents(), reader).operations:
            if operator == b"q":
                stack.append(matrix)
            elif operator == b"Q":
                if not stack:
                    raise ReportRenderError("EXPORT_IMAGE_PLACEMENT_MISMATCH")
                matrix = stack.pop()
            elif operator == b"cm":
                a, b, c, d, e, f = (float(value) for value in operands)
                x, y, z, w, u, v = matrix
                matrix = (x*a + z*b, y*a + w*b, x*c + z*d, y*c + w*d,
                          x*e + z*f + u, y*e + w*f + v)
            elif operator == b"Do":
                name = str(operands[0])
                try:
                    image_data = page.images[name].data
                except (KeyError, ValueError, TypeError) as exc:
                    raise ReportRenderError("EXPORT_IMAGE_MISMATCH") from exc
                a, b, c, d, e, f = matrix
                if abs(b) > 1e-5 or abs(c) > 1e-5 or a <= 0 or d <= 0:
                    raise ReportRenderError("EXPORT_IMAGE_PLACEMENT_MISMATCH")
                drawn.append((page_index, e, f, a, d, image_data))
    return drawn, resource_count


def verify_exported_bytes(data: bytes, fmt: str, content: dict) -> None:
    """Reparse the final artifact and compare every body line and table cell."""
    if fmt == "docx":
        doc = Document(BytesIO(data))
        paragraphs = [p.text for p in doc.paragraphs]
        expected_paragraphs = [content["title"], *content["body"],
                               *([content["caption"]] if content.get("caption") else []),
                               *[value for chart in content.get("charts", [])
                                 for value in (chart["caption"], "")], content["footer"]]
        if paragraphs != expected_paragraphs or len(doc.tables) != 1:
            raise ReportRenderError("EXPORT_TEXT_MISMATCH")
        expected_rows = [content["headers"], *[[row["label"], *row["cells"]]
                                               for row in content["rows"]]]
        actual_rows = [[cell.text for cell in row.cells] for row in doc.tables[0].rows]
        if actual_rows != expected_rows:
            raise ReportRenderError("EXPORT_TABLE_MISMATCH")
        shapes = list(doc.inline_shapes)
        if len(shapes) != len(content.get("charts", [])):
            raise ReportRenderError("EXPORT_IMAGE_COUNT_MISMATCH")
        for shape, chart in zip(shapes, content.get("charts", [])):
            rid = shape._inline.graphic.graphicData.pic.blipFill.blip.embed
            image_data = doc.part.related_parts[rid].blob
            pixels = Image.open(BytesIO(image_data)).convert("RGB")
            width_in, height_in = shape.width / 914400, shape.height / 914400
            if (pixels.size != (chart["width_px"], chart["height_px"]) or
                    hashlib.sha256(pixels.tobytes()).hexdigest() != chart["pixel_sha256"] or
                    abs(width_in - chart["width_inches"]) > 1e-5 or
                    abs(height_in - chart["height_inches"]) > 1e-5 or
                    pixels.width < math.ceil(300 * width_in) or
                    pixels.height < math.ceil(300 * height_in)):
                raise ReportRenderError("EXPORT_IMAGE_MISMATCH")
    elif fmt == "pdf":
        reader = PdfReader(BytesIO(data))
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        compact = re.sub(r"\s+", "", extracted)
        expected = [content["title"], *content["body"],
                    *([content["caption"]] if content.get("caption") else []),
                    *content["headers"],
                    *[cell for row in content["rows"] for cell in [row["label"], *row["cells"]]],
                    *[chart["caption"] for chart in content.get("charts", [])],
                    content["footer"]]
        expected_compact = "".join(re.sub(r"\s+", "", item) for item in expected)
        if compact != expected_compact:
            raise ReportRenderError("EXPORT_TEXT_MISMATCH")
        images, resource_count = _pdf_drawn_images(reader)
        if len(images) != len(content.get("charts", [])) or resource_count != len(images):
            raise ReportRenderError("EXPORT_IMAGE_COUNT_MISMATCH")
        if content.get("charts") and "_pdf_chart_placements" not in content:
            build_pdf(content)
        placements = content.get("_pdf_chart_placements", [])
        if len(placements) != len(images):
            raise ReportRenderError("EXPORT_IMAGE_PLACEMENT_MISMATCH")
        for image, chart, expected_placement in zip(images, content.get("charts", []), placements):
            page_index, left, bottom, width_pt, height_pt, image_data = image
            expected_page, expected_left, expected_bottom, expected_width, expected_height = expected_placement
            if (page_index != expected_page or
                    any(abs(actual - expected) > 1e-3 for actual, expected in (
                        (left, expected_left), (bottom, expected_bottom),
                        (width_pt, expected_width), (height_pt, expected_height)))):
                raise ReportRenderError("EXPORT_IMAGE_PLACEMENT_MISMATCH")
            pixels = Image.open(BytesIO(image_data)).convert("RGB")
            if (pixels.size != (chart["width_px"], chart["height_px"]) or
                    hashlib.sha256(pixels.tobytes()).hexdigest() != chart["pixel_sha256"]):
                raise ReportRenderError("EXPORT_IMAGE_MISMATCH")
            if (abs(width_pt / 72 - chart["width_inches"]) > 1e-5 or
                    abs(height_pt / 72 - chart["height_inches"]) > 1e-5 or
                    pixels.width < math.ceil(300 * width_pt / 72) or
                    pixels.height < math.ceil(300 * height_pt / 72)):
                raise ReportRenderError("EXPORT_IMAGE_DPI_MISMATCH")
    else:
        raise ReportRenderError("UNSUPPORTED_FORMAT")
