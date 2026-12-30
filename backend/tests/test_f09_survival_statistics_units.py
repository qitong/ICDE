"""White-box unit tests for F09-R1 statistical primitives and exact R survival 3.8-12 oracle."""

import math
import numpy as np
from scipy.stats import chi2

from app.services.survival_statistics import (
    DesignColumnMeta,
    PH_ALPHA,
    _invert_step_half,
    compute_km_arm,
    compute_logrank,
    default_risk_table_times,
    fit_efron_cox_and_rank_ph,
)


def _assert_ph_matches_r(actual_chi2: float, actual_p: float, r_chi2: float, r_p: float) -> None:
    assert abs(actual_chi2 - r_chi2) <= 1e-8 + 1e-6 * abs(r_chi2), (
        f"chi2 mismatch: actual={actual_chi2}, R={r_chi2}"
    )
    if r_p >= 1e-10:
        if r_p == 0.0:
            assert abs(actual_p) <= 1e-12
        else:
            assert abs(actual_p - r_p) / abs(r_p) <= 1e-5, (
                f"p mismatch: actual={actual_p}, R={r_p}"
            )
    elif r_p > 0.0:
        assert abs(math.log10(actual_p) - math.log10(r_p)) <= 1e-4, (
            f"tail p mismatch: actual={actual_p}, R={r_p}"
        )


def _syn16_arrays():
    arms = {
        "A": [(1, 1, 0), (2, 1, 1), (2, 0, 0), (3, 1, 1), (4, 0, 1), (5, 1, 0), (6, 0, 1), (8, 1, 0)],
        "B": [(1, 0, 1), (2, 1, 0), (3, 0, 0), (4, 1, 1), (4, 0, 0), (6, 1, 1), (7, 1, 1), (8, 0, 0)],
    }
    rows = [(t, e, int(arm == "B"), x) for arm, vals in arms.items() for t, e, x in vals]
    t = np.array([r[0] for r in rows], dtype=float)
    e = np.array([r[1] for r in rows], dtype=int)
    x = np.array([[r[2], r[3]] for r in rows], dtype=float)
    return t, e, x


def _syn120_arrays():
    rows = []
    for arm in ("A", "B"):
        for i in range(1, 61):
            t = (1 if arm == "A" else 2) + (i - 1) % 20
            e = int(i % (5 if arm == "A" else 4) != 0)
            rows.append((t, e, int(arm == "B"), i % 2))
    t = np.array([r[0] for r in rows], dtype=float)
    e = np.array([r[1] for r in rows], dtype=int)
    x = np.array([[r[2], r[3]] for r in rows], dtype=float)
    return t, e, x


def _syn_cross_arrays(include_x: bool):
    rows = []
    for i in range(60):
        t = (1 + i % 5) if i < 30 else 12
        e = 1 if i < 30 else 0
        rows.append((t, e, 0, i % 2) if include_x else (t, e, 0))
    for i in range(60):
        t = 12 if i < 20 else (7 + (i - 20) % 5)
        e = 0 if i < 20 else 1
        rows.append((t, e, 1, i % 2) if include_x else (t, e, 1))
    t = np.array([r[0] for r in rows], dtype=float)
    e = np.array([r[1] for r in rows], dtype=int)
    x = np.array([r[2:] for r in rows], dtype=float)
    return t, e, x


def _meta_arm_x(include_x: bool = True):
    metas = [
        DesignColumnMeta("survival/cox/coef/ARM[B_vs_A]", "ARM", "ARM[B_vs_A]", "ARM: B vs A", True, "A", "B")
    ]
    terms = [("ARM", "ARM", [0])]
    if include_x:
        metas.append(DesignColumnMeta("survival/cox/coef/X", "X", "X", "X", False, None, None))
        terms.append(("X", "X", [1]))
    return metas, terms


