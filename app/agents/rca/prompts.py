"""RCA Agent 프롬프트와 6M별 툴 playbook.

가설·Why마다 필요한 데이터가 다르므로 5 Why 루프는 6M 범주별로 툴 묶음과 조사 힌트를 다르게 준다.
프롬프트에 넣는 숫자는 모두 툴·통계 결과에서 온 값이다 (LLM이 값을 지어내지 않게).
"""

import json
from typing import Any

from app.schemas.investigation import Category6M, InvestigationContext
from app.schemas.rca_agent import MAX_PER_CATEGORY, MAX_WHYS, Hypothesis, Screening

COMMON_TOOLS = (
    "get_focus_batch",
    "list_variables",
    "compare_to_usual",
    "get_batch_values",
    "get_batch_records",
    "search_regulation",
)

TRIAL_HINT = (
    "개방/밀폐 대기 비교시험 값(ipc_powder_trial_open_* 대 ipc_powder_trial_closed_*, "
    "list_variables의 방법 변수)이 있으면 get_batch_values로 조사 배치 값을 읽어 개방 대기가 "
    "수분·배출력을 올렸는지 견준다. 같은 분말로 이 배치에서 직접 잰 값이라 흡습 경로의 확인 "
    "근거가 된다 (비교 배치에는 없어 평소 값은 null이다)."
)

CONFIRMED_CHAIN_RULE = (
    "확인 Why(이 배치에서 툴로 확인한 값)가 원인 → 결과로 이어지면, 특히 이 배치에서 직접 잰 "
    "비교(예: 개방/밀폐 대기 비교시험)가 원인 조건이 결과 지표를 바꿨음을 보여 주면, 그 고리는 "
    "'가능성'·'확정할 수 없다' 없이 단정형으로 쓴다. 확인하지 못한 점(예: 개방이 길어진 사유, "
    "선별 불량 유형 기록)은 그 문장에 섞지 말고 따로(stop_reason·limitations) 적는다. 확인 Why가 "
    "없는 고리, 논문만 있는 고리는 그대로 추정으로 쓴다."
)
"""유보 문구 정본. Why 답·원인 서술(cause_desc → CAPA 근본원인)·채택 이유·보고서가 같이 쓴다.
판정(verify_chain·guard_status)은 바꾸지 않는다 — 확인 Why로 이어진 고리의 표현만 정한다."""

LITERATURE_HINT = (
    "search_literature(영어 키워드)로 논문을 찾아 근거로 덧붙인다. 논문은 일반 메커니즘일 뿐 "
    "이 배치의 사실이 아니므로, 이 배치에서 그 일이 일어났는지는 데이터 툴로 확인한다."
)
"""논문(capa_reason)은 습도·수분·부형제와 타정 물성만 다뤄 자재·측정·환경 가설에만 준다."""

