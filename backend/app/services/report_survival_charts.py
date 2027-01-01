"""Controlled 300 DPI statistical charts derived only from a replayed F09 result."""

from __future__ import annotations

from io import BytesIO
from functools import lru_cache
import hashlib
import math

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib import font_manager
from matplotlib.ft2font import FT2Font
from matplotlib.text import Text
from PIL import Image

from app.services.survival_statistics import _digest


class SurvivalChartError(ValueError):
    pass


PALETTES = {
    "standard": ("#1665ad", "#dc7738"),
    "accessible": ("#0072b2", "#d55e00"),
    "monochrome": ("#222222", "#777777"),
}


def _is_cjk(char: str) -> bool:
    return "\u3400" <= char <= "\u9fff"


@lru_cache(maxsize=1)
def _cjk_font_path() -> str | None:
    for family in ("Noto Sans CJK SC", "PingFang SC", "Heiti SC",
                   "STHeiti", "Arial Unicode MS"):
        try:
            path = font_manager.findfont(family, fallback_to_default=False)
            font = FT2Font(path)
            if all(font.get_char_index(ord(char)) for char in "生–−（）"):
                return path
        except (OSError, ValueError):
            continue
    return None


def _chart_font(*labels: str):
    characters = {char for label in labels for char in label
                  if ord(char) > 127 and not char.isspace()}
    if not any(_is_cjk(char) for char in characters):
        return None
    path = _cjk_font_path()
    if path is None:
        raise SurvivalChartError("CJK_FONT_UNAVAILABLE")
    font = FT2Font(path)
    if any(not font.get_char_index(ord(char)) for char in characters):
        raise SurvivalChartError("CJK_GLYPH_UNAVAILABLE")
    return font_manager.FontProperties(fname=path)