def test_half_plateau_exact_midpoint_median_and_r_quantile_survfit_oracles():
    # 1. Mid-curve 0.5 plateau: R survfit/quantile -> med=2, lo=1, hi=NA
    arm_mid = compute_km_arm("P", None, "reference", np.array([1.0, 1.0, 3.0, 4.0]), np.array([1, 1, 1, 0]))
    assert arm_mid.median.status == "reached" and arm_mid.median.value == 2.0
    assert arm_mid.median.ci_lower == 1.0 and arm_mid.median.ci_lower_status == "reached"
    assert arm_mid.median.ci_upper is None and arm_mid.median.ci_upper_status == "not_reached"

    # 2. P1-1 Tail 0.5 plateau with trailing censoring: [1,1,3,4]/[1,1,0,0]
    # Official R survival 3.8-12 survfit(conf.type="log-log") + quantile(0.5) -> med=2.5, lo=1, hi=NA
    arm_tail = compute_km_arm("T", None, "reference", np.array([1.0, 1.0, 3.0, 4.0]), np.array([1, 1, 0, 0]))
    assert arm_tail.median.status == "reached" and arm_tail.median.value == 2.5
    assert arm_tail.median.ci_lower == 1.0 and arm_tail.median.ci_lower_status == "reached"
    assert arm_tail.median.ci_upper is None and arm_tail.median.ci_upper_status == "not_reached"

    # 3. Last observed point hits 0.5 with no later censoring: [1,1]/[1,0] -> R med=1, lo=1, hi=NA
    arm_last = compute_km_arm("L", None, "reference", np.array([1.0, 1.0]), np.array([1, 0]))
    assert arm_last.median.status == "reached" and arm_last.median.value == 1.0
    assert arm_last.median.ci_lower == 1.0 and arm_last.median.ci_upper is None

    # 4. Tied event + censor staying > 0.5: [1,1,2,2]/[1,0,0,0] -> R med=NA, lo=1, hi=NA
    arm_above = compute_km_arm("A", None, "reference", np.array([1.0, 1.0, 2.0, 2.0]), np.array([1, 0, 0, 0]))
    assert arm_above.median.status == "not_reached" and arm_above.median.value is None
    assert arm_above.median.ci_lower == 1.0 and arm_above.median.ci_upper is None

    # 5. PH-CROSS-120 Arm A: 30 events at 1..5 (S(5)=0.5) + 30 censored at 12 -> R med=8.5, lo=4, hi=NA
    t_cross_a = np.array([1 + (i % 5) for i in range(30)] + [12] * 30, dtype=float)
    e_cross_a = np.array([1] * 30 + [0] * 30, dtype=int)
    arm_cross_a = compute_km_arm("A", None, "reference", t_cross_a, e_cross_a)
    assert arm_cross_a.median.status == "reached" and arm_cross_a.median.value == 8.5
    assert arm_cross_a.median.ci_lower == 4.0 and arm_cross_a.median.ci_upper is None

    # 6. Zero-time 0.5 tail plateau: [0,0,2,3]/[1,1,0,0] -> R med=1.5, lo=0, hi=NA
    arm_zero = compute_km_arm("Z", None, "reference", np.array([0.0, 0.0, 2.0, 3.0]), np.array([1, 1, 0, 0]))
    assert arm_zero.median.status == "reached" and arm_zero.median.value == 1.5
    assert arm_zero.median.ci_lower == 0.0 and arm_zero.median.ci_upper is None

    # 7. Step-band boundary where a confidence band stops exactly at 0.5 vs stays strictly > 0.5
    assert _invert_step_half([(0.0, 1.0), (2.0, 0.5), (5.0, 0.5)]) == (3.5, "reached")
    assert _invert_step_half([(0.0, 1.0), (2.0, 0.5)]) == (2.0, "reached")
    assert _invert_step_half([(0.0, 1.0), (2.0, 0.5), (4.0, 0.3), (5.0, 0.3)]) == (3.0, "reached")
    assert _invert_step_half([(0.0, 1.0), (2.0, 0.6), (5.0, 0.6)]) == (None, "not_reached")

    # 8. R2 P1-1: Near-half curve strictly > 0.5 (within sqrt(eps)/4) MUST be not_reached (matches R survival:::findq)
    near_half = 0.5 + math.sqrt(float(np.finfo(float).eps)) / 4.0
    assert _invert_step_half([(0.0, 1.0), (1.0, near_half), (3.0, near_half)]) == (None, "not_reached")

    # 9. R2 P1-1: Real Greenwood log-log CI counterexample (n=2456, 1179 events at t=1, 1277 censored at t=3)
    # Lower CI = 0.5000000102063118 > 0.5 -> R survival 3.8-12 returns med=NA, lo=NA, hi=NA
    t_2456 = np.array([1.0] * 1179 + [3.0] * 1277, dtype=float)
    e_2456 = np.array([1] * 1179 + [0] * 1277, dtype=int)
    arm_2456 = compute_km_arm("N2456", None, "reference", t_2456, e_2456)
    assert arm_2456.curve[1].ci_lower > 0.5
    assert arm_2456.median.value is None and arm_2456.median.status == "not_reached"
    assert arm_2456.median.ci_lower is None and arm_2456.median.ci_lower_status == "not_reached"
    assert arm_2456.median.ci_upper is None and arm_2456.median.ci_upper_status == "not_reached"


