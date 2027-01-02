"""Lexical input validation and subject-level Safety AE aggregation."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from math import fsum, isfinite, sqrt
from pathlib import Path
import re
from statistics import NormalDist

from scipy.stats import chi2, fisher_exact
from sqlalchemy.orm import Session

from app.harness.workspace_guard import WorkspaceGuard
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.schemas.safety_ae import (
    RiskDifference, SafetyAeArm, SafetyAeComparison, SafetyAeRate, SafetyAeRequest,
    SafetyAeRow, SafetyAeSource, SafetyAeSummary,
)
from app.services.codebook_service import CodebookService
from app.services.cohort_compiler import (
    CohortValidationError, build_column_spec_from_profile, is_column_missing_cell,
)
from app.services.cohort_engine import CohortEngine
from app.services.storage_guard import resolve_active_upload_dir
from app.services.table1_statistics import _digest, _file_sha256

CONFIDENCE = 0.95
TAIL = (1 - CONFIDENCE) / 2
Z = NormalDist().inv_cdf(1 - TAIL)
DAYS_PER_YEAR = 365.25
DENOMINATORS = {
    "A": "total exposure person-years approximate EAIR; not first-event censored",
    "B": "term-specific first-event censored risk time",
}
SUBSETS = ("All", "Grade>=3", "SAE")
METHOD = {
    "incidence_unit": "per 100 PY",
    "incidence_numerator": "unique subjects with first qualifying event",
    "garwood_confidence": CONFIDENCE,
    "risk_difference_confidence": CONFIDENCE,
    "risk_difference": "Newcombe-Wilson",
    "fisher": "two-sided probability ordering",
    "day_count": "inclusive start and event/censor; 365.25 days/year",
}


@dataclass(frozen=True)
class Subject:
    arm: str
    start: date | None = None
    censor: date | None = None
    exposure: float = 0

    @property
    def risk_days(self) -> int:
        if self.start is None or self.censor is None:
            return 0
        return (self.censor - self.start).days + 1


@dataclass
class Stratum:
    events: int = 0
    max_grade: dict[str, int] = field(default_factory=dict)
    first_onset: dict[str, date] = field(default_factory=dict)

    def add(self, sid: str, grade: int, onset: date | None) -> None:
        self.events += 1
        self.max_grade[sid] = max(grade, self.max_grade.get(sid, 0))
        if onset is not None:
            self.first_onset[sid] = min(onset, self.first_onset.get(sid, onset))


def _reject(code: str, message: str) -> None:
    raise CohortValidationError(code=code, message=message)


def _load_table(db: Session, dataset: Dataset, file: DatasetFile, path: Path, columns: list[str]):
    guard = WorkspaceGuard(db, workspace_root=resolve_active_upload_dir())
    snapshot = (
        guard.snapshot_raw_files([dataset.id], enforce_readonly_modes=True)
        if dataset.type == DatasetType.RAW else None
    )
    raw_sha256 = _file_sha256(str(path))
    profile = CodebookService.get_variables_profile(db, dataset, file_id=file.id)
    frame = CohortEngine.read_tabular_lexical(path)
    if snapshot is not None:
        guard.verify_raw_files_unchanged(snapshot)
    profiles = {item.column_name: item for item in profile.variables}
    if any(column not in frame or column not in profiles for column in columns):
        _reject("UNKNOWN_SAFETY_COLUMN", "映射列不存在，请核对两表的列映射。")
    specs = [build_column_spec_from_profile(profiles[column]) for column in columns]
    digest = _digest({spec.column_name: spec.missing_codes for spec in specs})
    source = SafetyAeSource(
        dataset_id=dataset.id, file_id=file.id, raw_sha256=raw_sha256,
        mapped_codebook_digest=f"sha256:{digest}",
    )
    rows = (
        tuple(None if is_column_missing_cell(value, spec) or not value.strip() else value
              for value, spec in zip(row, specs))
        for row in frame[columns].itertuples(index=False, name=None)
    )
    return rows, source


def _date(value: str | None) -> date:
    if value is not None and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    _reject("INCOMPLETE_OR_INVALID_DATE", "日期须为完整有效的 YYYY-MM-DD。")


def _exposure(value: str | None) -> float:
    try:
        parsed = float(value) if value is not None else -1
    except ValueError:
        parsed = -1
    if not isfinite(parsed) or parsed < 0:
        _reject("INVALID_TOTAL_EXPOSURE_PY", "总暴露人年须为非负有限数值。")
    return parsed


def _subjects(rows, mode: str) -> dict[str, Subject]:
    subjects = {}
    for sid, arm, *values in rows:
        if sid is None or arm is None:
            _reject("MISSING_SAFETY_KEY_OR_ARM", "安全集受试者键和治疗组均为必填。")
        if sid in subjects:
            _reject("DUPLICATE_SAFETY_SUBJECT", "安全集受试者键重复，请核对一人一行。")
        if mode == "A":
            subjects[sid] = Subject(arm, exposure=_exposure(values[0]))
        else:
            start, censor = map(_date, values)
            if censor < start:
                _reject("CENSOR_BEFORE_START", "观察截止日早于风险起点，请核对日期。")
            subjects[sid] = Subject(arm, start=start, censor=censor)
    if not subjects:
        _reject("EMPTY_SAFETY_SET", "安全集没有受试者。")
    return subjects


def _aggregate(rows, subjects: dict[str, Subject], request: SafetyAeRequest):
    strata = defaultdict(Stratum)
    overall = ("Overall", "ALL", "")
    terms = {overall}
    teae_values = set(request.teae_true_values)
    sae_values = set(request.sae_true_values)
    for sid, soc, pt, grade, teae, sae, *dates in rows:
        if sid not in subjects:
            _reject("ORPHAN_SAFETY_SUBJECTS", "事件表存在无法匹配安全集的受试者。")
        if not soc or not pt:
            _reject("MISSING_EVENT_KEY_OR_TERM", "事件 SOC 和 PT 均为必填。")
        if teae is None:
            _reject("INVALID_TEAE_FLAG", "TEAE 标志为空或命中缺失码，请核对事件表。")
        if grade not in {"1", "2", "3", "4", "5"}:
            _reject("INVALID_CTCAE_GRADE", "CTCAE 等级须为 1 至 5。")
        if sae is None:
            _reject("INVALID_SAE_FLAG", "SAE 标志为空或命中缺失码，请核对事件表。")
        subject = subjects[sid]
        onset = _date(dates[0]) if dates else None
        if onset is not None:
            if onset < subject.start:
                _reject("ONSET_BEFORE_START", "事件起病日早于风险起点，请核对日期。")
            if teae in teae_values and onset > subject.censor:
                _reject("POST_CENSOR_TEAE_DETECTED", "已暂停计算。请核对观察截止日和事件起病日期。")
        if teae not in teae_values:
            continue
        grade_number = int(grade)
        subset_names = ["All"]
        if grade_number >= 3:
            subset_names.append("Grade>=3")
        if sae in sae_values:
            subset_names.append("SAE")
        event_terms = (overall, ("SOC", soc, ""), ("PT", soc, pt))
        terms.update(event_terms)
        for subset in subset_names:
            for term in event_terms:
                strata[subset, term, subject.arm].add(sid, grade_number, onset)
    return strata, sorted(terms, key=lambda term: (term[0] != "Overall", term[1], term[2]))


def _rate(count: int, py: float) -> SafetyAeRate:
    if py <= 0:
        return SafetyAeRate(status="not_estimable", reason="non_positive_exposure")
    lower = chi2.ppf(TAIL, 2 * count) / 2 if count else 0.0
    upper = chi2.ppf(1 - TAIL, 2 * (count + 1)) / 2
    figures = [100 * float(value) / py for value in (count, lower, upper)]
    if not all(isfinite(value) for value in figures):
        _reject("INVALID_TOTAL_EXPOSURE_PY", "暴露人年超出可计算的数值范围。")
    return SafetyAeRate(status="estimable", rate_per_100_py=figures[0], lower=figures[1], upper=figures[2])


def _wilson(count: int, total: int) -> tuple[float, float]:
    p = count / total
    z2 = Z * Z
    denominator = 1 + z2 / total
    center = (p + z2 / (2 * total)) / denominator
    half = Z * sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / denominator
    return max(0, center - half), min(1, center + half)


def _compare(arms: dict[str, SafetyAeArm]) -> SafetyAeComparison:
    if len(arms) != 2:
        return SafetyAeComparison(status="not_estimable", reason="requires_two_arms")
    (name_a, a), (name_b, b) = arms.items()
    p_a, p_b = a.n / a.N, b.n / b.N
    la, ua = _wilson(a.n, a.N)
    lb, ub = _wilson(b.n, b.N)
    diff = p_a - p_b
    return SafetyAeComparison(
        status="estimable", direction=f"{name_a}-{name_b}",
        risk_difference=RiskDifference(
            risk_difference=diff,
            lower=diff - sqrt((p_a - la) ** 2 + (ub - p_b) ** 2),
            upper=diff + sqrt((ua - p_a) ** 2 + (p_b - lb) ** 2),
        ),
        fisher_two_sided_p=float(fisher_exact([[a.n, a.N - a.n], [b.n, b.N - b.n]],
                                             alternative="two-sided").pvalue),
    )


def _result_rows(subjects, strata, terms, mode):
    populations = defaultdict(list)
    for subject in subjects.values():
        populations[subject.arm].append(subject)
    order = sorted(populations)
    totals = {arm: len(populations[arm]) for arm in order}
    try:
        exposure = {arm: fsum(item.exposure for item in populations[arm]) for arm in order}
    except OverflowError:
        _reject("INVALID_TOTAL_EXPOSURE_PY", "暴露人年超出可计算的数值范围。")
    base_days = {arm: sum(item.risk_days for item in populations[arm]) for arm in order}
    empty = Stratum()
    rows = []
    for subset in SUBSETS:
        for term in terms:
            arms = {}
            for arm in order:
                cell = strata.get((subset, term, arm), empty)
                days = None
                py = exposure[arm]
                if mode == "B":
                    # Start with every subject censored at their observation end.
                    # Subtract time after the first eligible event, retaining the onset day.
                    days = base_days[arm] - sum(
                        (subjects[sid].censor - onset).days for sid, onset in cell.first_onset.items()
                    )
                    py = days / DAYS_PER_YEAR
                n = len(cell.max_grade)
                grades = Counter(str(value) for value in cell.max_grade.values())
                arms[arm] = SafetyAeArm(
                    N=totals[arm], n=n, E=cell.events, percent=100 * n / totals[arm],
                    subject_max_grade_counts=dict(sorted(grades.items())), risk_days_B=days,
                    denominator_py=py, eair=_rate(n, py),
                )
            level, soc, pt = term
            rows.append(SafetyAeRow(subset=subset, level=level, SOC=soc, PT=pt, arms=arms,
                                    comparison=_compare(arms)))
    return order, rows


def summarize_safety_ae(db, project_id, request, adsl, adae) -> SafetyAeSummary:
    adsl_cols = [request.adsl_subject, request.arm]
    adae_cols = [request.adae_subject, request.soc, request.pt, request.grade, request.teae_flag, request.sae_flag]
    if request.eair_mode == "A":
        adsl_cols.append(request.exposure)
    else:
        adsl_cols.extend([request.start, request.censor])
        adae_cols.append(request.onset)
    adsl_rows, adsl_source = _load_table(db, *adsl, adsl_cols)
    adae_rows, adae_source = _load_table(db, *adae, adae_cols)
    subjects = _subjects(adsl_rows, request.eair_mode)
    strata, terms = _aggregate(adae_rows, subjects, request)
    order, rows = _result_rows(subjects, strata, terms, request.eair_mode)
    result = SafetyAeSummary(
        result_id="", project_id=project_id, sources={"adsl": adsl_source, "adae": adae_source},
        configuration=request, arm_order=order, mode=request.eair_mode,
        denominator_label=DENOMINATORS[request.eair_mode], method=METHOD, rows=rows,
    )
    result.result_id = f"sha256:{_digest(result.model_dump(exclude={'result_id'}))}"
    return result