def _resolve(result: dict, path: str):
    node = result
    for part in path.split("/"):
        node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def build_chart_assets(result: dict, spec: dict, catalog: dict) -> list[dict]:
    digest = spec.get("digest")
    if digest != f"sha256:{_digest({key: value for key, value in spec.items() if key != 'digest'})}":
        raise SurvivalChartError("CHART_SPEC_DIGEST_MISMATCH")
    if spec.get("result_id") != result["result_id"] or spec.get("version") != "f10-survival-chart-v1":
        raise SurvivalChartError("CHART_SOURCE_MISMATCH")
    if spec.get("style") not in PALETTES or [c["type"] for c in spec["charts"]] != [
            "km-risk", "cox-coefficients"]:
        raise SurvivalChartError("CHART_TYPE_MISMATCH")
    expected_axes = {"km_y_limits": [0, 1.05], "km_x_ticks": "automatic-time-v1",
                     "forest_x_scale": "log", "forest_reference_hr": 1,
                     "forest_x_ticks": "automatic-hr-v1"}
    if (spec.get("palette") != {"reference": PALETTES[spec["style"]][0],
                                "comparison": PALETTES[spec["style"]][1]} or
            spec.get("axes") != expected_axes or
            spec.get("risk_table_times") != result["risk_table"]["times"] or
            spec.get("legend") != [{"role": arm["role"], "path": f"arms/{index}/label"}
                                   for index, arm in enumerate(result["arms"])]):
        raise SurvivalChartError("CHART_RULES_MISMATCH")
    colors = (spec["palette"]["reference"], spec["palette"]["comparison"])
    zh = spec["locale"] == "zh"

    def bound(path: str):
        token = spec["bindings"].get(path)
        entry = catalog.get(token)
        value = _resolve(result, path) if not path.startswith("method/") else 0.95
        if (entry is None or entry.get("path") != path or
                entry.get("result_id") != result["result_id"] or
                entry.get("raw_value") != value):
            raise SurvivalChartError(f"CHART_UNBOUND_FIELD:{path}")
        return value, entry["display"]

    assets = []
    for chart in spec["charts"]:
        width, height = chart["width_inches"], chart["height_inches"]
        if not (0 < width <= 7 and 0 < height <= 7):
            raise SurvivalChartError("CHART_SIZE_INVALID")
        if chart["type"] == "km-risk":
            fig = Figure(figsize=(width, height), layout="constrained")
            FigureCanvasAgg(fig)
            grid = fig.add_gridspec(2, 1, height_ratios=[3.2, 1.2])
            ax = fig.add_subplot(grid[0])
            tax = fig.add_subplot(grid[1])
            curve_times = []
            for index, arm in enumerate(result["arms"]):
                name = bound(f"arms/{index}/label")[1]
                curve = arm["curve"]
                x = [0.0] + [bound(f"arms/{index}/curve/{j}/time")[0] for j in range(len(curve))]
                curve_times.extend(x)
                y = [1.0] + [bound(f"arms/{index}/curve/{j}/survival")[0] for j in range(len(curve))]
                lo = [1.0] + [bound(f"arms/{index}/curve/{j}/ci_lower")[0] for j in range(len(curve))]
                hi = [1.0] + [bound(f"arms/{index}/curve/{j}/ci_upper")[0] for j in range(len(curve))]
                ax.step(x, y, where="post", color=colors[index], label=name, linewidth=1.5)
                ax.fill_between(x, lo, hi, step="post", color=colors[index], alpha=.12)
                for j, point in enumerate(curve):
                    count, _ = bound(f"arms/{index}/curve/{j}/n_censored")
                    if count:
                        ax.plot([x[j + 1]], [y[j + 1]], marker="|", color=colors[index],
                                markersize=8, linestyle="None")
            ax.set_title(chart["title"])
            ax.set_ylabel("生存概率" if zh else "Survival probability")
            unit = bound("configuration/time_unit")[1]
            ax.set_xlabel(f"时间（{unit}）" if zh else f"Time ({unit})")
            ax.set_ylim(*spec["axes"]["km_y_limits"])
            ax.legend(loc="best", fontsize=7)
            ax.grid(alpha=.15)
            times = [bound(f"risk_table/times/{j}") for j in range(len(result["risk_table"]["times"]))]
            max_time = max([value for value, _ in times] + curve_times + [1.0])
            padding = max_time * .04
            ax.set_xlim(-padding, max_time + padding)
            ax.set_xticks([value for value, _ in times])
            tax.set_xlim(ax.get_xlim())
            tax.set_ylim(-.5, 4.8)
            tax.axis("off")
            for time, display in times:
                tax.text(time, 4.15, display, ha="center", va="center", fontsize=7)
            rows = []
            for i, arm in enumerate(result["risk_table"]["arms"]):
                name = bound(f"arms/{i}/label")[1]
                for field, heading in (("n_at_risk", "在险 N(t−)" if zh else "N(t−)"),
                                       ("n_at_risk_after", "在险 N(t+)" if zh else "N(t+)")):
                    values = [bound(f"risk_table/arms/{i}/entries/{j}/{field}")[1]
                              for j in range(len(arm["entries"]))]
                    rows.append((f"{name} {heading}", values))
            for row_index, (heading, values) in enumerate(rows):
                y = 3.25 - row_index
                tax.text(-.02, y, heading, transform=tax.get_yaxis_transform(),
                         ha="right", va="center", fontsize=7, clip_on=False)
                for (time, _), display in zip(times, values):
                    tax.text(time, y, display, ha="center", va="center", fontsize=7)
        else:
            fig = Figure(figsize=(width, height), layout="constrained")
            FigureCanvasAgg(fig)
            ax = fig.add_subplot(111)
            coeffs = result["cox"]["coefficients"]
            ax.axvline(spec["axes"]["forest_reference_hr"], color="#555555",
                       linestyle="--", linewidth=1)
            ax.set_xscale(spec["axes"]["forest_x_scale"])
            labels = []
            positive = []
            for i, coef in enumerate(coeffs):
                labels.append(bound(f"cox/coefficients/{i}/label")[1])
                if coef["status"] == "ok" and coef["hr"] is not None:
                    hr = bound(f"cox/coefficients/{i}/hr")[0]
                    low = bound(f"cox/coefficients/{i}/ci_lower")[0]
                    high = bound(f"cox/coefficients/{i}/ci_upper")[0]
                    bound(f"cox/coefficients/{i}/p_value")
                    if low <= 0 or hr <= 0 or high <= 0:
                        raise SurvivalChartError("CHART_HR_INVALID")
                    ax.errorbar(hr, i, xerr=[[hr - low], [high - hr]], fmt="o",
                                color=colors[0] if coef["is_arm_effect"] else colors[1], capsize=3)
                    ax.text(high * 1.07, i,
                            f"{bound(f'cox/coefficients/{i}/hr')[1]} "
                            f"[{bound(f'cox/coefficients/{i}/ci_lower')[1]}, "
                            f"{bound(f'cox/coefficients/{i}/ci_upper')[1]}]",
                            fontsize=7, va="center")
                    positive.extend([low, high])
                else:
                    ax.text(1.07, i, f"N/A ({bound(f'cox/coefficients/{i}/reason')[1]})",
                            fontsize=7, va="center")
            ax.set_yticks(range(len(labels)), labels=labels)
            ax.set_ylim(-.75, max(len(labels) - .25, .75))
            ax.invert_yaxis()
            xmin = min(positive + [1]) / 1.5
            xmax = max(positive + [1]) * 3
            ax.set_xlim(xmin, xmax)
            ax.set_title(chart["title"])
            ax.set_xlabel("调整后风险比（Wald 95% CI）" if zh else
                          "Adjusted hazard ratio (Wald 95% CI)")
            ax.grid(axis="x", alpha=.15)
        visible_text = fig.findobj(match=Text)
        font = _chart_font(*(text.get_text() for text in visible_text))
        if font is not None:
            for text in visible_text:
                text_font = text.get_fontproperties().copy()
                text_font.set_file(font.get_file())
                text.set_fontproperties(text_font)
        output = BytesIO()
        fig.savefig(output, format="png", dpi=300, metadata={"Software": "ICDE F10-R1b"})
        data = output.getvalue()
        image = Image.open(BytesIO(data)).convert("RGB")
        px = image.size
        if px[0] < math.ceil(300 * width) or px[1] < math.ceil(300 * height):
            raise SurvivalChartError("CHART_DPI_TOO_LOW")
        assets.append({"type": chart["type"], "title": chart["title"],
                       "caption": ("图 1. Kaplan–Meier 曲线、置信区间及在险表" if spec["locale"] == "zh" else
                                   "Figure 1. Kaplan–Meier curve, confidence intervals, and risk table")
                       if chart["type"] == "km-risk" else
                       ("图 2. 调整 Cox 系数森林图" if spec["locale"] == "zh" else
                        "Figure 2. Adjusted Cox coefficient forest plot"),
                       "data": data, "width_inches": width, "height_inches": height,
                       "width_px": px[0], "height_px": px[1],
                       "pixel_sha256": hashlib.sha256(image.tobytes()).hexdigest(),
                       "source_digest": spec["digest"]})
    return assets
