"""SYN: the final artifact bytes are checked independently of source token resolution."""

import pytest

from app.services.report_renderer import (
    ReportRenderError, build_docx, build_pdf, verify_exported_bytes,
)


@pytest.mark.parametrize("fmt,builder", [("docx", build_docx), ("pdf", build_pdf)])
def test_export_reparse_rejects_changed_numeric_content(fmt, builder):
    content = {"title": "SYN report", "body": ["SYN cohort N=8"],
               "headers": ["Variable", "Total"],
               "rows": [{"label": "Age", "cells": ["14.00"]}],
               "footer": "sha256:SYN"}
    data = builder(content)
    verify_exported_bytes(data, fmt, content)
    altered = {**content, "body": ["SYN cohort N=9"]}
    with pytest.raises(ReportRenderError, match="EXPORT_TEXT_MISMATCH"):
        verify_exported_bytes(data, fmt, altered)
