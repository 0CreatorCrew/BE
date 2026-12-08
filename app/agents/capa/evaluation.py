"""유효성 평가의 결정적 비교·판정 (순수 함수). LLM은 판정을 정하지 않고 이 결과를 설명만 한다.

조치 후 배치 = 일탈 배치와 같은 제품·공정에서 그 뒤에 만든 배치 (서비스가 조회해 넘긴다).

판정 규칙 (재발 확인, `assess`):
- 조치 후 배치가 없다 → 판단 보류
- 모두 하한 이상이고 평균 수율이 일탈 배치보다 높고, 깨짐 비율(깨짐 / 투입)이 모두 일탈 배치보다
  낮다 → 유효. 깨짐 기록이 없는 배치는 깨짐 비교에서 뺀다 (0으로 보지 않는다)
- 그 밖 → 미흡

조치별 판정 (`for_action`): 합격기준이 수율이면 위 판정 그대로. 공정 변수·기록·절차 기준은
수율로 판단할 수 없으므로 판단 보류(품질 담당자가 확인)이고, 재발(미흡)이면 미흡이다.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from app.schemas.capa_agent import EvalBatch, EvalFacts
from app.schemas.investigation import FocusBatch

MAX_EVAL_BATCHES = 5
"""평가에 쓰는 조치 후 배치 수 (일탈 배치 바로 뒤부터)."""
# ponytail: 수율과 깨짐 비율만 본다. 공정 변수 기준(예: 배출력 200 N 이하)은 판단 보류로
# 두고 사람이 본다.
# 기준값을 구조화(변수·비교·값)해 받으면 MetricCard의 after로 자동 판정할 수 있다.


def assess(focus: FocusBatch, rows: Iterable[Mapping[str, Any]]) -> EvalFacts:
    limit = float(focus.yield_lower_limit)
    focus_yield = float(focus.yield_pct) if focus.yield_pct is not None else None
    focus_chipped = round(float(focus.chipped_pct), 3) if focus.chipped_pct is not None else None
    batches = []
    for row in rows:
        own = row.get("yield_lower_limit")
        batch_limit = float(own) if own is not None else limit
        value = float(row["yield_pct"])
        chipped = row.get("chipped_pct")
        batches.append(
            EvalBatch(
                order_id=row["order_id"],
                step_no=row["step_no"],
                batch_no=row["batch_no"],
                yield_pct=value,
                yield_lower_limit=batch_limit,
                meets_limit=value >= batch_limit,
                chipped_pct=round(float(chipped), 3) if chipped is not None else None,
            )
        )
    mean = round(sum(b.yield_pct for b in batches) / len(batches), 3) if batches else None
    change = round(mean - focus_yield, 3) if mean is not None and focus_yield is not None else None
    more_chipped = (
        []
        if focus_chipped is None
        else [
            b.batch_no
            for b in batches
            if b.chipped_pct is not None and b.chipped_pct >= focus_chipped
        ]
    )

    if not batches:
        effectiveness = "판단 보류"
        reason = "조치 후 같은 제품·공정 배치 기록이 없어 판정할 수 없음"
    elif (below := [b.batch_no for b in batches if not b.meets_limit]) or (
        change is not None and change <= 0
    ):
        detail = f"하한 미만 배치: {', '.join(below)}" if below else f"평균 수율 변화 {change}%p"
        effectiveness, reason = "미흡", f"조치 후 배치가 개선 기준을 넘지 못함 ({detail})"
    elif more_chipped:
        effectiveness = "미흡"
        reason = (
            f"조치 후 배치의 깨짐 비율이 일탈 배치({focus_chipped}%)보다 줄지 않음 "
            f"({', '.join(more_chipped)})"
        )
    else:
        effectiveness = "유효"
        reason = f"조치 후 배치 {len(batches)}개 모두 하한 이상, 평균 수율 {mean}%"
        if change is not None:
            reason += f" (일탈 배치 대비 {change:+}%p)"
        if focus_chipped is not None:
            reason += f", 깨짐 비율 일탈 배치({focus_chipped}%)보다 낮음"
    return EvalFacts(
        focus_batch_no=focus.batch_no,
        focus_yield_pct=focus_yield,
        yield_lower_limit=limit,
        focus_chipped_pct=focus_chipped,
        batches=batches,
        mean_yield_pct=mean,
        change_pct=change,
        effectiveness=effectiveness,
        reason=reason,
    )


def for_action(facts: EvalFacts, criteria_basis: str | None) -> EvalFacts:
    """재발 확인(`assess`) → 조치 하나의 판정. `criteria_basis` None(이전 데이터)은 수율로 본다."""
    if criteria_basis in (None, "수율") or facts.effectiveness != "유효":
        return facts
    return facts.model_copy(
        update={
            "effectiveness": "판단 보류",
            "reason": f"재발 없음 — {facts.reason}. 합격기준({criteria_basis})은 수율로 판단할 수 "
            "없어 품질 담당자 확인 필요",
        }
    )
