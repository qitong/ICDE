"""Read-only F09-R1 Survival Analysis engine (KM, Greenwood log-log CI, Log-rank, Efron Cox, R-exact rank PH)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
import platform
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import scipy
from scipy.stats import chi2, norm, rankdata
from sqlalchemy.orm import Session

from app.models.cohort import CohortDateAdjudication, CohortDraft
from app.models.dataset import Dataset, DatasetType
from app.schemas.survival_result import (
    SurvivalArmRiskRow,
    SurvivalArmSummary,
    SurvivalConfiguration,
    SurvivalCovariateSpec,
    SurvivalCoxCoefficient,
    SurvivalCoxResult,
    SurvivalCurvePoint,
    SurvivalLogRankResult,
    SurvivalMedianEstimate,
    SurvivalMetricSummary,
    SurvivalPhTestResult,
    SurvivalPhTestRow,
    SurvivalRequestV1,
    SurvivalResultV1,
    SurvivalRiskEntry,
    SurvivalRiskTable,
    SurvivalSource,
)
from app.services.codebook_service import CodebookService, NON_NUMERIC_STRING_LITERALS
from app.services.cohort_compiler import (
    CohortValidationError,
    FREE_TEXT_DATA_TYPES,
    format_raw_cell_display,
    is_column_missing_cell,
)
from app.services.cohort_engine import CohortEngine


Z_975 = float(norm.ppf(0.975))
PH_ALPHA = 0.05
PH_WARNING_TEXT = (
    "比例风险 (PH) 假设检验存在 P < 0.05 信号，提示风险比可能随时间变化；"
    "请结合 KM 曲线形态与临床机制审慎解读。F09-R1 仅提供诊断与警示，不自动切换 RMST、不删除协变量且不改变原 estimand。"
)


def _reject(code: str, message: str, status_code: int = 422) -> None:
    raise CohortValidationError(code=code, message=f"{code}: {message}", status_code=status_code)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_finite_float(raw_val: Any, code: str, message: str) -> float:
    if isinstance(raw_val, (bool, np.bool_)) or raw_val is None:
        _reject(code, message)
    if isinstance(raw_val, (int, float, np.integer, np.floating)):
        fv = float(raw_val)
        if not math.isfinite(fv):
            _reject(code, message)
        return fv
    text = (format_raw_cell_display(raw_val) or "").strip()
    if not text or text.lower() in NON_NUMERIC_STRING_LITERALS:
        _reject(code, message)
    try:
        fv = float(text)
    except ValueError:
        _reject(code, message)
    if not math.isfinite(fv):
        _reject(code, message)
    return fv


def _clean_float(val: float) -> float:
    fv = float(val)
    if not math.isfinite(fv):
        raise ValueError("NON_FINITE_STATISTIC")
    return 0.0 if fv == 0.0 else fv


def _invert_step_half(points: Sequence[Tuple[float, float]]) -> Tuple[Optional[float], str]:
    """
    Invert a non-increasing right-continuous step function at 0.5 following R `survival:::findq`:
    1. Exact reach check FIRST: if `max(1 - S) < 0.5` (every finite value strictly > 0.5),
       immediately return `(None, "not_reached")` so near-0.5 curves (e.g. 0.50000001) are never
       promoted to a finite bound by tolerance.
    2. Strict jump below 0.5 at `t_first` -> `t_first`.
    3. Mid-curve 0.5 plateau `[t_first, t_next]` -> `(t_first + t_next) / 2`.
    4. Tail 0.5 plateau persisting through last observed time `t_max` -> `(t_first + t_max) / 2`.
    """
    if not points:
        return None, "not_reached"
    # Exact R survival:::findq first guard: if max(1 - S) < 0.5 -> NA (not_reached)
    if max(1.0 - y_val for _, y_val in points) < 0.5:
        return None, "not_reached"

    tol = math.sqrt(float(np.finfo(float).eps))
    t_max = points[-1][0]
    first_le: Optional[Tuple[float, float]] = None
    first_lt: Optional[Tuple[float, float]] = None
    for t_val, y_val in points:
        if first_le is None and y_val <= 0.5 + tol:
            first_le = (t_val, y_val)
        if first_lt is None and y_val < 0.5 - tol:
            first_lt = (t_val, y_val)
            break
    if first_le is None:
        return None, "not_reached"
    if abs(first_le[1] - 0.5) <= tol:
        right_end = first_lt[0] if first_lt is not None else t_max
        return _clean_float(0.5 * (first_le[0] + right_end)), "reached"
    return _clean_float(first_le[0]), "reached"


def compute_km_arm(
    arm: str,
    label: Optional[str],
    role: str,
    times: np.ndarray,
    events: np.ndarray,
) -> SurvivalArmSummary:
    """Compute exact right-censored KM curve, Greenwood log-log 95% CI, and plateau-midpoint median."""
    n_total = int(len(times))
    total_events = int(np.sum(events == 1))
    total_censored = n_total - total_events

    unique_times = sorted({float(t) for t in times.tolist()})
    curve: List[SurvivalCurvePoint] = []
    if not unique_times or unique_times[0] > 0.0:
        curve.append(
            SurvivalCurvePoint(
                time=0.0,
                n_at_risk=n_total,
                n_events=0,
                n_censored=0,
                n_at_risk_after=n_total,
                survival=1.0,
                se=0.0,
                ci_lower=1.0,
                ci_upper=1.0,
            )
        )

    surv = 1.0
    greenwood = 0.0
    for t_val in unique_times:
        n_at_risk = int(np.sum(times >= t_val))
        d_val = int(np.sum((times == t_val) & (events == 1)))
        c_val = int(np.sum((times == t_val) & (events == 0)))
        n_after = n_at_risk - d_val - c_val
        if d_val > 0:
            surv *= 1.0 - d_val / n_at_risk
            if n_at_risk > d_val:
                greenwood += d_val / (n_at_risk * (n_at_risk - d_val))
        if surv >= 1.0:
            surv = 1.0
            se_val = 0.0
            ci_lo = 1.0
            ci_hi = 1.0
        elif surv <= 0.0:
            surv = 0.0
            se_val = 0.0
            ci_lo = 0.0
            ci_hi = 0.0
        else:
            log_s = math.log(surv)
            se_val = surv * math.sqrt(greenwood)
            theta = math.log(-log_s)
            se_theta = math.sqrt(greenwood) / abs(log_s)
            ci_lo = min(1.0, max(0.0, math.exp(-math.exp(theta + Z_975 * se_theta))))
            ci_hi = min(1.0, max(0.0, math.exp(-math.exp(theta - Z_975 * se_theta))))
        curve.append(
            SurvivalCurvePoint(
                time=_clean_float(t_val),
                n_at_risk=n_at_risk,
                n_events=d_val,
                n_censored=c_val,
                n_at_risk_after=n_after,
                survival=_clean_float(surv),
                se=_clean_float(se_val),
                ci_lower=_clean_float(ci_lo),
                ci_upper=_clean_float(ci_hi),
            )
        )

    med_val, med_status = _invert_step_half([(pt.time, pt.survival) for pt in curve])
    lo_val, lo_status = _invert_step_half([(pt.time, pt.ci_lower) for pt in curve])
    hi_val, hi_status = _invert_step_half([(pt.time, pt.ci_upper) for pt in curve])

    median = SurvivalMedianEstimate(
        metric_id=f"survival/km/{arm}/median",
        value=med_val,
        ci_lower=lo_val,
        ci_upper=hi_val,
        status=med_status,  # type: ignore[arg-type]
        ci_lower_status=lo_status,  # type: ignore[arg-type]
        ci_upper_status=hi_status,  # type: ignore[arg-type]
    )
    return SurvivalArmSummary(
        arm=arm,
        label=label,
        role=role,  # type: ignore[arg-type]
        n=n_total,
        events=total_events,
        censored=total_censored,
        median=median,
        curve=curve,
    )


def default_risk_table_times(max_time: float) -> List[float]:
    """
    Generate deterministic, magnitude-aware, strictly increasing non-negative risk-table display
    times covering `max_time` without fixed-decimal rounding underflow on tiny/subnormal positive times.
    """
    if not math.isfinite(max_time) or max_time <= 0.0:
        return [0.0]
    max_clean = _clean_float(max_time)
    raw_step = max_clean / 5.0
    if not math.isfinite(raw_step) or raw_step <= 0.0:
        # Subnormal positive float (e.g. 5e-324): raw_step underflows to 0.0
        return [0.0, max_clean]

    exp10 = math.floor(math.log10(raw_step))
    magnitude = 10.0 ** exp10
    if not math.isfinite(magnitude) or magnitude <= 0.0:
        return [0.0, max_clean]

    normalized = raw_step / magnitude
    if normalized <= 1.0:
        nice_step = 1.0 * magnitude
    elif normalized <= 2.0:
        nice_step = 2.0 * magnitude
    elif normalized <= 2.5:
        nice_step = 2.5 * magnitude
    elif normalized <= 5.0:
        nice_step = 5.0 * magnitude
    else:
        nice_step = 10.0 * magnitude

    if not math.isfinite(nice_step) or nice_step <= 0.0:
        return [0.0, max_clean]

    ticks: List[float] = [0.0]
    for idx in range(1, 21):
        raw_val = idx * nice_step
        if not math.isfinite(raw_val):
            break
        val = _clean_float(float(f"{raw_val:.12g}"))
        if val >= max_clean:
            break
        if val > ticks[-1]:
            ticks.append(val)

    # Strict coverage check: never rely on `max_clean * (1 - 1e-9)` which rounds down on subnormals
    if ticks[-1] < max_clean:
        if len(ticks) <= 8:
            ticks.append(max_clean)
        else:
            ticks[-1] = max_clean
    return ticks


def compute_risk_table(
    grid_times: Sequence[float],
    arm_specs: Sequence[Tuple[str, Optional[str], str, np.ndarray, np.ndarray]],
) -> SurvivalRiskTable:
    """Compute N(t-), N(t+), exact-time, interval, and cumulative event/censor counts per display tick."""
    sorted_times = sorted({_clean_float(float(t)) for t in grid_times})
    rows: List[SurvivalArmRiskRow] = []
    for arm, label, role, times, events in arm_specs:
        entries: List[SurvivalRiskEntry] = []
        prev_t: Optional[float] = None
        for t_val in sorted_times:
            n_at_risk = int(np.sum(times >= t_val))
            n_after = int(np.sum(times > t_val))
            d_at = int(np.sum((times == t_val) & (events == 1)))
            c_at = int(np.sum((times == t_val) & (events == 0)))
            cum_d = int(np.sum((times <= t_val) & (events == 1)))
            cum_c = int(np.sum((times <= t_val) & (events == 0)))
            if prev_t is None:
                int_d = cum_d
                int_c = cum_c
            else:
                int_d = int(np.sum((times > prev_t) & (times <= t_val) & (events == 1)))
                int_c = int(np.sum((times > prev_t) & (times <= t_val) & (events == 0)))
            entries.append(
                SurvivalRiskEntry(
                    time=t_val,
                    n_at_risk=n_at_risk,
                    n_at_risk_after=n_after,
                    n_events_at_time=d_at,
                    n_censored_at_time=c_at,
                    cumulative_events=cum_d,
                    cumulative_censored=cum_c,
                    interval_events=int_d,
                    interval_censored=int_c,
                )
            )
            prev_t = t_val
        rows.append(SurvivalArmRiskRow(arm=arm, label=label, role=role, entries=entries))  # type: ignore[arg-type]
    return SurvivalRiskTable(times=sorted_times, arms=rows)


def compute_logrank(
    times: np.ndarray,
    events: np.ndarray,
    arm_is_comparison: np.ndarray,
    reference_arm: str,
    comparison_arm: str,
) -> SurvivalLogRankResult:
    """Two-arm unweighted (rho=0) two-sided log-rank test with exact tied-event hypergeometric variance."""
    metric_id = f"survival/logrank/{comparison_arm}_vs_{reference_arm}"
    obs_ref = int(np.sum((arm_is_comparison == 0) & (events == 1)))
    obs_comp = int(np.sum((arm_is_comparison == 1) & (events == 1)))
    observed_events = {reference_arm: obs_ref, comparison_arm: obs_comp}

    event_times = sorted({float(t) for t in times[events == 1].tolist()})
    if not event_times:
        return SurvivalLogRankResult(
            metric_id=metric_id,
            status="not_estimable",
            reason="no_events",
            observed_events=observed_events,
            expected_events={reference_arm: 0.0, comparison_arm: 0.0},
        )

    exp_ref = 0.0
    exp_comp = 0.0
    o_minus_e_comp = 0.0
    variance = 0.0

    for t_val in event_times:
        at_risk = times >= t_val
        n_ref = int(np.sum(at_risk & (arm_is_comparison == 0)))
        n_comp = int(np.sum(at_risk & (arm_is_comparison == 1)))
        n_tot = n_ref + n_comp
        is_event = (times == t_val) & (events == 1)
        d_ref = int(np.sum(is_event & (arm_is_comparison == 0)))
        d_comp = int(np.sum(is_event & (arm_is_comparison == 1)))
        d_tot = d_ref + d_comp
        e_ref_t = d_tot * n_ref / n_tot
        e_comp_t = d_tot * n_comp / n_tot
        exp_ref += e_ref_t
        exp_comp += e_comp_t
        o_minus_e_comp += d_comp - e_comp_t
        if n_tot > 1:
            variance += d_tot * (n_tot - d_tot) * n_ref * n_comp / (n_tot * n_tot * (n_tot - 1))

    expected_events = {reference_arm: _clean_float(exp_ref), comparison_arm: _clean_float(exp_comp)}
    if not math.isfinite(variance) or variance <= 1e-15:
        return SurvivalLogRankResult(
            metric_id=metric_id,
            status="not_estimable",
            reason="zero_variance",
            o_minus_e_comparison=_clean_float(o_minus_e_comp) if math.isfinite(o_minus_e_comp) else None,
            variance=0.0,
            observed_events=observed_events,
            expected_events=expected_events,
        )

    stat = (o_minus_e_comp * o_minus_e_comp) / variance
    p_val = float(chi2.sf(stat, 1))
    if not (math.isfinite(stat) and math.isfinite(p_val)):
        return SurvivalLogRankResult(
            metric_id=metric_id,
            status="not_estimable",
            reason="non_finite_estimate",
            observed_events=observed_events,
            expected_events=expected_events,
        )

    return SurvivalLogRankResult(
        metric_id=metric_id,
        status="ok",
        reason=None,
        chi2=_clean_float(stat),
        p_value=_clean_float(p_val),
        o_minus_e_comparison=_clean_float(o_minus_e_comp),
        variance=_clean_float(variance),
        observed_events=observed_events,
        expected_events=expected_events,
    )


@dataclass(frozen=True)
class DesignColumnMeta:
    metric_id: str
    term: str
    coefficient: str
    label: str
    is_arm_effect: bool
    reference_level: Optional[str]
    comparison_level: Optional[str]


def _efron_ll_score_info(
    times: np.ndarray,
    events: np.ndarray,
    x_mat: np.ndarray,
    beta: np.ndarray,
) -> Tuple[float, np.ndarray, np.ndarray]:
    """Exact Efron partial log-likelihood, score vector, and observed information matrix."""
    p = len(beta)
    eta = x_mat @ beta
    if not np.all(np.isfinite(eta)):
        raise FloatingPointError("NON_FINITE_ETA")

    unique_event_times = sorted({float(t) for t in times[events == 1].tolist()})
    ll = 0.0
    score = np.zeros(p, dtype=float)
    info = np.zeros((p, p), dtype=float)

    for t_val in unique_event_times:
        risk = times >= t_val
        death = (times == t_val) & (events == 1)
        d_count = int(np.sum(death))
        eta_risk = eta[risk]
        shift = float(np.max(eta_risk))
        rw = np.exp(eta_risk - shift)
        dw = np.exp(eta[death] - shift)
        rx = x_mat[risk]
        dx = x_mat[death]

        r0 = float(np.sum(rw))
        d0 = float(np.sum(dw))
        r1 = np.sum(rw[:, None] * rx, axis=0)
        d1 = np.sum(dw[:, None] * dx, axis=0)
        r2 = np.einsum("i,ij,ik->jk", rw, rx, rx)
        d2 = np.einsum("i,ij,ik->jk", dw, dx, dx)

        ll += float(np.sum(eta[death] - shift))
        score += np.sum(dx, axis=0)

        for j in range(d_count):
            frac = j / d_count
            den = r0 - frac * d0
            if den <= 0.0 or not math.isfinite(den):
                raise FloatingPointError("NON_POSITIVE_RISK_DENOMINATOR")
            mean_x = (r1 - frac * d1) / den
            ll -= math.log(den)
            score -= mean_x
            info += (r2 - frac * d2) / den - np.outer(mean_x, mean_x)

    return ll, score, info


def _build_not_estimable_cox_and_ph(
    reason: str,
    analysis_set_n: int,
    model_set_n: int,
    missing_covariate_count: int,
    missing_covariate_columns: List[str],
    events_in_model: int,
    col_metas: Sequence[DesignColumnMeta],
    term_groups: Sequence[Tuple[str, str, List[int]]],
) -> Tuple[SurvivalCoxResult, SurvivalPhTestResult]:
    cox_coeffs = [
        SurvivalCoxCoefficient(
            metric_id=meta.metric_id,
            term=meta.term,
            coefficient=meta.coefficient,
            label=meta.label,
            is_arm_effect=meta.is_arm_effect,
            reference_level=meta.reference_level,
            comparison_level=meta.comparison_level,
            status="not_estimable",
            reason=reason,
        )
        for meta in col_metas
    ]
    ph_reason = f"cox_not_estimable:{reason}"
    ph_coeffs = [
        SurvivalPhTestRow(
            metric_id=f"survival/ph/coef/{meta.coefficient}",
            scope="coefficient",
            term=meta.term,
            coefficient=meta.coefficient,
            label=meta.label,
            df=1,
            warning=False,
            status="not_estimable",
            reason=ph_reason,
        )
        for meta in col_metas
    ]
    ph_terms = [
        SurvivalPhTestRow(
            metric_id=f"survival/ph/term/{term_name}",
            scope="term",
            term=term_name,
            coefficient=None,
            label=term_label,
            df=max(1, len(indices)),
            warning=False,
            status="not_estimable",
            reason=ph_reason,
        )
        for term_name, term_label, indices in term_groups
    ]
    ph_global = SurvivalPhTestRow(
        metric_id="survival/ph/global",
        scope="global",
        term="GLOBAL",
        coefficient=None,
        label="GLOBAL",
        df=max(1, len(col_metas)),
        warning=False,
        status="not_estimable",
        reason=ph_reason,
    )
    cox = SurvivalCoxResult(
        status="not_estimable",
        reason=reason,
        analysis_set_n=analysis_set_n,
        model_set_n=model_set_n,
        missing_covariate_count=missing_covariate_count,
        missing_covariate_columns=missing_covariate_columns,
        events_in_model=events_in_model,
        coefficients=cox_coeffs,
    )
    ph = SurvivalPhTestResult(
        status="not_estimable",
        reason=ph_reason,
        warning=False,
        warning_message=None,
        coefficients=ph_coeffs,
        terms=ph_terms,
        global_test=ph_global,
    )
    return cox, ph


def fit_efron_cox_and_rank_ph(
    times: np.ndarray,
    events: np.ndarray,
    x_mat: np.ndarray,
    col_metas: Sequence[DesignColumnMeta],
    term_groups: Sequence[Tuple[str, str, List[int]]],
    *,
    analysis_set_n: int,
    max_iter: int = 60,
) -> Tuple[SurvivalCoxResult, SurvivalPhTestResult]:
    """
    Fit unpenalized Efron Cox regression via damped Newton-Raphson and compute
    exact R survival 3.8-12 `cox.zph(..., transform="rank", terms=FALSE, global=TRUE)`
    per-coefficient, per-term, and GLOBAL score tests.
    """
    n_obs, p = x_mat.shape
    events_in_model = int(np.sum(events == 1))

    def fail(reason: str) -> Tuple[SurvivalCoxResult, SurvivalPhTestResult]:
        return _build_not_estimable_cox_and_ph(
            reason=reason,
            analysis_set_n=analysis_set_n,
            model_set_n=n_obs,
            missing_covariate_count=0,
            missing_covariate_columns=[],
            events_in_model=events_in_model,
            col_metas=col_metas,
            term_groups=term_groups,
        )

    if events_in_model == 0:
        return fail("zero_events_in_arm")

    # Rank-deficiency check on centered design matrix
    mu = np.mean(x_mat, axis=0)
    x_centered = x_mat - mu
    sigma = np.std(x_centered, axis=0)
    if np.any(sigma <= 1e-12) or int(np.linalg.matrix_rank(x_centered)) < p:
        return fail("rank_deficient_design_matrix")

    x_std = x_centered / sigma
    beta_s = np.zeros(p, dtype=float)
    converged = False
    iters_used = 0

    try:
        for iteration in range(1, max_iter + 1):
            iters_used = iteration
            ll, score, info = _efron_ll_score_info(times, events, x_std, beta_s)
            if not (math.isfinite(ll) and np.all(np.isfinite(score)) and np.all(np.isfinite(info))):
                return fail("non_finite_estimate")
            max_grad = float(np.max(np.abs(score)))
            if max_grad < 1e-12:
                converged = True
                break

            eigs = np.linalg.eigvalsh(info)
            if not np.all(np.isfinite(eigs)) or eigs[-1] <= 0.0:
                return fail("singular_information_matrix")
            if eigs[0] <= 1e-13 * max(1.0, float(eigs[-1])):
                if float(np.max(np.abs(beta_s))) > 6.0 or float(np.max(np.abs(x_std @ beta_s))) > 18.0:
                    return fail("complete_or_quasi_complete_separation")
                return fail("singular_information_matrix")

            step = np.linalg.solve(info, score)
            if not np.all(np.isfinite(step)):
                return fail("singular_information_matrix")
            max_step = float(np.max(np.abs(step)))
            if max_step > 5.0:
                step = step * (5.0 / max_step)

            scale = 1.0
            accepted = False
            while scale >= 2.0 ** -30:
                cand = beta_s + scale * step
                try:
                    ll_cand, _, _ = _efron_ll_score_info(times, events, x_std, cand)
                except FloatingPointError:
                    scale *= 0.5
                    continue
                if math.isfinite(ll_cand) and ll_cand >= ll - 1e-12:
                    beta_s = cand
                    accepted = True
                    break
                scale *= 0.5

            if not accepted:
                if float(np.max(np.abs(beta_s))) > 8.0:
                    return fail("complete_or_quasi_complete_separation")
                return fail("non_convergence")

            if float(np.max(np.abs(beta_s))) > 18.0 or float(np.max(np.abs(x_std @ beta_s))) > 35.0:
                return fail("complete_or_quasi_complete_separation")
    except FloatingPointError:
        return fail("complete_or_quasi_complete_separation")

    beta = beta_s / sigma

    # Polish in original coordinates (up to 6 steps) ONLY when main loop converged
    try:
        if converged:
            for _ in range(6):
                ll, score, info = _efron_ll_score_info(times, events, x_mat, beta)
                if float(np.max(np.abs(score))) < 1e-13:
                    break
                eigs = np.linalg.eigvalsh(info)
                if eigs[0] <= 1e-13 * max(1.0, float(eigs[-1])):
                    break
                delta = np.linalg.solve(info, score)
                cand = beta + delta
                ll_cand, score_cand, _ = _efron_ll_score_info(times, events, x_mat, cand)
                if math.isfinite(ll_cand) and float(np.max(np.abs(score_cand))) <= float(np.max(np.abs(score))):
                    beta = cand
                    if float(np.max(np.abs(score_cand))) < 1e-12:
                        break
                else:
                    break
        ll, score, info = _efron_ll_score_info(times, events, x_mat, beta)
    except FloatingPointError:
        return fail("complete_or_quasi_complete_separation")

    max_grad = float(np.max(np.abs(score)))
    if not converged or max_grad > 1e-8:
        if float(np.max(np.abs(beta * sigma))) > 10.0 or float(np.max(np.abs((x_mat - mu) @ beta))) > 20.0:
            return fail("complete_or_quasi_complete_separation")
        return fail("non_convergence")

    eigs = np.linalg.eigvalsh(info)
    if not np.all(np.isfinite(eigs)) or eigs[0] <= 0.0 or (eigs[-1] / eigs[0]) > 1e12:
        if float(np.max(np.abs(beta * sigma))) > 8.0:
            return fail("complete_or_quasi_complete_separation")
        return fail("singular_information_matrix")

    cov_mat = np.linalg.inv(info)
    diag_cov = np.diag(cov_mat)
    if not np.all(np.isfinite(diag_cov)) or np.any(diag_cov <= 0.0):
        return fail("singular_information_matrix")

    se = np.sqrt(diag_cov)
    if np.any(se * sigma > 1e4) or np.any(np.abs(beta * sigma) > 15.0):
        return fail("complete_or_quasi_complete_separation")

    # Assemble Cox coefficients with Wald 95% CI and two-sided Wald P
    cox_coeffs: List[SurvivalCoxCoefficient] = []
    for idx, meta in enumerate(col_metas):
        b_i = float(beta[idx])
        se_i = float(se[idx])
        z_i = b_i / se_i
        p_i = float(2.0 * norm.sf(abs(z_i)))
        try:
            hr_i = math.exp(b_i)
            ci_lo_i = math.exp(b_i - Z_975 * se_i)
            ci_hi_i = math.exp(b_i + Z_975 * se_i)
        except OverflowError:
            return fail("complete_or_quasi_complete_separation")
        if not all(math.isfinite(v) for v in (b_i, se_i, z_i, p_i, hr_i, ci_lo_i, ci_hi_i)):
            return fail("non_finite_estimate")
        cox_coeffs.append(
            SurvivalCoxCoefficient(
                metric_id=meta.metric_id,
                term=meta.term,
                coefficient=meta.coefficient,
                label=meta.label,
                is_arm_effect=meta.is_arm_effect,
                reference_level=meta.reference_level,
                comparison_level=meta.comparison_level,
                beta=_clean_float(b_i),
                se=_clean_float(se_i),
                hr=_clean_float(hr_i),
                ci_lower=_clean_float(ci_lo_i),
                ci_upper=_clean_float(ci_hi_i),
                z_value=_clean_float(z_i),
                p_value=_clean_float(p_i),
                status="ok",
                reason=None,
            )
        )

    cox_result = SurvivalCoxResult(
        status="ok",
        reason=None,
        analysis_set_n=analysis_set_n,
        model_set_n=n_obs,
        missing_covariate_count=0,
        missing_covariate_columns=[],
        events_in_model=events_in_model,
        max_abs_gradient=_clean_float(max_grad),
        iterations=iters_used,
        coefficients=cox_coeffs,
    )

    ph_result = _compute_rank_ph_from_fit(
        times=times,
        events=events,
        x_mat=x_mat,
        beta=beta,
        col_metas=col_metas,
        term_groups=term_groups,
    )
    return cox_result, ph_result


def _compute_rank_ph_from_fit(
    times: np.ndarray,
    events: np.ndarray,
    x_mat: np.ndarray,
    beta: np.ndarray,
    col_metas: Sequence[DesignColumnMeta],
    term_groups: Sequence[Tuple[str, str, List[int]]],
) -> SurvivalPhTestResult:
    """
    Exact R survival 3.8-12 `cox.zph(fit, transform="rank", terms=FALSE, global=TRUE)` score test.
    Uses average ranks across ALL N observation times (events + censorings), centered at the mean
    rank of event times, with Efron tied-event Schoenfeld residual sums and Schur-complement
    effective information matrix W = H_tt - H_tb @ H_bb^{-1} @ H_bt.
    """
    p = len(beta)
    ranks_all = rankdata(times, method="average")
    event_mask = events == 1
    unique_event_times = sorted({float(t) for t in times[event_mask].tolist()})
    g_mean = float(np.mean(ranks_all[event_mask]))

    eta = x_mat @ beta
    u_theta = np.zeros(p, dtype=float)
    h_bb = np.zeros((p, p), dtype=float)
    h_bt = np.zeros((p, p), dtype=float)
    h_tt = np.zeros((p, p), dtype=float)

    for t_val in unique_event_times:
        risk = times >= t_val
        death = (times == t_val) & event_mask
        d_count = int(np.sum(death))
        g_val = float(ranks_all[death][0]) - g_mean

        eta_risk = eta[risk]
        shift = float(np.max(eta_risk))
        rw = np.exp(eta_risk - shift)
        dw = np.exp(eta[death] - shift)
        rx = x_mat[risk]
        dx = x_mat[death]

        r0 = float(np.sum(rw))
        d0 = float(np.sum(dw))
        r1 = np.sum(rw[:, None] * rx, axis=0)
        d1 = np.sum(dw[:, None] * dx, axis=0)
        r2 = np.einsum("i,ij,ik->jk", rw, rx, rx)
        d2 = np.einsum("i,ij,ik->jk", dw, dx, dx)

        s_k = np.sum(dx, axis=0).copy()
        i_k = np.zeros((p, p), dtype=float)
        for j in range(d_count):
            frac = j / d_count
            den = r0 - frac * d0
            mean_x = (r1 - frac * d1) / den
            s_k -= mean_x
            i_k += (r2 - frac * d2) / den - np.outer(mean_x, mean_x)

        u_theta += g_val * s_k
        h_bb += i_k
        h_bt += g_val * i_k
        h_tt += (g_val * g_val) * i_k

    # Schur complement W = H_tt - H_bt^T @ H_bb^{-1} @ H_bt
    try:
        w_mat = h_tt - h_bt.T @ np.linalg.solve(h_bb, h_bt)
        w_mat = 0.5 * (w_mat + w_mat.T)
    except np.linalg.LinAlgError:
        w_mat = np.full((p, p), np.nan)

    def _score_row(
        metric_id: str,
        scope: str,
        term: str,
        coefficient: Optional[str],
        label: str,
        indices: Sequence[int],
    ) -> SurvivalPhTestRow:
        df_val = len(indices)
        u_sub = u_theta[list(indices)]
        w_sub = w_mat[np.ix_(indices, indices)]
        if not (np.all(np.isfinite(u_sub)) and np.all(np.isfinite(w_sub))):
            return SurvivalPhTestRow(
                metric_id=metric_id,
                scope=scope,  # type: ignore[arg-type]
                term=term,
                coefficient=coefficient,
                label=label,
                df=df_val,
                status="not_estimable",
                reason="singular_ph_information",
            )
        eigs = np.linalg.eigvalsh(w_sub)
        if eigs[-1] <= 1e-15 or eigs[0] <= 1e-12 * max(1.0, float(eigs[-1])):
            return SurvivalPhTestRow(
                metric_id=metric_id,
                scope=scope,  # type: ignore[arg-type]
                term=term,
                coefficient=coefficient,
                label=label,
                df=df_val,
                status="not_estimable",
                reason="singular_ph_information",
            )
        try:
            stat_val = float(u_sub @ np.linalg.solve(w_sub, u_sub))
        except np.linalg.LinAlgError:
            return SurvivalPhTestRow(
                metric_id=metric_id,
                scope=scope,  # type: ignore[arg-type]
                term=term,
                coefficient=coefficient,
                label=label,
                df=df_val,
                status="not_estimable",
                reason="singular_ph_information",
            )
        if stat_val < 0.0 and stat_val > -1e-12:
            stat_val = 0.0
        if not math.isfinite(stat_val) or stat_val < 0.0:
            return SurvivalPhTestRow(
                metric_id=metric_id,
                scope=scope,  # type: ignore[arg-type]
                term=term,
                coefficient=coefficient,
                label=label,
                df=df_val,
                status="not_estimable",
                reason="non_finite_estimate",
            )
        p_val = float(chi2.sf(stat_val, df_val))
        if not math.isfinite(p_val):
            return SurvivalPhTestRow(
                metric_id=metric_id,
                scope=scope,  # type: ignore[arg-type]
                term=term,
                coefficient=coefficient,
                label=label,
                df=df_val,
                status="not_estimable",
                reason="non_finite_estimate",
            )
        # Strict threshold: P < 0.05 triggers warning; exact P == 0.05 does NOT trigger warning.
        warn = bool(p_val < PH_ALPHA)
        return SurvivalPhTestRow(
            metric_id=metric_id,
            scope=scope,  # type: ignore[arg-type]
            term=term,
            coefficient=coefficient,
            label=label,
            df=df_val,
            chi2=_clean_float(stat_val),
            p_value=_clean_float(p_val),
            warning=warn,
            status="ok",
            reason=None,
        )

    ph_coeffs = [
        _score_row(
            metric_id=f"survival/ph/coef/{meta.coefficient}",
            scope="coefficient",
            term=meta.term,
            coefficient=meta.coefficient,
            label=meta.label,
            indices=[idx],
        )
        for idx, meta in enumerate(col_metas)
    ]
    ph_terms = [
        _score_row(
            metric_id=f"survival/ph/term/{term_name}",
            scope="term",
            term=term_name,
            coefficient=None,
            label=term_label,
            indices=indices,
        )
        for term_name, term_label, indices in term_groups
    ]
    ph_global = _score_row(
        metric_id="survival/ph/global",
        scope="global",
        term="GLOBAL",
        coefficient=None,
        label="GLOBAL",
        indices=list(range(p)),
    )

    all_rows = [*ph_coeffs, *ph_terms, ph_global]
    any_ok = any(row.status == "ok" for row in all_rows)
    any_warning = any(row.status == "ok" and row.warning for row in all_rows)

    return SurvivalPhTestResult(
        status="ok" if any_ok else "not_estimable",
        reason=None if any_ok else "singular_ph_information",
        warning=any_warning,
        warning_message=PH_WARNING_TEXT if any_warning else None,
        coefficients=ph_coeffs,
        terms=ph_terms,
        global_test=ph_global,
    )


def _validate_confirmed_cohort(
    db: Session,
    dataset: Dataset,
    request: SurvivalRequestV1,
    ctx_subject_ids: Sequence[str],
) -> str:
    """Validate optional confirmed F06 cohort binding without mutating any DB or file state."""
    draft = (
        db.query(CohortDraft)
        .filter(CohortDraft.id == request.cohort_draft_id, CohortDraft.project_id == request.project_id)
        .first()
    )
    if draft is None:
        _reject("COHORT_NOT_FOUND", "指定的已确认队列不存在或不属于当前项目", status_code=404)
    if (
        draft.status != "confirmed"
        or not draft.confirmed_at
        or draft.confirmed_dataset_id != dataset.id
    ):
        _reject("CONFIRMED_COHORT_REQUIRED", "仅允许绑定已确认且指向当前分析数据集的 F06 队列")
    if (
        dataset.type != DatasetType.DERIVED
        or dataset.source_dataset_id != draft.dataset_id
        or dataset.script_id != draft.confirmed_script_id
        or dataset.is_stale
    ):
        _reject("COHORT_LINEAGE_MISMATCH", "所选数据集与已确认队列血缘不一致或已过期")
    if draft.subject_key != request.subject_id_column:
        _reject("COHORT_SUBJECT_KEY_MISMATCH", "受试者主键列与已确认队列不一致")

    source_dataset = (
        db.query(Dataset)
        .filter(Dataset.id == draft.dataset_id, Dataset.project_id == request.project_id)
        .first()
    )
    if source_dataset is None:
        _reject("DATASET_NOT_FOUND", "队列源数据集不存在", status_code=404)

    source_ctx = CohortEngine.load_context(
        db,
        source_dataset,
        file_id=draft.file_id,
        explicit_subject_key=draft.subject_key,
    )
    adjs = (
        db.query(CohortDateAdjudication)
        .filter(
            CohortDateAdjudication.draft_id == draft.id,
            CohortDateAdjudication.project_id == request.project_id,
        )
        .order_by(CohortDateAdjudication.step_id, CohortDateAdjudication.subject_id)
        .all()
    )
    consort, _ = CohortEngine.evaluate_consort(source_ctx, draft.criteria_json or [], adjudications=adjs)
    if consort.total_pending_adjudication_count or not consort.conservation_holds:
        _reject("COHORT_NOT_READY", "关联队列存在未完成裁定或守恒异常")
    if len(ctx_subject_ids) != consort.n_final or set(ctx_subject_ids) != set(consort.final_subject_ids):
        _reject("COHORT_MEMBERSHIP_MISMATCH", "分析集受试者成员与已确认队列不一致")
    return draft.id


ColumnNumericMode = Literal["lexical", "exact_numeric", "float64"]


def _column_numeric_mode(
    file_path: Path,
    col_name: str,
    effective_data_type: str,
    series_dtype: Any = None,
) -> ColumnNumericMode:
    """
    Classify the physical/governed numeric representation of `col_name`:
    - `"exact_numeric"`: Parquet integer/decimal columns and CSV/Excel numeric columns -> exact
      `Decimal` normalization preserving full arbitrary precision (no binary64 rounding!).
    - `"float64"`: Parquet floating-point columns, SAS/XPT IEEE-754 double columns, and pandas
      floating-point columns -> exact representability and binary64 collision checks.
    - `"lexical"`: CSV/Excel categorical/ordinal/string columns -> exact trimmed string literals.
    """
    suffix = file_path.suffix.lower()
    if suffix == ".parquet":
        import pyarrow as pa
        import pyarrow.parquet as pq

        schema = pq.read_schema(file_path)
        idx = schema.get_field_index(col_name)
        if idx >= 0:
            ftype = schema.field(idx).type
            if pa.types.is_integer(ftype) or pa.types.is_decimal(ftype):
                return "exact_numeric"
            if pa.types.is_floating(ftype):
                return "float64"
    elif suffix in (".xpt", ".sas7bdat"):
        import pyreadstat

        reader = pyreadstat.read_xport if suffix == ".xpt" else pyreadstat.read_sas7bdat
        _, meta = reader(str(file_path), metadataonly=True)
        if meta.readstat_variable_types.get(col_name) == "double":
            return "float64"
    if series_dtype is not None and pd.api.types.is_float_dtype(series_dtype):
        return "float64"
    if effective_data_type == "numeric":
        return "exact_numeric"
    return "lexical"


def _decimal_lossless_parts(dec: Decimal) -> Optional[Tuple[int, str, int]]:
    """
    Extract lossless `(sign, trimmed_digits, adjusted_exponent)` from a finite `Decimal` purely via
    `as_tuple()` without ever calling `Decimal.normalize()` or context-precision-limited operations.
    Returns `(0, "0", 0)` for any signed/scaled zero (`0`, `-0.00`, `0e5`), or `None` if non-finite.
    """
    tup = dec.as_tuple()
    if not isinstance(tup.exponent, int):
        return None
    digits = tup.digits
    start = 0
    n_digits = len(digits)
    while start < n_digits and digits[start] == 0:
        start += 1
    if start == n_digits:
        return (0, "0", 0)
    end = n_digits
    while end > start and digits[end - 1] == 0:
        end -= 1
    trailing_zeros = n_digits - end
    trimmed = "".join(str(d) for d in digits[start:end])
    adj_exp = tup.exponent + trailing_zeros
    return (int(tup.sign), trimmed, adj_exp)


def _canonicalize_decimal_exact(text: str) -> Optional[str]:
    """
    Parse `text` as an arbitrary-precision finite Decimal and return a 100% lossless canonical key.
    Preserves all significant digits (beyond 28-digit Decimal context, 38-digit decimal128, or 100+
    digits) while equating numerically equivalent trailing-zero / signed-zero / exponent forms.
    """
    if not text or text.lower() in NON_NUMERIC_STRING_LITERALS:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    parts = _decimal_lossless_parts(dec)
    if parts is None:
        return None
    sign, trimmed, adj_exp = parts
    if trimmed == "0":
        return "0"
    sign_prefix = "-" if sign else ""
    return f"{sign_prefix}{trimmed}e{adj_exp}"


def _canonicalize_sap_code(
    raw_code: str,
    *,
    numeric_mode: ColumnNumericMode,
    strict_sap_declaration: bool = False,
) -> str:
    """
    Canonicalize a SAP code or cell string under the column's physical/governed mode.
    - `"lexical"`: exact stripped string literal.
    - `"exact_numeric"`: 100% lossless arbitrary-precision Decimal canonical key (never rounds!).
    - `"float64"`: validates representability on declared SAP codes (rejecting e.g. >2^53 integers
      that lose precision in IEEE-754 double) and canonicalizes to binary64 key matching pandas/pyarrow.
    """
    text = raw_code.strip()
    if numeric_mode == "lexical" or not text:
        return text

    if numeric_mode == "exact_numeric":
        exact = _canonicalize_decimal_exact(text)
        return exact if exact is not None else text

    # numeric_mode == "float64"
    if text.lower() in NON_NUMERIC_STRING_LITERALS:
        return text
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return text
    parts = _decimal_lossless_parts(dec)
    if parts is None:
        return text
    _, trimmed, _ = parts
    try:
        fv = float(dec)
    except OverflowError:
        if strict_sap_declaration:
            _reject("UNREPRESENTABLE_NUMERIC_CODE", "SAP 声明编码超出浮点列 float64 表示范围")
        return text
    if not math.isfinite(fv):
        if strict_sap_declaration:
            _reject("UNREPRESENTABLE_NUMERIC_CODE", "SAP 声明编码超出浮点列 float64 表示范围")
        return text
    if strict_sap_declaration:
        if fv == 0.0 and trimmed != "0":
            _reject(
                "UNREPRESENTABLE_NUMERIC_CODE",
                "SAP 声明非零编码在物理 float64 列下溢为零，已按合同阻断",
            )
        orig_key = _canonicalize_decimal_exact(text)
        roundtrip_key = _canonicalize_decimal_exact(repr(fv))
        if orig_key is None or roundtrip_key is None or roundtrip_key != orig_key:
            _reject(
                "UNREPRESENTABLE_NUMERIC_CODE",
                "SAP 声明编码在物理 float64 列无法无歧义精确往返表示，已按合同阻断",
            )
    if fv == 0.0:
        return "0"
    if fv.is_integer():
        return str(int(fv))
    return repr(fv)


def _resolve_disjoint_sap_codes(
    code_a: str,
    code_b: str,
    *,
    numeric_mode: ColumnNumericMode,
    collision_code: str,
    collision_message: str,
) -> Tuple[str, str]:
    """Ensure two declared SAP codes are safely representable and cannot collide under the column mode."""
    canon_a = _canonicalize_sap_code(code_a, numeric_mode=numeric_mode, strict_sap_declaration=True)
    canon_b = _canonicalize_sap_code(code_b, numeric_mode=numeric_mode, strict_sap_declaration=True)
    if canon_a == canon_b:
        _reject(collision_code, collision_message)
    return canon_a, canon_b


def build_survival_result(
    db: Session,
    dataset: Dataset,
    request: SurvivalRequestV1,
) -> SurvivalResultV1:
    """Validate explicit SAP survival configuration and compute aggregate-only SurvivalResultV1."""
    ctx = CohortEngine.load_context(
        db,
        dataset,
        file_id=request.file_id,
        explicit_subject_key=request.subject_id_column,
    )
    specs = ctx.column_specs

    cohort_id: Optional[str] = None
    if request.cohort_draft_id is not None:
        cohort_id = _validate_confirmed_cohort(db, dataset, request, ctx.subject_ids)

    # Validate column existence & allowable clinical/data types (no free-text / date for numeric/status/arm)
    for col_label, col_name in (
        ("arm_column", request.arm_column),
        ("time_column", request.time_column),
        ("status_column", request.status_column),
    ):
        if col_name not in specs:
            _reject("UNKNOWN_COLUMN", f"列 '{col_label}' 在当前数据文件中不存在")
        col_spec = specs[col_name]
        if col_spec.clinical_role == "primary_key":
            _reject("INVALID_COLUMN_ROLE", f"列 '{col_label}' 不可为主键列")
        if col_spec.effective_data_type in FREE_TEXT_DATA_TYPES or col_spec.effective_data_type == "date":
            _reject("INVALID_COLUMN_TYPE", f"列 '{col_label}' 不允许使用自由文本或日期类型")

    if specs[request.time_column].effective_data_type == "identifier":
        _reject("INVALID_TIME_COLUMN_TYPE", "时长列不可为标识符类型")

    for cov in request.covariates:
        if cov.column_name not in specs:
            _reject("UNKNOWN_COVARIATE_COLUMN", f"协变量列 '{cov.column_name}' 不存在")
        cov_spec = specs[cov.column_name]
        if cov_spec.clinical_role == "primary_key":
            _reject("INVALID_COVARIATE_ROLE", "协变量不可为主键列")
        if cov_spec.effective_data_type in FREE_TEXT_DATA_TYPES or cov_spec.effective_data_type in ("date", "identifier"):
            _reject("INVALID_COVARIATE_TYPE", f"协变量 '{cov.column_name}' 仅支持结构化数值或分类列")
        if cov.kind == "numeric" and cov_spec.effective_data_type != "numeric":
            _reject("INCOMPATIBLE_COVARIATE_KIND", f"协变量 '{cov.column_name}' 在字典中不是数值类型")

    n_rows = len(ctx.subject_ids)
    if n_rows == 0:
        _reject("EMPTY_ANALYSIS_SET", "分析集为空")

    arm_spec = specs[request.arm_column]
    time_spec = specs[request.time_column]
    status_spec = specs[request.status_column]

    ds_file_path = Path(ctx.ds_file.file_path)
    arm_numeric_mode = _column_numeric_mode(
        ds_file_path,
        request.arm_column,
        arm_spec.effective_data_type,
        series_dtype=ctx.df[request.arm_column].dtype,
    )
    status_numeric_mode = _column_numeric_mode(
        ds_file_path,
        request.status_column,
        status_spec.effective_data_type,
        series_dtype=ctx.df[request.status_column].dtype,
    )

    canon_ref_arm, canon_comp_arm = _resolve_disjoint_sap_codes(
        request.reference_arm,
        request.comparison_arm,
        numeric_mode=arm_numeric_mode,
        collision_code="AMBIGUOUS_EQUIVALENT_ARM_CODES",
        collision_message="参照臂与比较臂编码在当前列表示下等价冲突，已按合同阻断",
    )
    canon_event_code, canon_censor_code = _resolve_disjoint_sap_codes(
        request.event_code,
        request.censor_code,
        numeric_mode=status_numeric_mode,
        collision_code="AMBIGUOUS_EQUIVALENT_STATUS_CODES",
        collision_message="事件码与删失码在当前列表示下数值/规范化等价冲突，已按合同阻断",
    )

    raw_arms = ctx.df[request.arm_column].tolist()
    raw_times = ctx.df[request.time_column].tolist()
    raw_statuses = ctx.df[request.status_column].tolist()

    arm_is_comp = np.zeros(n_rows, dtype=int)
    times_arr = np.zeros(n_rows, dtype=float)
    events_arr = np.zeros(n_rows, dtype=int)

    n_ref = 0
    n_comp = 0

    for idx in range(n_rows):
        # Arm check (strictly two declared arms, symmetric collision check, zero silent drops)
        raw_a = raw_arms[idx]
        if is_column_missing_cell(raw_a, arm_spec):
            _reject("MISSING_ARM_VALUE", "分组列存在缺失值或自定义缺失码")
        norm_a = _canonicalize_sap_code(
            CodebookService.normalize_cell_key(raw_a).strip(),
            numeric_mode=arm_numeric_mode,
        )
        matches_ref = norm_a == canon_ref_arm
        matches_comp = norm_a == canon_comp_arm
        if matches_ref and matches_comp:
            _reject("AMBIGUOUS_EQUIVALENT_ARM_CODES", "分组列取值同时匹配参照臂与比较臂编码")
        elif matches_ref:
            arm_is_comp[idx] = 0
            n_ref += 1
        elif matches_comp:
            arm_is_comp[idx] = 1
            n_comp += 1
        else:
            _reject("UNDECLARED_ARM_VALUE", "分组列包含未在两臂 SAP 中声明的取值")

        # Time check (finite, >= 0, zero gated by SAP zero_time_valid)
        raw_t = raw_times[idx]
        if is_column_missing_cell(raw_t, time_spec):
            _reject("MISSING_TIME_VALUE", "时长列存在缺失值或自定义缺失码")
        t_val = _parse_finite_float(raw_t, "INVALID_TIME_VALUE", "时长列存在非有限或不可解析数值")
        if t_val < 0.0:
            _reject("NEGATIVE_TIME_VALUE", "时长列存在负值，已按合同阻断")
        if t_val == 0.0 and not request.zero_time_valid:
            _reject("ZERO_TIME_NOT_ALLOWED", "存在零时长且 SAP 未显式声明 zero_time_valid=true，已阻断")
        times_arr[idx] = t_val

        # Status check (strict binary event_code vs censor_code; symmetric collision check; competing events blocked)
        raw_s = raw_statuses[idx]
        if is_column_missing_cell(raw_s, status_spec):
            _reject("MISSING_STATUS_VALUE", "事件/删失状态列存在缺失值或自定义缺失码")
        norm_s = _canonicalize_sap_code(
            CodebookService.normalize_cell_key(raw_s).strip(),
            numeric_mode=status_numeric_mode,
        )
        matches_event = norm_s == canon_event_code
        matches_censor = norm_s == canon_censor_code
        if matches_event and matches_censor:
            _reject("AMBIGUOUS_EQUIVALENT_STATUS_CODES", "状态列取值同时匹配事件码与删失码")
        elif matches_event:
            events_arr[idx] = 1
        elif matches_censor:
            events_arr[idx] = 0
        else:
            _reject("UNDECLARED_STATUS_CODE", "状态列存在未声明编码或竞争事件码，严禁静默转为删失")

    if n_ref == 0 or n_comp == 0:
        _reject("EMPTY_ARM", "两臂样本量均须大于 0")

    # KM curves & medians (always estimated on full validated analysis set)
    arm_value_labels = arm_spec.value_labels or {}
    ref_label = arm_value_labels.get(request.reference_arm)
    comp_label = arm_value_labels.get(request.comparison_arm)

    ref_mask = arm_is_comp == 0
    comp_mask = arm_is_comp == 1

    km_ref = compute_km_arm(
        arm=request.reference_arm,
        label=ref_label,
        role="reference",
        times=times_arr[ref_mask],
        events=events_arr[ref_mask],
    )
    km_comp = compute_km_arm(
        arm=request.comparison_arm,
        label=comp_label,
        role="comparison",
        times=times_arr[comp_mask],
        events=events_arr[comp_mask],
    )

    # Risk table (display grid never alters KM/Log-rank/Cox/PH)
    max_time = float(np.max(times_arr))
    resolved_grid = (
        sorted({_clean_float(float(t)) for t in request.risk_table_times})
        if request.risk_table_times is not None
        else default_risk_table_times(max_time)
    )
    risk_table = compute_risk_table(
        resolved_grid,
        [
            (request.reference_arm, ref_label, "reference", times_arr[ref_mask], events_arr[ref_mask]),
            (request.comparison_arm, comp_label, "comparison", times_arr[comp_mask], events_arr[comp_mask]),
        ],
    )

    # Two-arm unweighted log-rank (always attempted on full validated analysis set)
    logrank = compute_logrank(
        times=times_arr,
        events=events_arr,
        arm_is_comparison=arm_is_comp,
        reference_arm=request.reference_arm,
        comparison_arm=request.comparison_arm,
    )

    # Build Cox design matrix and track covariate missingness without silent complete-case dropping
    arm_col_meta = DesignColumnMeta(
        metric_id=f"survival/cox/coef/{request.arm_column}[{request.comparison_arm}_vs_{request.reference_arm}]",
        term=request.arm_column,
        coefficient=f"{request.arm_column}[{request.comparison_arm}_vs_{request.reference_arm}]",
        label=f"{arm_spec.label or request.arm_column}: {comp_label or request.comparison_arm} vs {ref_label or request.reference_arm}",
        is_arm_effect=True,
        reference_level=request.reference_arm,
        comparison_level=request.comparison_arm,
    )
    col_metas: List[DesignColumnMeta] = [arm_col_meta]
    term_groups: List[Tuple[str, str, List[int]]] = [
        (request.arm_column, arm_spec.label or request.arm_column, [0])
    ]
    design_columns: List[np.ndarray] = [arm_is_comp.astype(float)]

    row_has_missing_cov = np.zeros(n_rows, dtype=bool)
    missing_cov_cols: List[str] = []

    for cov in request.covariates:
        cov_spec = specs[cov.column_name]
        raw_vals = ctx.df[cov.column_name].tolist()
        col_missing = False
        if cov.kind == "numeric":
            parsed = np.zeros(n_rows, dtype=float)
            for idx, val in enumerate(raw_vals):
                if is_column_missing_cell(val, cov_spec):
                    row_has_missing_cov[idx] = True
                    col_missing = True
                else:
                    parsed[idx] = _parse_finite_float(
                        val,
                        "INVALID_COVARIATE_VALUE",
                        f"数值协变量 '{cov.column_name}' 包含非有限或不可解析值",
                    )
            if col_missing:
                missing_cov_cols.append(cov.column_name)
            col_idx = len(design_columns)
            design_columns.append(parsed)
            cov_label = cov_spec.label or cov.column_name
            col_metas.append(
                DesignColumnMeta(
                    metric_id=f"survival/cox/coef/{cov.column_name}",
                    term=cov.column_name,
                    coefficient=cov.column_name,
                    label=cov_label,
                    is_arm_effect=False,
                    reference_level=None,
                    comparison_level=None,
                )
            )
            term_groups.append((cov.column_name, cov_label, [col_idx]))
        else:
            norm_vals: List[Optional[str]] = []
            observed_levels = set()
            for idx, val in enumerate(raw_vals):
                if is_column_missing_cell(val, cov_spec):
                    row_has_missing_cov[idx] = True
                    col_missing = True
                    norm_vals.append(None)
                else:
                    key = CodebookService.normalize_cell_key(val).strip()
                    norm_vals.append(key)
                    observed_levels.add(key)
            if col_missing:
                missing_cov_cols.append(cov.column_name)
            if len(observed_levels) > 20:
                _reject("HIGH_CARDINALITY_COVARIATE", f"分类协变量 '{cov.column_name}' 超过 20 个水平")
            if observed_levels and cov.reference_level not in observed_levels:
                _reject(
                    "INVALID_COVARIATE_REFERENCE_LEVEL",
                    f"分类协变量 '{cov.column_name}' 的参照水平不在有效取值中",
                )
            non_ref_levels = sorted(lvl for lvl in observed_levels if lvl != cov.reference_level)
            val_labels = cov_spec.value_labels or {}
            ref_lvl = cov.reference_level or ""
            ref_lvl_label = val_labels.get(ref_lvl) or ref_lvl
            cov_label = cov_spec.label or cov.column_name
            term_indices: List[int] = []
            if not non_ref_levels:
                # Constant single-level categorical covariate -> add 0 column so rank check catches it
                col_idx = len(design_columns)
                design_columns.append(np.zeros(n_rows, dtype=float))
                coef_key = f"{cov.column_name}[none_vs_{ref_lvl}]"
                col_metas.append(
                    DesignColumnMeta(
                        metric_id=f"survival/cox/coef/{coef_key}",
                        term=cov.column_name,
                        coefficient=coef_key,
                        label=f"{cov_label}: (no non-reference level vs {ref_lvl_label})",
                        is_arm_effect=False,
                        reference_level=ref_lvl,
                        comparison_level=None,
                    )
                )
                term_indices.append(col_idx)
            else:
                for lvl in non_ref_levels:
                    col_idx = len(design_columns)
                    indicator = np.array([1.0 if v == lvl else 0.0 for v in norm_vals], dtype=float)
                    design_columns.append(indicator)
                    lvl_label = val_labels.get(lvl) or lvl
                    coef_key = f"{cov.column_name}[{lvl}_vs_{ref_lvl}]"
                    col_metas.append(
                        DesignColumnMeta(
                            metric_id=f"survival/cox/coef/{coef_key}",
                            term=cov.column_name,
                            coefficient=coef_key,
                            label=f"{cov_label}: {lvl_label} vs {ref_lvl_label}",
                            is_arm_effect=False,
                            reference_level=ref_lvl,
                            comparison_level=lvl,
                        )
                    )
                    term_indices.append(col_idx)
            term_groups.append((cov.column_name, cov_label, term_indices))

    missing_cov_count = int(np.sum(row_has_missing_cov))
    complete_cov_n = n_rows - missing_cov_count
    total_events = int(np.sum(events_arr == 1))
    total_censored = n_rows - total_events

    if missing_cov_count > 0:
        cox_result, ph_result = _build_not_estimable_cox_and_ph(
            reason="missing_covariate_values",
            analysis_set_n=n_rows,
            model_set_n=complete_cov_n,
            missing_covariate_count=missing_cov_count,
            missing_covariate_columns=missing_cov_cols,
            events_in_model=int(np.sum((~row_has_missing_cov) & (events_arr == 1))),
            col_metas=col_metas,
            term_groups=term_groups,
        )
        model_set_digest: Optional[str] = None
    elif km_ref.events == 0 or km_comp.events == 0:
        cox_result, ph_result = _build_not_estimable_cox_and_ph(
            reason="zero_events_in_arm",
            analysis_set_n=n_rows,
            model_set_n=n_rows,
            missing_covariate_count=0,
            missing_covariate_columns=[],
            events_in_model=total_events,
            col_metas=col_metas,
            term_groups=term_groups,
        )
        model_set_digest = f"sha256:{_digest(sorted(ctx.subject_ids))}"
    else:
        x_mat = np.column_stack(design_columns)
        cox_result, ph_result = fit_efron_cox_and_rank_ph(
            times=times_arr,
            events=events_arr,
            x_mat=x_mat,
            col_metas=col_metas,
            term_groups=term_groups,
            analysis_set_n=n_rows,
        )
        model_set_digest = f"sha256:{_digest(sorted(ctx.subject_ids))}"

    # Source provenance & digests
    codebook_digest = _digest(
        [
            {
                "column": name,
                "type": specs[name].effective_data_type,
                "role": specs[name].clinical_role,
                "label": specs[name].label,
                "unit": specs[name].unit,
                "value_labels": specs[name].value_labels,
                "missing_codes": list(specs[name].missing_codes),
            }
            for name in sorted(specs)
        ]
    )
    endpoint_config_payload = {
        "analysis_population": request.analysis_population,
        "endpoint_name": request.endpoint_name,
        "time_origin": request.time_origin,
        "time_unit": request.time_unit,
        "observation_cutoff": request.observation_cutoff,
        "subject_id_column": request.subject_id_column,
        "arm_column": request.arm_column,
        "reference_arm": request.reference_arm,
        "comparison_arm": request.comparison_arm,
        "time_column": request.time_column,
        "status_column": request.status_column,
        "event_code": request.event_code,
        "censor_code": request.censor_code,
        "zero_time_valid": request.zero_time_valid,
        "covariates": [cov.model_dump() for cov in request.covariates],
    }
    source = SurvivalSource(
        project_id=request.project_id,
        dataset_id=dataset.id,
        file_id=ctx.ds_file.id,
        raw_sha256=_file_sha256(ctx.ds_file.file_path),
        codebook_revision=f"sha256:{codebook_digest}",
        cohort_id=cohort_id,
        analysis_set_digest=f"sha256:{_digest(sorted(ctx.subject_ids))}",
        endpoint_config_digest=f"sha256:{_digest(endpoint_config_payload)}",
        model_set_digest=model_set_digest,
    )
    configuration = SurvivalConfiguration(
        **endpoint_config_payload,
        risk_table_times=resolved_grid,
    )

    # Flat stable metric summaries
    metrics: List[SurvivalMetricSummary] = [
        SurvivalMetricSummary(
            metric_id=km_ref.median.metric_id,
            category="km_median",
            value=km_ref.median.value,
            status=km_ref.median.status,
            method="greenwood_log_log_95_midpoint",
        ),
        SurvivalMetricSummary(
            metric_id=km_comp.median.metric_id,
            category="km_median",
            value=km_comp.median.value,
            status=km_comp.median.status,
            method="greenwood_log_log_95_midpoint",
        ),
        SurvivalMetricSummary(
            metric_id=f"{logrank.metric_id}/chi2",
            category="logrank",
            value=logrank.chi2,
            status=logrank.status,
            reason=logrank.reason,
            method=logrank.method,
        ),
        SurvivalMetricSummary(
            metric_id=f"{logrank.metric_id}/p",
            category="logrank",
            value=logrank.p_value,
            status=logrank.status,
            reason=logrank.reason,
            method=logrank.method,
        ),
    ]
    for coef in cox_result.coefficients:
        metrics.append(
            SurvivalMetricSummary(
                metric_id=f"{coef.metric_id}/hr",
                category="cox",
                value=coef.hr,
                status=coef.status,
                reason=coef.reason,
                method="efron_wald_95",
            )
        )
        metrics.append(
            SurvivalMetricSummary(
                metric_id=f"{coef.metric_id}/p",
                category="cox",
                value=coef.p_value,
                status=coef.status,
                reason=coef.reason,
                method="efron_wald_95",
            )
        )
    for ph_row in ph_result.coefficients:
        metrics.append(
            SurvivalMetricSummary(
                metric_id=f"{ph_row.metric_id}/p",
                category="ph_test",
                value=ph_row.p_value,
                status=ph_row.status,
                reason=ph_row.reason,
                method=ph_result.method,
            )
        )
    for ph_term in ph_result.terms:
        metrics.append(
            SurvivalMetricSummary(
                metric_id=f"{ph_term.metric_id}/p",
                category="ph_test",
                value=ph_term.p_value,
                status=ph_term.status,
                reason=ph_term.reason,
                method=ph_result.method,
            )
        )
    metrics.append(
        SurvivalMetricSummary(
            metric_id=f"{ph_result.global_test.metric_id}/p",
            category="ph_test",
            value=ph_result.global_test.p_value,
            status=ph_result.global_test.status,
            reason=ph_result.global_test.reason,
            method=ph_result.method,
        )
    )

    engine = {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "pandas": pd.__version__,
    }
    arms_out = [km_ref, km_comp]
    canonical = {
        "schema_version": "icde.analysis-result.v1",
        "kind": "survival",
        "method_spec_version": "f09-r1-frozen",
        "source": source.model_dump(),
        "configuration": configuration.model_dump(),
        "subject_key": ctx.subject_key,
        "total_n": n_rows,
        "total_events": total_events,
        "total_censored": total_censored,
        "arms": [a.model_dump() for a in arms_out],
        "risk_table": risk_table.model_dump(),
        "logrank": logrank.model_dump(),
        "cox": cox_result.model_dump(),
        "ph_test": ph_result.model_dump(),
        "engine": engine,
    }
    return SurvivalResultV1(
        result_id=f"sha256:{_digest(canonical)}",
        source=source,
        configuration=configuration,
        subject_key=ctx.subject_key,
        total_n=n_rows,
        total_events=total_events,
        total_censored=total_censored,
        arms=arms_out,
        risk_table=risk_table,
        logrank=logrank,
        cox=cox_result,
        ph_test=ph_result,
        metrics=metrics,
        engine=engine,
        governance_notice=(
            "仅 SYN-* 合成数据窄首版（F09-R1 两臂单终点）；遵循冻结统计合同（Greenwood log-log 95% CI、"
            "0.5 平台中点、rho=0 Log-rank、无惩罚 Efron Cox Wald 95% CI、rank 时间变换 Schoenfeld 精确 PH 检验）；"
            "亚组交互、RMST、竞争风险估计及 F10 生存报告均不在本版范围内。"
        ),
    )