CATEGORY_PLAYBOOK: dict[Category6M, tuple[tuple[str, ...], str]] = {
    "자재": (
        ("find_batches", "compare_groups", "correlate_with_outcome", "search_literature"),
        "주성분 로트·원료 시험값(api_*)과 혼합분말 투입 수분(ipc_powder_container_moisture)을 "
        "본다. 투입 수분이 평소보다 높으면 분말이 흡습한 것이다 — compare_to_usual로 이번 값과 "
        "평소 값을, correlate_with_outcome으로 수율과의 관계를 확인한다. find_batches"
        "(material_lot=...)로 같은 로트를 쓴 배치를 찾고 get_batch_values로 그 배치들의 수율·"
        "원료 시험값을 견준다. 로트별 차이는 compare_groups로. "
        f"{TRIAL_HINT} 분말 수분·부형제가 타정에 미치는 메커니즘은 {LITERATURE_HINT}",
    ),
    "설비": (
        ("find_batches", "detect_outliers", "compare_groups"),
        "설비 정지·압축력·배출력 같은 설비 변수를 본다. get_batch_records로 정지 사유를 확인하고, "
        "find_batches(equipment=...)로 같은 설비 배치와 견준다.",
    ),
    "방법": (
        ("correlate_with_outcome", "rank_factors", "compare_groups"),
        "셋업 시간·시운전 횟수·속도 변경, 용기 개방·대기 시간처럼 작업 방법 변수를 본다. "
        f"{TRIAL_HINT} compare_to_usual로 이번 값과 "
        "평소 값을, correlate_with_outcome으로 수율과의 관계를 확인한다.",
    ),
    "측정": (
        ("detect_outliers", "correlate_with_outcome", "search_literature"),
        "IPC 값(ipc_*, 작업실 온습도·외기 습도는 환경)·정제 무게 편차·폐기 수를 본다. "
        "detect_outliers로 이번 배치의 측정 이상을 찾는다 (혼합분말 투입 수분은 자재 칸에서 "
        "본다). 정제 경도 같은 측정값이 "
        f"수율과 이어지는 메커니즘은 {LITERATURE_HINT}",
    ),
    "인력": (
        ("compare_groups", "correlate_with_outcome"),
        "작업 시작 시각·주말 작업처럼 사람·근무 관련 변수를 본다. compare_groups로 해당 조건의 "
        "배치와 아닌 배치를 견준다. 작업자 기록은 데이터에 없다.",
    ),
    "환경": (
        ("detect_outliers", "correlate_with_outcome", "compare_groups", "search_literature"),
        "작업실 온도(ipc_powder_room_temp)·작업실 상대습도(ipc_powder_room_rh)를 본다. "
        "외기 상대습도(ipc_powder_outdoor_rh)는 작업실 습도가 바깥 날씨를 따라갔는지(공조가 "
        "막지 못했는지) 보는 참고값이다. 외기 온도는 기록이 없다. 환경 변수가 없는 제품·공정이면 "
        f"추가 조사 항목으로 남긴다. 습도가 분말·타정에 미치는 메커니즘은 {LITERATURE_HINT}",
    ),
}


def playbook_tools(category: Category6M) -> list[str]:
    extra, _ = CATEGORY_PLAYBOOK[category]
    return list(dict.fromkeys([*COMMON_TOOLS, *extra]))


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def focus_digest(ctx: InvestigationContext, screening: Screening) -> dict[str, Any]:
    f = ctx.focus
    record = screening.focus_record
    return {
        "batch_no": f.batch_no,
        "product": f"{f.product_code} {f.product_name}",
        "process": f.process_name,
        "incident_type": f.incident_type,
        "yield_pct": f.yield_pct,
        "yield_lower_limit": f.yield_lower_limit,
        "shortfall_pct": f.shortfall_pct,
        "equipment": f.equipment_name,
        "material_lots": f.material_lots,
        "work_start": f.work_start,
        "work_end": f.work_end,
        "stop_reason": record.stop_reason if record else None,
        "yield_out_reason": record.yield_out_reason if record else None,
        "compare_batches": screening.n_reference_batches,
    }


def screening_digest(screening: Screening, *, per_category: int = 5) -> dict[str, Any]:
    by_category: dict[str, list[dict[str, Any]]] = {}
    for d in screening.deviations:
        key = d.category_6m or "기타"
        rows = by_category.setdefault(key, [])
        if len(rows) < per_category:
            rows.append(
                {
                    "variable": d.variable,
                    "label": d.label,
                    "unit": d.unit,
                    "current": d.current,
                    "usual": d.usual,
                    "z": d.z,
                    "outlier": d.outlier,
                    "shap_rank": screening.importance_ranks.get(d.variable),
                }
            )
    return {
        "deviations_by_6m": by_category,
        "categories_with_data": screening.categories_with_data,
        "similar_cases": [c.model_dump() for c in screening.similar_cases],
        "warnings": screening.warnings,
    }


