"""RCA 진행 문구 (한 일 목록). 숫자 자리·예외 문구·70자 제한."""

import pytest

from app.agents.rca import progress_text as pt
from app.schemas.rca import PHASE_LABELS
from app.schemas.rca_agent import ModelFit


def _fit(n_rows: int = 130, oob: float = 0.4, *, for_reference: bool = False) -> ModelFit:
    return ModelFit(
        n_rows=n_rows,
        n_variables=27,
        oob_metric="r2",
        oob_score=oob,
        for_reference=for_reference,
    )


def test_compare_done() -> None:
    assert pt.compare_done(13, 24, 8) == "과거 13배치와 비교: 24개 항목 중 8개가 평소와 달라요"


def test_train_done() -> None:
    labels = ["용기 투입 시 수분", "용기 대기 시간"]
    assert pt.train_done(_fit(), labels) == (
        "모델 학습 완료(130배치, 항목 27개): "
        "영향이 큰 항목은 용기 투입 시 수분, 용기 대기 시간이에요"
    )
    # 851: 학습 14배치, OOB R² −0.127 → 참고용
    text = pt.train_done(_fit(14, -0.127, for_reference=True), labels)
    assert text.startswith("모델 학습 완료(14배치, 항목 27개)")
    assert text.endswith(" (참고용)")
    assert len(text) <= pt.MAX_TEXT
    assert pt.train_done(None, labels) == "데이터가 부족해 모델 학습을 건너뛰었어요"
    assert pt.train_done(_fit(), []) == "모델 학습 완료(130배치, 항목 27개)"


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("대기 시간", "대기 시간이에요"),
        ("작업실 온도", "작업실 온도예요"),
        ("수분(%)", "수분(%)이에요"),
    ],
)
def test_copula(word: str, expected: str) -> None:
    assert pt.copula(word) == expected


def test_five_why_done() -> None:
    assert (
        pt.five_why_done("자재", "투입 분말 수분 상승", "confirmed", 3, 3)
        == "5 Why, 자재 '투입 분말 수분 상승': 3단계 중 3단계를 근거로 확인했어요"
    )
    assert (
        pt.five_why_done("자재", "투입 분말 수분 상승", "unconfirmed", 2, 0)
        == "5 Why, 자재 '투입 분말 수분 상승': 근거를 찾지 못했어요"
    )
    assert (
        pt.five_why_done("환경", "환경 기록 없음", "data_gap", 1, 0)
        == "5 Why, 환경: 분석할 기록이 없어 확인하지 못했어요"
    )
    assert (
        pt.five_why_done("자재", "투입 분말 수분 상승", "error", 0, 0)
        == "5 Why, 자재: 오류가 나서 확인하지 못했어요"
    )


@pytest.mark.parametrize(
    ("data_gap", "failed", "n_confirmed", "expected"),
    [
        (True, False, 0, "data_gap"),
        (False, True, 0, "error"),
        (False, False, 0, "unconfirmed"),
        (False, False, 2, "confirmed"),
    ],
)
def test_five_why_outcome(data_gap: bool, failed: bool, n_confirmed: int, expected: str) -> None:
    assert (
        pt.five_why_outcome(data_gap=data_gap, failed=failed, n_confirmed=n_confirmed) == expected
    )


def test_relate_consolidate_prioritize() -> None:
    assert pt.relate_done(5, 2) == "통계 검정: 항목 5개 중 2개가 수율과 유의한 관계예요"
    assert pt.relate_done(0, 0) == "통계 검정에 쓸 데이터가 부족해 건너뛰었어요"
    assert pt.consolidate_done(6, 5) == "가설 6개를 원인 후보 5개로 묶었어요"
    assert (
        pt.prioritize_done([("R1", "투입 분말 수분 상승")])
        == "유력한 원인 1개를 찾았어요: R1 투입 분말 수분 상승"
    )
    assert pt.prioritize_done([]) == "근거가 충분한 원인을 찾지 못했어요"


def test_long_values_are_clipped() -> None:
    long_title = "혼합 분말 용기 개방 상태로 장시간 대기하면서 흡습이 진행되어 분말 수분 상승"
    texts = [
        pt.five_why_done("자재", long_title, "confirmed", 5, 4),
        pt.five_why_done("자재", long_title, "unconfirmed", 5, 0),
        pt.prioritize_done([("R1", long_title), ("R2", long_title), ("R3", long_title)]),
        pt.train_done(_fit(for_reference=True), [long_title, long_title]),
    ]
    for text in texts:
        assert len(text) <= pt.MAX_TEXT
        assert pt.ELLIPSIS in text
    assert texts[-1].endswith(" (참고용)")


def test_labels_fit_and_never_say_confirmed() -> None:
    template = PHASE_LABELS["five_why"].format(done=8, total=8)
    labels = [*PHASE_LABELS.values(), template]
    assert all(len(label) <= pt.MAX_TEXT for label in labels)
    assert all("확정" not in label for label in labels)
