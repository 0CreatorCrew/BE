"""발생보고서 초안 문장. 배치 기록의 값으로만 쓴다 (순수 함수, LLM·DB 없음).

원인은 단정하지 않는다 (RCA가 조사한다). 사람이 현장에서 확인한 것처럼 쓰지 않는다.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.schemas.incident import YieldJudgment

DEVIATED: tuple[YieldJudgment, ...] = ("하한 미달", "상한 초과")
"""수율 일탈로 보는 판정."""
DISPOSITION = "출하 보류 및 격리"


@dataclass(frozen=True)
class EjectionWindow:
    """배출력이 비교 배치의 최대값을 넘은 구간."""

    first_at: datetime
    last_at: datetime
    rejected: int


@dataclass(frozen=True)
class DraftFacts:
    process_name: str
    judgment: YieldJudgment
    yield_pct: Decimal
    lower: Decimal
    upper: Decimal | None
    batch_size: int
    good_qty: int
    rejected: int
    ejection_max: Decimal
    baseline_batch: str
    baseline_yield: Decimal
    baseline_ejection_max: Decimal
    window: EjectionWindow | None


def draft_texts(f: DraftFacts) -> dict[str, str]:
    """발생보고서 서술 칸 (incident_report 열 이름 → 문장)."""
    deviation = _deviation(f)
    return {
        "process_boundary": f.process_name,
        "occurrence_detail": (
            f"{f.process_name} 수율이 {_num(f.yield_pct)}%로 {deviation}. "
            f"제조지시 수량 {f.batch_size:,}정 중 양품은 {f.good_qty:,}정이고, "
            f"외관 선별에서 불량 {f.rejected:,}정을 제외했다. "
            f"비교 배치 {f.baseline_batch}의 수율은 {_num(f.baseline_yield)}%다."
        ),
        "field_check_result": _record_check(f),
        "initial_assessment": (
            f"{f.process_name} 수율이 {deviation}. "
            f"외관 선별에서 불량으로 제외한 {f.rejected:,}정은 양품에 넣지 않았다. "
            "남은 양품의 외관·경도에 미치는 영향은 시험으로 확인해야 하며, "
            "원인은 RCA에서 조사한다."
        ),
        "initial_action": _action(f),
        "disposition": DISPOSITION,
    }


def _deviation(f: DraftFacts) -> str:
    if f.judgment == "상한 초과" and f.upper is not None:
        return f"상한 {_num(f.upper)}%를 {_num(f.yield_pct - f.upper)}%p 초과했다"
    return f"하한 {_num(f.lower)}%에 {_num(f.lower - f.yield_pct)}%p 미달했다"


def _record_check(f: DraftFacts) -> str:
    text = (
        f"{f.process_name} 기록 확인 결과, 배출력 최대값은 {_num(f.ejection_max)} N"
        f"(비교 배치 {f.baseline_batch}: {_num(f.baseline_ejection_max)} N)이다. "
    )
    if f.window is None:
        return text + "비교 배치의 최대값을 넘은 구간은 없다."
    return text + (
        f"비교 배치의 최대값을 넘은 {_span(f.window)} 사이에 "
        f"선별 불량 {f.rejected:,}정 중 {f.window.rejected:,}정이 발생했다."
    )


def _action(f: DraftFacts) -> str:
    if f.window is None:
        return f"해당 배치 출하 보류 후 {f.process_name} 기록 확인"
    return (
        f"해당 배치 출하 보류. 배출력이 비교 배치 최대값({_num(f.baseline_ejection_max)} N)을 넘은 "
        f"{_span(f.window)} 생산분을 우선 보류하고 {f.process_name} 기록 확인"
    )


def _span(window: EjectionWindow) -> str:
    return f"{window.first_at:%H:%M}~{window.last_at:%H:%M}"


def _num(value: Decimal) -> str:
    """끝의 0을 뗀 숫자 (95.000 → 95)."""
    return f"{value.normalize():f}"