SYSTEM_BASE = (
    "너는 제약 고형제 공정의 수율 일탈 원인을 조사하는 품질 엔지니어다. KGMP 관점에서 근거 없는 "
    "단정을 하지 않는다. 숫자는 주어진 데이터·툴 결과에 있는 값만 쓴다. 상관·중요도는 인과가 "
    "아니므로 기록·문서 확인과 함께 판단한다. 답은 한국어로, 화면에 들어갈 만큼 짧게 쓴다."
)


def hypothesize_prompt(ctx: InvestigationContext, screening: Screening) -> str:
    return (
        "조사 배치와 1단계 분석 결과로 6M(자재·방법·측정·설비·인력·환경) 원인 가설을 세워라.\n"
        f"- 6M 범주마다 1~{MAX_PER_CATEGORY}개. 모든 범주를 다룬다.\n"
        "- 가설은 '무엇이 어떻게 수율을 낮췄나'를 한 문장으로. "
        "평소와 크게 다른 변수(|z| 큼, 이상치)와 중요도 순위가 높은 변수를 우선한다.\n"
        "- key_variables는 아래 deviations_by_6m에 나온 variable 이름만 쓴다.\n"
        "- 데이터가 없는 범주(categories_with_data에 없음)는 key_variables를 비우고, 확인해야 할 "
        "기록(예: 외기 온도 기록, 작업자 설정 변경 기록)을 title·statement로 남긴다.\n"
        "- key_value는 화면 표시값(단위 포함, 예: 212분, 205 로트).\n\n"
        f"[조사 배치]\n{_json(focus_digest(ctx, screening))}\n\n"
        f"[1단계 분석]\n{_json(screening_digest(screening))}"
    )


def five_why_system(hypothesis: Hypothesis, max_tool_calls: int) -> str:
    _, hint = CATEGORY_PLAYBOOK[hypothesis.category_6m]
    return (
        f"{SYSTEM_BASE}\n\n"
        "지금은 가설 하나에 대해 5 Why를 진행한다. "
        "'왜'를 한 단계씩 내려가며 각 답을 툴로 확인한다.\n"
        f"- 1번 Why는 '왜 수율이 낮았나'에서 시작해 이 가설의 메커니즘으로 내려간다.\n"
        f"- 각 Why의 답은 툴 결과(통계·배치 기록·KGMP 문서)로 확인한다. 확인할 수 없으면 추정으로 "
        f"남기고, 더 내려갈 근거가 없으면 {MAX_WHYS}단계 전에 멈춘다.\n"
        f"- {CONFIRMED_CHAIN_RULE}\n"
        "- 논문(search_literature)은 메커니즘 설명으로만 덧붙인다. 논문만으로는 확인이 아니다.\n"
        f"- 툴 호출은 모두 합쳐 {max_tool_calls}번 이하. 필요한 것만 부른다.\n"
        f"- 가설과 반대되는 근거가 나오면 그대로 받아들인다.\n"
        f"- 조사 힌트 ({hypothesis.category_6m}): {hint}\n"
        "충분히 조사했으면 툴을 부르지 말고 '조사 끝'이라고만 답한다."
    )


def five_why_task(ctx: InvestigationContext, screening: Screening, hypothesis: Hypothesis) -> str:
    return (
        f"[가설 {hypothesis.code}] {hypothesis.category_6m} · {hypothesis.title}\n"
        f"가설 내용: {hypothesis.statement}\n"
        f"핵심 변수: {hypothesis.key_variables or '없음'} / 대표 값: {hypothesis.key_value}\n\n"
        f"[조사 배치]\n{_json(focus_digest(ctx, screening))}"
    )


