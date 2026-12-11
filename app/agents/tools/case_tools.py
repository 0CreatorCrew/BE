"""지난 사건 툴: RCA 근본원인과 실제로 수행한 CAPA 조치를 본다 (DB 조회 없음).

서비스가 `state[cases_key]`에 사건 목록(dict, 발생 일시 최신순)을 넣는다. 툴은 거르기만 한다.

- 배치를 주면 그 배치의 사건 (진행 중이어도).
- 배치를 주지 않으면 **"저번" 사건**: **종결된** 사건 중 가장 최근 것부터. 진행 중인 사건은 RCA가
  승인됐어도 고르지 않는다. `state[exclude_key]`(지금 대화에서 보던 배치)의 사건도 뺀다 —
  "지금 851을 보다가 '저번에는?'"이 851 자신을 가리키지 않게. 결정적 규칙이라 LLM이 고르지 않는다.
- `state[past_only_key]`(배치를 쓰지 않은 지난 사건 질문)면 LLM이 배치·제품을 넘겨도 이 규칙을
  지킨다: 종결되지 않은 배치는 무시하고, 그 제품에 없으면 다른 제품의 사건을 준다.
- 종결되지 않은 사건은 `in_progress`로 따로 알린다. "저번" 사건을 찾았으면 넣지 않는다.
- 원인이 비슷한 사건(`find_similar_cases`)은 채택 원인과 연결된 측정값(사건의 `factors`)이 기준
  사건과 겹치는지로 찾는다. 같은 현상도 RCA마다 6M이 다르게 붙고(자재 ↔ 방법) 제품이 다를 수
  있어서 6M·제품으로는 거르지 않는다 (이슈 #75).

```python
tools = build_case_tools("past_cases", "case_exclude", "past_only")
```
"""

import json
from typing import Annotated, Any

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import InjectedState
from pydantic import Field

from app.agents.tools._tooling import _json_default
from app.agents.tools.lookup import normalize_batch_no
from app.core.batch_variables import variable_key, variable_of_alias

MAX_CASES = 5
MAX_SIMILAR_CASES = 3
IN_PROGRESS_FIELDS = ("incident_no", "batch_no", "occurred_at", "display_status")
SIMILAR_FIELDS = (
    "incident_no",
    "batch_no",
    "product_code",
    "process_name",
    "occurred_at",
    "yield_pct",
    "yield_lower_limit",
    "display_status",
    "next_role",
    "rca_result",
    "root_causes",
)
SIMILAR_ACTION_FIELDS = (
    "action_id",
    "action_desc",
    "status",
    "actual_done_date",
    "effectiveness",
)
"""비슷한 사건 결과에 넣는 칸. 담당자·기한 같은 진행 값은 `get_incident_status`로 본다."""


def find_cases(
    cases: list[dict[str, Any]],
    *,
    batch_nos: list[str] | None = None,
    product_code: str | None = None,
    exclude_batches: list[str] | tuple[str, ...] = (),
    past_only: bool = False,
) -> dict[str, Any]:
    """배치 번호·제품으로 사건을 거른다. 배치가 없으면 종결된 가장 최근 사건부터.

    - 찾는 배치가 사건 목록에 없으면 `not_found`에 남긴다 (사건이 없는 배치).
    - `past_only`(질문에 배치가 없는 지난 사건 질문): 종결되지 않은 배치·보던 배치는 찾지 않는다.
    - 배치 없이 제품으로 좁혔는데 종결된 사건이 없으면 다른 제품의 사건을 준다
      (`other_product`). '저번'을 같은 제품으로만 찾아 '지난 사건이 없다'고 답하지 않게.
    """
    excluded = {normalize_batch_no(b) for b in exclude_batches}
    past = [c for c in cases if c["closed"] and c["batch_no"] not in excluded]
    wanted = [normalize_batch_no(b) for b in batch_nos or []]
    if past_only:
        wanted = [b for b in wanted if any(c["batch_no"] == b for c in past)]
    pool = [c for c in cases if c["batch_no"] in wanted] if wanted else past
    found = [c for c in pool if product_code is None or c["product_code"] == product_code]
    other_product = not wanted and not found and bool(past)
    if other_product:
        found = past
    show_open = not found or (bool(wanted) and not past_only)
    open_cases = [{k: c[k] for k in IN_PROGRESS_FIELDS} for c in cases if not c["closed"]]
    return {
        "status": "ok" if found else "no_results",
        "selection": "batches" if wanted else "latest",
        "n_cases": len(found),
        "cases": found[:MAX_CASES],
        "other_product": other_product,
        "in_progress": open_cases[:MAX_CASES] if show_open else [],
        "not_found": [b for b in wanted if all(c["batch_no"] != b for c in cases)],
    }


