"""지난 사건 툴: RCA 근본원인과 실제로 수행한 CAPA 조치를 본다 (DB 조회 없음).

서비스가 `state[cases_key]`에 사건 목록(dict, 발생 일시 최신순)을 넣는다. 툴은 거르기만 한다.

- 배치를 주면 그 배치의 사건 (진행 중이어도).
- 배치를 주지 않으면 **"저번" 사건**: RCA 근본원인이 승인된 사건 중 가장 최근 것부터.
  `state[exclude_key]`(지금 대화에서 보던 배치)의 사건은 뺀다 — "지금 851을 보다가 '저번에는?'"이
  851 자신을 가리키지 않게. 결정적 규칙이라 LLM이 고르지 않는다.
- 어느 쪽이든 종결되지 않은 사건은 `in_progress`로 따로 알린다.

```python
tools = build_case_tools("past_cases", "case_exclude")
```
"""

import json
from typing import Annotated, Any

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import InjectedState
from pydantic import Field

from app.agents.tools._tooling import _json_default
from app.agents.tools.lookup import normalize_batch_no

MAX_CASES = 5
IN_PROGRESS_FIELDS = ("incident_no", "batch_no", "occurred_at", "display_status")


def find_cases(
    cases: list[dict[str, Any]],
    *,
    batch_nos: list[str] | None = None,
    product_code: str | None = None,
    exclude_batches: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """배치 번호·제품으로 사건을 거른다. 배치가 없으면 원인이 확정된 가장 최근 사건부터.

    찾는 배치가 사건 목록에 없으면 `not_found`에 남긴다 (사건이 없는 배치).
    """
    wanted = [normalize_batch_no(b) for b in batch_nos or []]
    excluded = sorted({normalize_batch_no(b) for b in exclude_batches} - set(wanted))
    in_product = [c for c in cases if product_code is None or c["product_code"] == product_code]
    if wanted:
        selection = "batches"
        found = [c for c in in_product if c["batch_no"] in wanted]
    else:
        selection = "latest"
        found = [c for c in in_product if c["rca_approved"] and c["batch_no"] not in excluded]
    return {
        "status": "ok" if found else "no_results",
        "selection": selection,
        "n_cases": len(found),
        "cases": found[:MAX_CASES],
        "excluded_batches": [] if wanted else excluded,
        "in_progress": [{k: c[k] for k in IN_PROGRESS_FIELDS} for c in cases if not c["closed"]][
            :MAX_CASES
        ],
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


def build_case_tools(cases_key: str, exclude_key: str) -> list[BaseTool]:
    """`exclude_key`: "저번" 사건에서 뺄 배치 목록이 든 state 키."""
    Cases = Annotated[Any, InjectedState(cases_key)]  # noqa: N806 — 타입 별칭
    Exclude = Annotated[Any, InjectedState(exclude_key)]  # noqa: N806

    @tool
    async def get_past_cases(
        cases: Cases,
        exclude: Exclude,
        batch_nos: Annotated[
            list[str] | None,
            Field(max_length=10, description="사건 배치 번호 (예: ['717']). 생략: 최근 사건"),
        ] = None,
        product_code: Annotated[str | None, Field(description="제품 코드로 좁힌다")] = None,
    ) -> str:
        """지난 사건의 근본원인(R1…, 6M)과 실제로 수행한 CAPA 조치(조치 내용, 진행 상태,
        실제 완료일, 실행 증빙, 유효성 판정)를 본다. '저번에 수율이 떨어졌을 때 원인',
        '지난번 일탈 조치', '717 때 원인'처럼 지난 사건을 물을 때 쓴다.
        batch_nos를 생략하면 원인이 확정된 가장 최근 사건부터 준다 (지금 보던 배치의 사건은
        서버가 뺀다). 사건마다 사건 번호·배치·발생일·공정 수율·하한이 있다. in_progress는 아직
        종결되지 않은 사건이다. 실제 완료일이 null이면 수행 기록이 없는 것이다."""
        result = find_cases(
            cases or [],
            batch_nos=batch_nos,
            product_code=product_code,
            exclude_batches=exclude or (),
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

    return [get_past_cases, get_incident_status]
