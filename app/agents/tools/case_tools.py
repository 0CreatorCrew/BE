"""지난 사건 툴: RCA 근본원인과 실제로 수행한 CAPA 조치를 본다 (DB 조회 없음).

서비스가 `state[cases_key]`에 지난 사건 목록(dict, `PastCase` 모양)을 넣는다. 툴은 거르기만 한다.

```python
tools = build_case_tools("past_cases")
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


def find_cases(
    cases: list[dict[str, Any]],
    *,
    batch_nos: list[str] | None = None,
    product_code: str | None = None,
) -> dict[str, Any]:
    """배치 번호·제품으로 지난 사건을 거른다. 조건이 없으면 최근 사건.

    찾는 배치가 지난 사건에 없으면 `not_found`에 남긴다 (사건이 없거나 RCA가 끝나지 않은 배치).
    """
    wanted = [normalize_batch_no(b) for b in batch_nos or []]
    found = [
        c
        for c in cases
        if (not wanted or c["batch_no"] in wanted)
        and (product_code is None or c["product_code"] == product_code)
    ]
    return {
        "status": "ok" if found else "no_results",
        "n_cases": len(found),
        "cases": found[:MAX_CASES],
        "not_found": [b for b in wanted if all(c["batch_no"] != b for c in cases)],
    }


def build_case_tools(cases_key: str) -> list[BaseTool]:
    Cases = Annotated[Any, InjectedState(cases_key)]  # noqa: N806 — 타입 별칭

    @tool
    async def get_past_cases(
        cases: Cases,
        batch_nos: Annotated[
            list[str] | None,
            Field(max_length=10, description="사건 배치 번호 (예: ['717']). 생략하면 최근 사건"),
        ] = None,
        product_code: Annotated[str | None, Field(description="제품 코드로 좁힌다")] = None,
    ) -> str:
        """지난 사건(RCA 승인 뒤)의 근본원인(R1…, 6M)과 실제로 수행한 CAPA 조치(조치 내용,
        진행 상태, 실제 완료일, 실행 증빙, 유효성 판정)를 본다. RCA 보고서에 나온 과거 사례가 어떻게
        처리됐는지 물을 때 쓴다. 실제 완료일이 null이면 수행 기록이 없는 것이다."""
        result = find_cases(cases or [], batch_nos=batch_nos, product_code=product_code)
        return json.dumps(result, ensure_ascii=False, default=_json_default)

    return [get_past_cases]
