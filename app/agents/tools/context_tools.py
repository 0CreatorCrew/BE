"""컨텍스트 조회 툴층. state의 InvestigationContext에서 배치 값·기록을 찾아 준다 (DB 조회 없음).

```python
tools = build_context_tools("rca_context")
```
계산은 `lookup.py`. 주입·오류 변환·JSON은 통계 툴과 같은 `_tooling.py`.
"""

from typing import Annotated, Any

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import InjectedState
from pydantic import Field

from app.agents.tools import lookup
from app.agents.tools._tooling import DEFAULT_CONTEXT_KEY
from app.agents.tools._tooling import run_tool as _run

BatchNosArg = Annotated[
    list[str],
    Field(
        min_length=1,
        max_length=lookup.MAX_BATCHES_PER_CALL,
        description="배치 번호 (예: ['851', '850']). 'Batch 851'처럼 써도 된다",
    ),
]


def build_context_tools(context_key: str = DEFAULT_CONTEXT_KEY) -> list[BaseTool]:
    """`state[context_key]`의 InvestigationContext를 읽는 조회 툴 4개."""
    Ctx = Annotated[Any, InjectedState(context_key)]  # noqa: N806 — 타입 별칭

    @tool
    async def get_focus_batch(ctx: Ctx) -> str:
        """조사 대상 배치의 기본 정보(제품, 공정, 설비, 작업 시작·종료, 수율, 하한, 부족분,
        주성분 로트, 배치 크기, 발생보고서 번호)와 비교 범위(배치 수, 처음·마지막 배치)를 본다."""
        return await _run(lookup.get_focus_batch, ctx, context_key)

    @tool
    async def get_batch_values(
        ctx: Ctx,
        batch_nos: BatchNosArg,
        variables: Annotated[
            list[str] | None,
            Field(description="볼 변수 이름(또는 화면 이름). 생략하면 수율과 원인 후보 변수 전체"),
        ] = None,
    ) -> str:
        """여러 배치의 변수 값을 나란히 보고, 평소 값(비교 배치 중앙값)과 견준다.
        유사 사례 비교 표(예: Batch 851 vs 850의 수율·셋업 폐기·셋업 시간)에 쓴다."""
        return await _run(
            lookup.get_batch_values, ctx, context_key, batch_nos=batch_nos, variables=variables
        )

    @tool
    async def get_batch_records(ctx: Ctx, batch_nos: BatchNosArg) -> str:
        """배치의 숫자가 아닌 기록을 본다: 쓴 설비, 주성분 로트, 작업 시작·종료 시각,
        정지 사유, 수율 이탈 사유, 셋업 폐기 출처.
        5 Why 답(예: 정지 사유 기록 없음)의 근거에 쓴다."""
        return await _run(lookup.get_batch_records, ctx, context_key, batch_nos=batch_nos)

    @tool
    async def find_batches(
        ctx: Ctx,
        material_lot: Annotated[str | None, Field(description="주성분 로트 번호 (예: 205)")] = None,
        equipment: Annotated[str | None, Field(description="설비 이름 (예: 타정기 2)")] = None,
        limit: Annotated[int, Field(ge=1, le=50, description="최대 배치 수 (최근 것)")] = 20,
    ) -> str:
        """같은 주성분 로트나 같은 설비를 쓴 배치를 찾는다 (조건을 둘 다 주면 AND).
        유사 사례 후보를 고를 때 쓴다. 배치마다 수율도 함께 나온다."""
        return await _run(
            lookup.find_batches,
            ctx,
            context_key,
            material_lot=material_lot,
            equipment=equipment,
            limit=limit,
        )

    tools: list[BaseTool] = [get_focus_batch, get_batch_values, get_batch_records, find_batches]
    for t in tools:
        t.handle_tool_error = True
    return tools
