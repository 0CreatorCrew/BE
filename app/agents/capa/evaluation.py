"""유효성 평가의 결정적 비교·판정 (순수 함수). LLM은 판정을 정하지 않고 이 결과를 설명만 한다.

조치 후 배치 = 일탈 배치와 같은 제품·공정에서 그 뒤에 만든 배치 (서비스가 조회해 넘긴다).

판정 규칙:
- 조치 후 배치가 없다 → 판단 보류
- 모두 하한 이상이고 평균 수율이 일탈 배치보다 높다 → 유효
- 그 밖 → 미흡
"""

from collections.abc import Iterable, Mapping
from typing import Any

from app.schemas.capa_agent import EvalBatch, EvalFacts
from app.schemas.investigation import FocusBatch

MAX_EVAL_BATCHES = 5
"""평가에 쓰는 조치 후 배치 수 (일탈 배치 바로 뒤부터)."""
# ponytail: 수율만 본다. 근본원인 변수(예: 셋업 시간)가 평소로 돌아왔는지는 아직 판정에 넣지 않는다.


def assess(focus: FocusBatch, rows: Iterable[Mapping[str, Any]]) -> EvalFacts:
    limit = float(focus.yield_lower_limit)
    focus_yield = float(focus.yield_pct) if focus.yield_pct is not None else None
    batches = []
    for row in rows:
        own = row.get("yield_lower_limit")
        batch_limit = float(own) if own is not None else limit
        value = float(row["yield_pct"])
        batches.append(
            EvalBatch(
                order_id=row["order_id"],
                step_no=row["step_no"],
                batch_no=row["batch_no"],
                yield_pct=value,
                yield_lower_limit=batch_limit,
                meets_limit=value >= batch_limit,
            )
        )
    mean = round(sum(b.yield_pct for b in batches) / len(batches), 3) if batches else None
    change = round(mean - focus_yield, 3) if mean is not None and focus_yield is not None else None

    if not batches:
        effectiveness = "판단 보류"
        reason = "조치 후 같은 제품·공정 배치 기록이 없어 판정할 수 없음"
    elif (below := [b.batch_no for b in batches if not b.meets_limit]) or (
        change is not None and change <= 0
    ):
        detail = f"하한 미만 배치: {', '.join(below)}" if below else f"평균 수율 변화 {change}%p"
        effectiveness, reason = "미흡", f"조치 후 배치가 개선 기준을 넘지 못함 ({detail})"
    else:
        effectiveness = "유효"
        reason = f"조치 후 배치 {len(batches)}개 모두 하한 이상, 평균 수율 {mean}%"
        if change is not None:
            reason += f" (일탈 배치 대비 {change:+}%p)"
    return EvalFacts(
        focus_batch_no=focus.batch_no,
        focus_yield_pct=focus_yield,
        yield_lower_limit=limit,
        batches=batches,
        mean_yield_pct=mean,
        change_pct=change,
        effectiveness=effectiveness,
        reason=reason,
    )
