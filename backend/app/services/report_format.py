"""F10-R1a deterministic display formatting and source-bound prose validation."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Mapping, Any


class ReportNumberError(ValueError):
    """A report number cannot be traced to exactly one approved metric."""


TOKEN_RE = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")
UNBOUND_DIGIT_RE = re.compile(r"\d")
TITLE_ORDINAL_RE = re.compile(
    r"^(?P<ordinal>(?:(?:Table|Report)\s+|(?:表|报告)\s*)[1-9][0-9]{0,2})"
    r"(?P<tail>(?:[.:：、]\s*|\s+|$).*)$",
    re.IGNORECASE | re.DOTALL,
)


def format_report_number(value: int | float, kind: str) -> str:
    """Format an unrounded F06/F08 value under the approved f10-display-v1 policy."""
    if kind not in {"count", "percent", "description", "smd", "p"}:
        raise ReportNumberError("UNSUPPORTED_NUMBER_KIND")
    try:
        raw = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ReportNumberError("NONFINITE_NUMBER") from exc
    if not raw.is_finite():
        raise ReportNumberError("NONFINITE_NUMBER")
    if kind == "count":
        if raw != raw.to_integral_value() or raw < 0:
            raise ReportNumberError("INVALID_COUNT")
        return str(int(raw))
    if kind == "p":
        if raw < 0 or raw > 1:
            raise ReportNumberError("INVALID_P")
        if Decimal("0") < raw < Decimal("0.001"):
            return "<0.001"
    places = {"percent": "0.01", "description": "0.01", "smd": "0.001", "p": "0.001"}[kind]
    rounded = raw.quantize(Decimal(places), rounding=ROUND_HALF_UP)
    if rounded == 0:
        rounded = abs(rounded)
    return f"{rounded:.{2 if kind in ('percent', 'description') else 3}f}"


def format_survival_number(value: int | float, kind: str) -> str:
    """Approved R1b display; never turn a positive, nonzero estimate into zero."""
    if kind in {"count", "p"}:
        return format_report_number(value, kind)
    if kind not in {"time", "hr", "statistic", "probability"}:
        raise ReportNumberError("UNSUPPORTED_SURVIVAL_NUMBER_KIND")
    try:
        raw = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ReportNumberError("NONFINITE_NUMBER") from exc
    if not raw.is_finite() or (kind in {"time", "hr", "probability"} and raw < 0):
        raise ReportNumberError("INVALID_SURVIVAL_NUMBER")
    if kind == "probability" and raw > 1:
        raise ReportNumberError("INVALID_SURVIVAL_NUMBER")
    places = 2 if kind == "time" else 3
    rounded = raw.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    if raw > 0 and rounded == 0:
        # Three significant digits, with explicit exponent and no false zero.
        exponent = raw.adjusted()
        mantissa = (raw.scaleb(-exponent)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if mantissa == 10:
            mantissa = Decimal("1.00")
            exponent += 1
        return f"{mantissa:.2f}e{exponent:+d}"
    if rounded == 0:
        rounded = abs(rounded)
    return f"{rounded:.{places}f}"


def render_bound_text(template: str, catalog: Mapping[str, Mapping[str, Any]]) -> str:
    """Resolve only cataloged tokens, rejecting every free numeric literal."""
    if not isinstance(template, str) or len(template) > 30000:
        raise ReportNumberError("INVALID_BODY")
    stripped = TOKEN_RE.sub("", template)
    if "{{" in stripped or "}}" in stripped:
        raise ReportNumberError("UNKNOWN_TOKEN")
    if UNBOUND_DIGIT_RE.search(stripped):
        raise ReportNumberError("UNBOUND_NUMBER")

    def replace(match: re.Match[str]) -> str:
        token = match.group(1)
        entry = catalog.get(token)
        if entry is None:
            raise ReportNumberError("UNKNOWN_TOKEN")
        if not isinstance(entry.get("source"), str) or not entry["source"]:
            raise ReportNumberError("AMBIGUOUS_TOKEN")
        display = entry.get("display")
        if not isinstance(display, str) or not display:
            raise ReportNumberError("INVALID_TOKEN_DISPLAY")
        return display

    return TOKEN_RE.sub(replace, template)


def render_report_title(title: str) -> str:
    """Allow a typed document/table ordinal while keeping all statistical digits bound."""
    if not isinstance(title, str) or not title.strip() or len(title) > 255:
        raise ReportNumberError("INVALID_TITLE")
    if "{{" in title or "}}" in title:
        raise ReportNumberError("TITLE_TOKEN_UNSUPPORTED")
    match = TITLE_ORDINAL_RE.fullmatch(title)
    if match:
        return match.group("ordinal") + render_bound_text(match.group("tail"), {})
    return render_bound_text(title, {})