def five_why_conclude(tool_calls: list[dict[str, Any]]) -> str:
    calls = "\n".join(
        f"- [{c['id']}] {c['name']}({_json(c['args'])}){' → 오류' if c['error'] else ''}"
        for c in tool_calls
    )
    return (
        "지금까지의 툴 결과로 이 가설의 5 Why를 정리하라.\n"
        f"- Why는 최대 {MAX_WHYS}개. 앞 Why의 답이 다음 Why의 질문이 된다.\n"
        "- evidence: 답을 뒷받침한 툴 결과. tool_call_id는 아래 목록의 ID만 쓰고, summary에 숫자를 "
        "넣는다 (예: 셋업 시간 212분, 평소 48분, z=4.1). 툴 근거가 없으면 kind=domain으로 쓴다.\n"
        "- confirmation: 툴 근거(stat·record·document)가 있으면 확인, 없으면 추정.\n"
        "- verdict: 근거가 가설을 지지하면 supported, 반대면 refuted, 판단 불가면 insufficient.\n"
        "- 더 내려갈 근거가 없어 멈췄으면 stop_reason에 이유 (확인하지 못한 점만).\n"
        f"- answer 표현: {CONFIRMED_CHAIN_RULE}\n\n"
        f"[툴 호출 목록]\n{calls or '- 없음'}"
    )


def consolidate_prompt(items: list[dict[str, Any]]) -> str:
    return (
        "가설들 가운데 같은 메커니즘(같은 근본원인)을 다른 6M에서 본 것을 한 그룹으로 묶어라.\n"
        "예: 방법 '셋업 장기화'와 설비 '셋업 중 정지 203분'은 같은 원인 그룹.\n"
        "- 모든 가설 코드가 정확히 한 그룹에 들어간다. 관련 없는 가설은 혼자 한 그룹.\n"
        "- data_gap이 있는 가설은 다른 가설과 묶지 않는다.\n"
        "- title은 원인 이름, cause_desc는 인과관계가 드러나는 근본원인 문장 (근거 숫자 포함).\n"
        f"- cause_desc 표현: {CONFIRMED_CHAIN_RULE}\n\n"
        f"[가설과 5 Why 결과]\n{_json(items)}"
    )


def prioritize_prompt(items: list[dict[str, Any]], adopt_threshold: float) -> str:
    return (
        "가설마다 판정(review_status)과 이유(rationale)를 정하라.\n"
        "- 채택: 확인된 Why가 있고 근거 점수가 높아 이번 수율 일탈의 원인으로 볼 수 있음.\n"
        "- 보류: 가능성은 있으나 확인 근거가 부족함.\n"
        "- 기각: 근거가 가설과 반대(평소와 같음, 수율과 무관 등).\n"
        "- 미확인: 데이터가 없어 판단할 수 없음 (data_gap).\n"
        f"- 채택하려면 확인 Why가 1개 이상이고 score.total이 {adopt_threshold} 이상이어야 한다.\n"
        "- rationale은 1~2문장. 확인 Why·통계 숫자를 들어 쓴다.\n"
        f"- rationale 표현: {CONFIRMED_CHAIN_RULE}\n\n"
        f"[가설, 5 Why, 근거 점수]\n{_json(items)}"
    )


def report_prompt(payload: dict[str, Any]) -> str:
    return (
        "근본원인 조사 보고서 초안의 서술 칸을 써라. 사람이 검토·수정한다.\n"
        "- observed_problem: 배치·공정·수율·하한·부족분을 한두 문장으로.\n"
        "- investigation_scope: 비교 배치 수, 데이터 출처(MES·LIMS·설비 이력·KGMP)와 범위.\n"
        "- five_why: 원인 번호(R1, R2 …)별 5 Why를 한두 줄로 요약.\n"
        "- other_hypotheses: 보류·기각·미확인 가설과 이유.\n"
        "- limitations: 추정으로 남은 Why, 데이터가 없는 6M, 추가 조사 항목.\n"
        f"- five_why·채택 원인 표현: {CONFIRMED_CHAIN_RULE} 확인하지 못한 점은 limitations에.\n"
        "숫자는 아래 자료에 있는 값만 쓴다.\n\n"
        f"[분석 결과]\n{_json(payload)}"
    )
