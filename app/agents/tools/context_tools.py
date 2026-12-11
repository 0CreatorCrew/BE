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
from app.agents.tools._tooling import run_multi_tool as _run_multi
from app.agents.tools._tooling import run_tool as _run
from app.agents.tools.lookup import AggregateStat

BatchNosArg = Annotated[
    list[str],
    Field(
        min_length=1,
        max_length=lookup.MAX_BATCHES_PER_CALL,
        description="배치 번호 (예: ['851', '850']). 'Batch 851'처럼 써도 된다",
    ),
]


VariablesArg = Annotated[
    list[str] | None,
    Field(description="변수 이름(또는 화면 이름). list_variables로 확인한다"),
]


def build_context_tools(context_key: str = DEFAULT_CONTEXT_KEY) -> list[BaseTool]:
    """`state[context_key]`의 InvestigationContext를 읽는 조회 툴 4개 + 계산 툴 2개."""
    Ctx = Annotated[Any, InjectedState(context_key)]  # noqa: N806 — 타입 별칭

    @tool
    async def get_focus_batch(ctx: Ctx) -> str:
        """조사 대상 배치의 기본 정보(제품, 공정, 설비, 작업 시작·종료, 수율, 하한, 부족분,
        주성분 로트, 제조지시 수량(batch_size·batch_size_unit), 발생보고서 번호)와
        비교 범위(배치 수, 처음·마지막 배치)를 본다. 제조지시 수량·하한·작업 시각은 분석 변수
        목록에 없고 여기서만 읽는다."""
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

    @tool
    async def compare_batches(
        ctx: Ctx,
        base_batch_no: Annotated[str, Field(description="비교 기준 배치 (예: '850')")],
        batch_nos: BatchNosArg,
        variables: VariablesArg = None,
    ) -> str:
        """기준 배치 대비 대상 배치의 값 차이(diff = 대상 − 기준)와 변화율(%)을 계산한다.
        "850번과 851번 비교"처럼 두 배치를 견줄 때 쓴다. variables를 생략하면 수율.
        기록이 없는 값은 0으로 계산하지 않고 diff를 null로 두며 missing에 알린다."""
        return await _run(
            lookup.compare_batches,
            ctx,
            context_key,
            base_batch_no=base_batch_no,
            batch_nos=batch_nos,
            variables=variables,
        )

    @tool
    async def aggregate_values(
        ctx: Ctx,
        variables: Annotated[
            list[str],
            Field(min_length=1, description="변수 이름(또는 화면 이름)"),
        ],
        batch_nos: Annotated[
            list[str] | None,
            Field(
                max_length=lookup.MAX_BATCHES_PER_CALL,
                description="대상 배치. last_n과 함께 쓰지 않는다",
            ),
        ] = None,
        last_n: Annotated[int | None, Field(ge=1, le=500, description="표의 최근 N개 배치")] = None,
        stat: Annotated[AggregateStat, Field(description="mean | median | min | max")] = "mean",
    ) -> str:
        """여러 배치 값의 평균·중앙값·최솟값·최댓값을 계산한다 (예: 최근 10배치 평균 수율).
        둘 다 생략하면 표 전체. 기록이 없는 배치는 빼고 계산하고 n_used·missing_batches로 알린다."""
        return await _run(
            lookup.aggregate_values,
            ctx,
            context_key,
            variables=variables,
            batch_nos=batch_nos,
            last_n=last_n,
            stat=stat,
        )

    tools: list[BaseTool] = [
        get_focus_batch,
        get_batch_values,
        get_batch_records,
        find_batches,
        compare_batches,
        aggregate_values,
    ]
    for t in tools:
        t.handle_tool_error = True
    return tools


def build_cross_scope_tools(contexts_key: str) -> list[BaseTool]:
    """`state[contexts_key]`의 컨텍스트 목록(제품·공정 그룹별)을 읽는 툴.

    물어보기 세션처럼 서로 다른 제품의 배치를 함께 다룰 때만 붙인다.
    """
    Ctxs = Annotated[Any, InjectedState(contexts_key)]  # noqa: N806 — 타입 별칭

    @tool
    async def compare_across_products(
        ctxs: Ctxs,
        base_batch_no: Annotated[str, Field(description="기준 배치 번호")],
        batch_nos: BatchNosArg,
        variables: VariablesArg = None,
    ) -> str:
        """제품·공정이 다른 배치끼리 기록값을 나란히 비교한다 (diff = 대상 − 기준).
        같은 제품·공정의 배치끼리는 compare_batches를 쓴다. 평소 값·통계 비교는 하지 않는다.
        그 제품 데이터에 없는 변수는 기록 없음(null)이다."""
        return await _run_multi(
            lookup.compare_across_scopes,
            ctxs,
            contexts_key,
            base_batch_no=base_batch_no,
            batch_nos=batch_nos,
            variables=variables,
        )

    return [compare_across_products]