def incident_status(
    cases: list[dict[str, Any]], *, batch_nos: list[str] | None = None
) -> dict[str, Any]:
    """배치의 사건 진행 상황. 배치가 없으면 종결되지 않은 사건 전부(최신순, 최대 MAX_CASES)."""
    if batch_nos:
        result = find_cases(cases, batch_nos=batch_nos)
        return {k: result[k] for k in ("status", "n_cases", "cases", "not_found")}
    found = [c for c in cases if not c["closed"]]
    return {
        "status": "ok" if found else "no_results",
        "n_cases": len(found),
        "cases": found[:MAX_CASES],
        "not_found": [],
    }


def _factors(case: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """채택 원인과 연결된 변수 → 측정값 (같은 변수가 여러 번이면 먼저 나온 것)."""
    found: dict[str, dict[str, Any]] = {}
    for factor in case.get("factors") or []:
        found.setdefault(factor["variable"], factor)
    return found


def _resolve_factors(
    cases: list[dict[str, Any]], names: list[str] | None
) -> tuple[list[str], list[str]]:
    """(변수 이름, 알 수 없는 표현). 배치 데이터가 없어도 되도록 사건의 원인 변수만으로 해석한다."""
    labels = {variable_key(f["label"]): v for c in cases for v, f in _factors(c).items()}
    known = set(labels.values())
    resolved, unknown = [], []
    for name in dict.fromkeys(n.strip() for n in names or [] if n.strip()):
        variable = name if name in known else labels.get(variable_key(name))
        variable = variable or variable_of_alias(name)
        if variable is None:
            unknown.append(name)
        else:
            resolved.append(variable)
    return list(dict.fromkeys(resolved)), unknown


def _similar_view(
    case: dict[str, Any], base: dict[str, Any] | None, variables: list[str]
) -> dict[str, Any]:
    """사건 하나 + 기준 사건과 겹친 측정값 (RCA 화면의 표시값 그대로)."""
    own, others = _factors(case), _factors(base or {})
    return {
        **{k: case.get(k) for k in SIMILAR_FIELDS},
        "same_product": None if base is None else case["product_code"] == base["product_code"],
        "matched_variables": [
            {
                "label": own[v]["label"],
                "current_value": own[v]["current_value"],
                "usual_value": own[v]["usual_value"],
                "base_current_value": others.get(v, {}).get("current_value"),
                "base_usual_value": others.get(v, {}).get("usual_value"),
            }
            for v in variables
            if v in own
        ],
        "capa_actions": [
            {k: a.get(k) for k in SIMILAR_ACTION_FIELDS} for a in case["capa_actions"]
        ],
        "effectiveness_review": case.get("effectiveness_review"),
        "eval_batches": case.get("eval_batches") or [],
    }


def similar_cases(
    cases: list[dict[str, Any]],
    *,
    base_batch_no: str | None = None,
    variables: list[str] | None = None,
) -> dict[str, Any]:
    """기준 배치의 사건과 원인 변수가 겹치는 다른 배치의 사건. 겹친 수 → 최신 순.

    - `variables`를 주면 그 변수가 원인이었던 사건, 아니면(해석하지 못해도) 기준 사건의 원인 변수.
    - RCA가 승인된 사건은 `cases`, 승인 전이라 원인이 초안인 사건은 `draft_cases`.
    - 못 찾으면 `no_results` + `reason`: `no_base_case`(기준 배치의 사건 없음),
      `no_base_cause`(기준 사건의 원인이 아직 없음), `unknown_variable`(기준 배치 없이 지목한
      지표를 해석하지 못함), `no_match`(겹치는 사건 없음).
    - 해석하지 못한 지표가 있으면 `cause_variables`(사건의 원인이었던 지표 이름)를 함께 준다.
    """
    batch = normalize_batch_no(base_batch_no) if base_batch_no else None
    base = next((c for c in cases if c["batch_no"] == batch), None)
    wanted, unknown = _resolve_factors(cases, variables)
    wanted = wanted or list(_factors(base or {}))
    others = [c for c in cases if c["batch_no"] != batch]
    matched = sorted(
        (c for c in others if any(v in _factors(c) for v in wanted)),
        key=lambda c: -sum(v in _factors(c) for v in wanted),
    )
    views = [(c["rca_approved"], _similar_view(c, base, wanted)) for c in matched]
    reason = None
    if not matched:
        if wanted:
            reason = "no_match"
        elif base is not None:
            reason = "no_base_cause"
        else:
            reason = "unknown_variable" if unknown and batch is None else "no_base_case"
    return {
        "status": "ok" if matched else "no_results",
        "reason": reason,
        "base_batch_no": batch,
        "base_case": base and _similar_view(base, None, wanted),
        "cases": [view for approved, view in views if approved][:MAX_SIMILAR_CASES],
        "draft_cases": [view for approved, view in views if not approved][:MAX_SIMILAR_CASES],
        "n_searched": len(others),
        "unknown_variables": unknown,
        "cause_variables": sorted({f["label"] for c in cases for f in _factors(c).values()})
        if unknown
        else [],
    }


def build_my_tasks_tool(tasks_key: str) -> BaseTool:
    """`state[tasks_key]` = 서비스가 만든 질문자의 처리 대기 (`role`, `tasks`)."""
    Tasks = Annotated[Any, InjectedState(tasks_key)]  # noqa: N806 — 타입 별칭

    @tool
    async def get_my_tasks(tasks: Tasks) -> str:
        """질문한 사람(로그인 사용자)이 담당자로서 지금 처리할 보고서를 본다 (보고서 관리 화면의
        처리 대기 카드와 같은 기준). 사건마다 카드 이름(할 일)·사건 번호·배치·화면 상태가 있다.
        '내가 처리할 보고서 있어?', '승인할 게 있어?', '내 할 일'에 쓴다. role이 null이면 역할이
        정해지지 않은 사용자라 처리 대기를 알 수 없다."""
        body = tasks or {}
        items = body.get("tasks") or []
        result = {
            "status": "ok" if items else "no_results",
            "role": body.get("role"),
            "n_tasks": len(items),
            "tasks": items,
        }
        return json.dumps(result, ensure_ascii=False, default=_json_default)

    return get_my_tasks


def build_case_tools(cases_key: str, exclude_key: str, past_only_key: str) -> list[BaseTool]:
    """`exclude_key`: "저번" 사건에서 뺄 배치 목록이 든 state 키. 비슷한 사건을 찾을 때는 그 첫
    배치가 기준이다 (LLM이 기준 배치를 생략했을 때).
    `past_only_key`: 배치를 쓰지 않은 지난 사건 질문인지(bool)가 든 state 키."""
    Cases = Annotated[Any, InjectedState(cases_key)]  # noqa: N806 — 타입 별칭
    Exclude = Annotated[Any, InjectedState(exclude_key)]  # noqa: N806
    PastOnly = Annotated[Any, InjectedState(past_only_key)]  # noqa: N806

    @tool
    async def get_past_cases(
        cases: Cases,
        exclude: Exclude,
        past_only: PastOnly,
        batch_nos: Annotated[
            list[str] | None,
            Field(max_length=10, description="사건 배치 번호 (예: ['717']). 생략: 최근 사건"),
        ] = None,
        product_code: Annotated[
            str | None, Field(description="질문에 제품을 썼을 때만 그 제품 코드로 좁힌다")
        ] = None,
    ) -> str:
        """지난 사건의 근본원인(R1…, 6M)과 실제로 수행한 CAPA 조치(조치 내용, 진행 상태,
        실제 완료일, 실행 증빙, 유효성 판정)를 본다. '저번에 수율이 떨어졌을 때 원인',
        '지난번 일탈 조치', '717 때 원인'처럼 지난 사건을 물을 때 쓴다.
        batch_nos를 생략하면 종결된 가장 최근 사건부터 준다 (지금 보던 배치와 진행 중인 사건은
        서버가 뺀다). 사건마다 사건 번호·배치·발생일·공정 수율·하한이 있다. in_progress는 아직
        종결되지 않은 사건이다. other_product가 true면 지정한 제품에는 없어 다른 제품의 사건을 준
        것이다. 실제 완료일이 null이면 수행 기록이 없는 것이다."""
        result = find_cases(
            cases or [],
            batch_nos=batch_nos,
            product_code=product_code,
            exclude_batches=exclude or (),
            past_only=bool(past_only),
        )
        return json.dumps(result, ensure_ascii=False, default=_json_default)

    @tool
    async def get_incident_status(
        cases: Cases,
        batch_nos: Annotated[
            list[str] | None,
            Field(max_length=10, description="사건 배치 번호 (예: ['851']). 생략: 진행 중인 사건"),
        ] = None,
    ) -> str:
        """배치 사건(발생보고서)의 진행 상황을 본다: 화면 상태(display_status)·다음 처리 역할
        (next_role), RCA 결과(rca_result: 확정 | 초안(승인 전) | 없음)와 근본원인, CAPA 조치(담당자·
        기한·진행 상태·실제 완료일·유효성), CAPA 승인일·CAPA 보고서 승인 여부, 유효성 평가(승인 |
        초안, 종합 판정·근거 요약)와 평가 배치(수율·하한), 완료보고서 승인 여부.
        'RCA 결과는?', '조치 다 끝났어?', 'CA-R1-01 담당자는?', '유효성 평가 결과는?',
        '이번 사건 요약해 줘', '지금 어느 단계야?'에 쓴다."""
        result = incident_status(cases or [], batch_nos=batch_nos)
        return json.dumps(result, ensure_ascii=False, default=_json_default)

    @tool
    async def find_similar_cases(
        cases: Cases,
        exclude: Exclude,
        base_batch_no: Annotated[
            str | None,
            Field(description="기준 배치 번호 (예: '851'). 생략: 지금 보는 배치"),
        ] = None,
        variables: Annotated[
            list[str] | None,
            Field(
                max_length=10,
                description="질문이 지목한 원인 지표 (예: ['분말 수분']). "
                "생략: 기준 배치 사건의 근본원인과 연결된 지표",
            ),
        ] = None,
    ) -> str:
        """근본원인이 비슷한 다른 배치의 사건을 찾는다. '비슷한 배치가 이전에 있었나?',
        '유사 사례 있어?', '이 원인으로 떨어진 적 있어?', '717도 분말 수분이 높았어?'에 쓴다.
        기록된 사건 전체를 제품과 관계없이 본다 (배치 값 툴은 같은 제품 배치만 본다).
        cases는 RCA가 승인돼 원인이 확정된 사건, draft_cases는 승인 전이라 원인이 초안인 사건이다.
        사건마다 수율·하한, 근본원인, 겹친 측정값(matched_variables: 그 사건의 이번 값·평소 값,
        기준 배치의 값은 base_로 시작), 실제 조치와 결과, 같은 제품인지(same_product)가 있다.
        base_case는 기준 배치의 사건과 그 원인이다 (rca_result로 초안인지 확정인지 구별).
        unknown_variables가 있으면 cause_variables에서 같은 뜻의 이름을 골라 다시 부른다."""
        result = similar_cases(
            cases or [],
            base_batch_no=base_batch_no or next(iter(exclude or ()), None),
            variables=variables,
        )
        return json.dumps(result, ensure_ascii=False, default=_json_default)

    return [get_past_cases, get_incident_status, find_similar_cases]