def test_default_risk_table_times_tiny_and_subnormal_positive():
    # Subnormal positive float (5e-324): must NOT underflow / raise ValueError
    sub = default_risk_table_times(5e-324)
    assert sub == [0.0, 5e-324]

    # Full-magnitude sweep across subnormal, tiny, normal, and huge positive powers of 10
    # Explicitly includes R2 P2-1 counterexamples 1e-313, 1e-311, plus 5e-324 and 1e-11
    test_maxima = [5e-324, 1e-323, 1e-320, 1e-313, 1e-311, 1e-308, 1e-100, 1e-11, 1e-5, 0.3, 8.0, 20.0, 1e6, 1e100]
    for max_t in test_maxima:
        grid = default_risk_table_times(max_t)
        assert len(grid) >= 2, f"max_t={max_t}, grid={grid}"
        assert grid[0] == 0.0
        assert grid[-1] >= max_t, f"Endpoint not covered for max_t={max_t}: grid[-1]={grid[-1]}"
        assert all(grid[i] < grid[i + 1] for i in range(len(grid) - 1)), f"Non-increasing grid for {max_t}: {grid}"


def test_r_survival_3_8_12_rank_ph_all_four_oracles():
    # 1. SYN-SURV-16 ARM+X
    t16, e16, x16 = _syn16_arrays()
    metas, terms = _meta_arm_x(True)
    cox16, ph16 = fit_efron_cox_and_rank_ph(t16, e16, x16, metas, terms, analysis_set_n=16)
    assert cox16.status == "ok" and ph16.status == "ok"
    assert abs(cox16.coefficients[0].beta - (-0.4434535053765723)) < 1e-8
    assert abs(cox16.coefficients[1].beta - 0.55307088221233525) < 1e-8
    _assert_ph_matches_r(ph16.coefficients[0].chi2, ph16.coefficients[0].p_value, 0.18156518572548452, 0.67003158092213411)
    _assert_ph_matches_r(ph16.coefficients[1].chi2, ph16.coefficients[1].p_value, 2.1426253270701627, 0.14325654855154071)
    _assert_ph_matches_r(ph16.global_test.chi2, ph16.global_test.p_value, 2.1937174311143579, 0.33391837050645473)
    assert ph16.global_test.df == 2
    assert not ph16.warning
    # Explicitly verify GLOBAL is NOT sum of per-term chi2
    assert abs(ph16.global_test.chi2 - (ph16.coefficients[0].chi2 + ph16.coefficients[1].chi2)) > 0.1

    # 2. SYN-SURV-120 ARM+X
    t120, e120, x120 = _syn120_arrays()
    cox120, ph120 = fit_efron_cox_and_rank_ph(t120, e120, x120, metas, terms, analysis_set_n=120)
    assert cox120.status == "ok" and ph120.status == "ok"
    assert abs(cox120.coefficients[0].beta - (-0.22867213817492443)) < 1e-10
    assert abs(cox120.coefficients[1].beta - 0.50899057989779417) < 1e-10
    _assert_ph_matches_r(ph120.coefficients[0].chi2, ph120.coefficients[0].p_value, 0.043583779766705244, 0.83462991046737345)
    _assert_ph_matches_r(ph120.coefficients[1].chi2, ph120.coefficients[1].p_value, 0.83605454771278231, 0.36052761564305713)
    _assert_ph_matches_r(ph120.global_test.chi2, ph120.global_test.p_value, 0.86110701668939182, 0.65014913214142334)
    assert ph120.global_test.df == 2
    assert not ph120.warning

    # 3. SYN-PH-CROSS-120 ARM
    tc1, ec1, xc1 = _syn_cross_arrays(False)
    metas1, terms1 = _meta_arm_x(False)
    cox_c1, ph_c1 = fit_efron_cox_and_rank_ph(tc1, ec1, xc1, metas1, terms1, analysis_set_n=120)
    assert cox_c1.status == "ok" and ph_c1.status == "ok"
    _assert_ph_matches_r(ph_c1.coefficients[0].chi2, ph_c1.coefficients[0].p_value, 56.248497678148546, 6.3866613874925372e-14)
    _assert_ph_matches_r(ph_c1.global_test.chi2, ph_c1.global_test.p_value, 56.248497678148546, 6.3866613874925372e-14)
    assert ph_c1.global_test.df == 1
    assert ph_c1.warning is True and ph_c1.rmst_auto_switch is False

    # 4. SYN-PH-CROSS-120 ARM+X
    tc2, ec2, xc2 = _syn_cross_arrays(True)
    cox_c2, ph_c2 = fit_efron_cox_and_rank_ph(tc2, ec2, xc2, metas, terms, analysis_set_n=120)
    assert cox_c2.status == "ok" and ph_c2.status == "ok"
    _assert_ph_matches_r(ph_c2.coefficients[0].chi2, ph_c2.coefficients[0].p_value, 56.248497678148546, 6.3866613874925372e-14)
    assert ph_c2.coefficients[0].warning is True
    assert ph_c2.coefficients[1].chi2 < 1e-12 and abs(ph_c2.coefficients[1].p_value - 1.0) < 1e-12
    assert ph_c2.coefficients[1].warning is False
    _assert_ph_matches_r(ph_c2.global_test.chi2, ph_c2.global_test.p_value, 56.248497678148546, 6.1065219359266451e-13)
    assert ph_c2.global_test.df == 2
    assert ph_c2.warning is True


