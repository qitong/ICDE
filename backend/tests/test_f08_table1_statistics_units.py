"""F08-R1 SYN white-box operator boundaries against frozen independent values."""

from app.services.table1_statistics import _binary_smd, _categorical_p, _numeric_p, _numeric_smd


GROUPS = ["SYN-A", "SYN-B"]


def test_numeric_smd_and_manual_p_operators():
    samples = [[10, 12, 14, 16], [12, 14, 16, 18]]
    counts = {"SYN-A": 4, "SYN-B": 4}
    smd = _numeric_smd("AGE", GROUPS, samples, counts)
    assert smd.status == "ok"
    assert abs(smd.value + 0.7745966692414834) < 1e-12
    assert abs(_numeric_p("AGE", GROUPS, samples, counts, "welch_t").value - .3153335962012296) < 1e-12
    assert abs(_numeric_p("AGE", GROUPS, samples, counts, "mann_whitney_u").value - .3778216371000638) < 1e-12
    assert _numeric_smd("AGE", GROUPS, [[10], [12, 14]], {"SYN-A": 1, "SYN-B": 2}).reason == "low_n"
    assert _numeric_p("AGE", GROUPS, [[10] * 4, [12] * 4], counts, "welch_t").reason == "zero_variance"


def test_binary_smd_and_fisher_remain_separate_when_variance_is_zero():
    counts = {"SYN-A": 4, "SYN-B": 4}
    smd = _binary_smd("ECOG", GROUPS, [[2, 2], [3, 1]], counts, "1", 1)
    assert abs(smd.value - .5345224838248488) < 1e-12
    separated = [[4, 0], [0, 4]]
    assert _binary_smd("ECOG", GROUPS, separated, counts, "1", 1).reason == "zero_variance"
    fisher = _categorical_p("ECOG", GROUPS, separated, [[2, 2], [2, 2]], counts, "fisher_2x2")
    assert fisher.status == "ok" and abs(fisher.value - .028571428571428567) < 1e-12


def test_sparse_chi2_never_falls_back_to_approximation():
    counts = {"SYN-A": 4, "SYN-B": 4}
    metric = _categorical_p("ECOG", GROUPS, [[1, 1, 2], [1, 1, 2]],
                            [[1, 1, 2], [1, 1, 2]], counts, "pearson_chi2")
    assert metric.value is None
    assert metric.status == "not_estimable_sparse_table"
    assert metric.reason == "expected_below_5"
