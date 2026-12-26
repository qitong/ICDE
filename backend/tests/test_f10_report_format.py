"""SYN-F10: fixed display rules and bound numeric prose."""

import pytest

from app.services.report_format import (ReportNumberError, format_report_number,
                                        render_bound_text, render_report_title)


@pytest.mark.parametrize(
    ("value", "kind", "expected"),
    [
        (120, "count", "120"),
        (8.335, "percent", "8.34"),
        (2.345, "description", "2.35"),
        (0.005, "percent", "0.01"),
        (-0.7745966692414834, "smd", "-0.775"),
        (0.3153335962012296, "p", "0.315"),
        (0.0008, "p", "<0.001"),
        (0, "p", "0.000"),
        (-0.0001, "smd", "0.000"),
    ],
)
def test_approved_display_rounds_from_unrounded_values(value, kind, expected):
    assert format_report_number(value, kind) == expected


def test_bound_prose_rejects_forged_p_and_uncomputed_hr():
    catalog = {"p_age": {"display": "0.062", "source": "table1/AGE/p"}}
    assert render_bound_text("P={{p_age}}。", catalog) == "P=0.062。"
    with pytest.raises(ReportNumberError, match="UNBOUND_NUMBER"):
        render_bound_text("P={{p_age}}；HR=0.51。", catalog)
    with pytest.raises(ReportNumberError, match="UNKNOWN_TOKEN"):
        render_bound_text("P={{p_other}}。", catalog)
    with pytest.raises(ReportNumberError, match="UNBOUND_NUMBER"):
        render_bound_text("P=0.012。", catalog)


def test_token_must_resolve_to_one_authoritative_source():
    with pytest.raises(ReportNumberError, match="AMBIGUOUS_TOKEN"):
        render_bound_text("N={{n}}", {"n": {"display": "8", "source": ["a", "b"]}})


def test_typed_title_ordinals_do_not_allow_unbound_statistics():
    assert render_report_title("Table 1 SYN baseline") == "Table 1 SYN baseline"
    assert render_report_title("表1：基线特征") == "表1：基线特征"
    assert render_report_title("Report 2. SYN analysis") == "Report 2. SYN analysis"
    for hostile in ("Table 1 P=0.012", "Report 1 HR=0.51", "P=0.012", "Table 1.2"):
        with pytest.raises(ReportNumberError, match="UNBOUND_NUMBER"):
            render_report_title(hostile)
