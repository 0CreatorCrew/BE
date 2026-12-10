"""RCA 진행 스냅샷 접기 — '지금 하는 일'(stage_label)과 6M 칸 (DB 불필요)."""

import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.schemas.rca import PHASE_LABELS
from app.services.rca_service import fold_progress, stage_label

CELLS = [
    {"category_6m": "방법", "hypothesis_code": "H2", "title": "셋업 장기화", "status": "대기"},
    {"category_6m": "자재", "hypothesis_code": "H1", "title": "주성분 로트", "status": "대기"},
]


def _step(stage: int, text: str, **data: Any) -> dict[str, Any]:
    return {"stage": stage, "text": text, "at": "2026-12-10T00:00:00Z", "data": data}


def _start(stage: int, phase: str, **data: Any) -> dict[str, Any]:
    return _step(stage, PHASE_LABELS[phase], event="start", phase=phase, **data)


def _done(stage: int, phase: str, text: str, **data: Any) -> dict[str, Any]:
    return _step(stage, text, event="done", phase=phase, **data)


def _run(steps: list[dict[str, Any]], status: str = "running") -> Any:
    now = datetime(2026, 12, 10, 9, 0)
    return SimpleNamespace(
        run_id=uuid.uuid4(),
        run_no=1,
        status=status,
        started_at=now,
        finished_at=None if status == "running" else now,
        steps=steps,
    )


HYPOTHESES_DONE = [
    _start(1, "compare"),
    _done(1, "compare", "과거 7배치와 비교: 3개 항목 중 1개가 평소와 달라요"),
    _start(1, "train"),
    _done(1, "train", "데이터가 부족해 모델 학습을 건너뛰었어요"),
    _start(2, "hypothesize"),
    _done(2, "hypothesize", "원인 가설 2개를 세웠어요", five_why_total=2, cells=CELLS),
]


def test_no_steps_means_loading() -> None:
    progress = fold_progress(1, _run([]))
    assert (progress.stage, progress.stage_label) == (0, "배치 데이터를 불러오고 있어요")


def test_label_is_latest_started_work() -> None:
    progress = fold_progress(1, _run(HYPOTHESES_DONE[:3]))
    assert progress.stage_label == PHASE_LABELS["train"]
    # 시작 이벤트는 한 일 목록에 없다
    assert [s.text for s in progress.steps] == [
        "과거 7배치와 비교: 3개 항목 중 1개가 평소와 달라요"
    ]

    progress = fold_progress(1, _run(HYPOTHESES_DONE[:5]))
    assert (progress.stage, progress.stage_label) == (2, PHASE_LABELS["hypothesize"])


def test_five_why_label_counts_and_cells_survive_later_starts() -> None:
    steps = [
        *HYPOTHESES_DONE,
        _start(3, "five_why", **{**CELLS[0], "status": "5 Why 중"}),
        _start(3, "five_why", **{**CELLS[1], "status": "5 Why 중"}),
        _done(3, "five_why", "5 Why, 방법 '셋업 장기화': 근거를 찾지 못했어요", **CELLS[0]),
    ]
    progress = fold_progress(1, _run(steps))
    assert progress.stage_label == (
        "5 Why로 가설 검증 중 (1/2): 통계 분석과 문서 검색으로 확인하고 있어요"
    )

    steps += [
        _done(3, "five_why", "5 Why, 자재: 오류가 나서 확인하지 못했어요", **CELLS[1]),
        _start(4, "relate"),
        _done(4, "relate", "통계 검정에 쓸 데이터가 부족해 건너뛰었어요"),
        _start(5, "consolidate"),
        _done(5, "consolidate", "가설 2개를 원인 후보 2개로 묶었어요"),
        _start(6, "prioritize"),  # cells 없음 → 칸이 '결과'로 바뀌지 않는다
    ]
    progress = fold_progress(1, _run(steps))
    assert (progress.stage, progress.stage_label) == (6, PHASE_LABELS["prioritize"])
    assert (progress.five_why_done, progress.five_why_total) == (2, 2)
    statuses = {c.category_6m: c.status for c in progress.six_m}
    assert (statuses["방법"], statuses["자재"]) == ("겹치는지 확인 중", "겹치는지 확인 중")

    ranked = [{**CELLS[0], "status": "결과", "cause_label": "R1", "review_status": "채택"}]
    steps += [
        _done(6, "prioritize", "유력한 원인 1개를 찾았어요: R1 셋업 장기화", cells=ranked),
        _start(6, "draft"),
    ]
    progress = fold_progress(1, _run(steps))
    assert progress.stage_label == "조사 보고서 초안을 쓰고 있어요"
    cells = {c.category_6m: c for c in progress.six_m}
    assert (cells["방법"].status, cells["방법"].cause_label) == ("결과", "R1")
    assert progress.five_why_total == 2


@pytest.mark.parametrize(
    ("status", "label"),
    [("done", "분석 완료"), ("failed", "분석 중단"), ("cancelled", "분석 중단")],
)
def test_finished_run_has_no_progressive_label(status: str, label: str) -> None:
    steps = [*HYPOTHESES_DONE, _step(0, "오류로 분석이 멈췄어요. 다시 시작해 주세요", event=status)]
    progress = fold_progress(1, _run(steps, status))
    assert (progress.stage, progress.stage_label) == (2, label)


def test_old_records_without_start_events() -> None:
    old = [
        _step(1, "자료 모으기, 비교 7배치", n_batches=8),
        _step(2, "가설 세우기, 2개 남김", five_why_total=2, cells=CELLS),
        _step(3, "5 Why, 방법 셋업 장기화", event="start", **CELLS[0]),
    ]
    progress = fold_progress(1, _run(old))
    assert progress.stage_label == (
        "5 Why로 가설 검증 중 (0/2): 통계 분석과 문서 검색으로 확인하고 있어요"
    )
    progress = fold_progress(1, _run([*old, _step(4, "수율과의 관계 확인")]))
    assert progress.stage_label == PHASE_LABELS["relate"]
    assert [s.text for s in progress.steps] == [
        "자료 모으기, 비교 7배치",
        "가설 세우기, 2개 남김",
        "수율과의 관계 확인",
    ]


def test_started_phase_of_an_earlier_stage_is_ignored() -> None:
    """현재 단계보다 앞선 단계의 시작 이벤트는 쓰지 않는다 (단계의 기본 문구)."""
    assert stage_label("running", 4, "five_why", 2, 2) == PHASE_LABELS["relate"]