def test_cox_forced_non_convergence_returns_not_estimable():
    t16, e16, x16 = _syn16_arrays()
    metas, terms = _meta_arm_x(True)
    # 0 iterations prevents any update from beta=0 where gradient != 0
    cox, ph = fit_efron_cox_and_rank_ph(t16, e16, x16, metas, terms, analysis_set_n=16, max_iter=0)
    assert cox.status == "not_estimable"
    assert cox.reason == "non_convergence"
    assert all(c.hr is None and c.status == "not_estimable" for c in cox.coefficients)
    assert ph.status == "not_estimable"
    assert ph.reason == "cox_not_estimable:non_convergence"


def test_ph_warning_strict_0_05_threshold_semantics(monkeypatch):
    # Exact boundary rule: P < 0.05 triggers warning; P == 0.05 and P > 0.05 do NOT trigger warning.
    import app.services.survival_statistics as surv_mod

    metas, terms = _meta_arm_x(False)
    # 1. Real SYN dataset with P slightly below 0.05 (~0.021) -> warning=True
    t_below = np.array([1, 2, 4, 6, 8, 9, 10, 12, 12, 12, 3, 5, 7, 7, 8, 9, 10, 11, 12, 12], dtype=float)
    e_below = np.array([1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 0, 0, 0], dtype=int)
    x_mat = np.array([[0]] * 10 + [[1]] * 10, dtype=float)
    cox_b, ph_b = fit_efron_cox_and_rank_ph(t_below, e_below, x_mat, metas, terms, analysis_set_n=20)
    assert cox_b.status == "ok" and ph_b.status == "ok"
    assert 0.01 < ph_b.global_test.p_value < 0.05
    assert ph_b.warning is True and ph_b.global_test.warning is True

    # 2. Real SYN dataset with P slightly above 0.05 -> warning=False
    t_above = np.array([1, 3, 5, 8, 8, 9, 10, 12, 12, 12, 2, 4, 6, 7, 9, 10, 10, 11, 12, 12], dtype=float)
    e_above = np.array([1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 0, 0, 0], dtype=int)
    cox_a, ph_a = fit_efron_cox_and_rank_ph(t_above, e_above, x_mat, metas, terms, analysis_set_n=20)
    assert cox_a.status == "ok" and ph_a.status == "ok"
    assert ph_a.global_test.p_value >= 0.05
    assert ph_a.warning is False and ph_a.global_test.warning is False

    # 3. Exact P == 0.05 must NOT trigger warning
    monkeypatch.setattr(surv_mod.chi2, "sf", lambda stat, df: 0.05)
    _, ph_exact = fit_efron_cox_and_rank_ph(t_below, e_below, x_mat, metas, terms, analysis_set_n=20)
    assert ph_exact.global_test.p_value == 0.05
    assert ph_exact.global_test.warning is False
    assert ph_exact.warning is False
    assert ph_exact.warning_message is None


def test_logrank_zero_variance_all_censored():
    times = np.array([1.0, 2.0, 3.0, 1.0, 2.0, 3.0])
    events = np.array([0, 0, 0, 0, 0, 0])
    arm = np.array([0, 0, 0, 1, 1, 1])
    lr = compute_logrank(times, events, arm, "A", "B")
    assert lr.status == "not_estimable"
    assert lr.reason == "no_events"
    assert lr.chi2 is None and lr.p_value is None
