"""통계 툴층. 그래프 state에서 분석 컨텍스트 하나만 꺼내 계산층(`analysis.py`)을 부르는 얇은 래퍼.

```python
# state["rca_context"]에 InvestigationContext가 있는 그래프
tools = build_stats_tools("rca_context")
```

- 컨텍스트는 `InjectedState(context_key)`로 주입된다. LLM이 보는 인자 스키마에는 나타나지 않는다.
- 에이전트 state의 다른 필드(가설, 6M 칸, 단계 …)는 툴과 무관하다. state를 바꿔도 키만 맞추면 된다.
- 입력 오류는 `ToolException` → `handle_tool_error=True`라
  ToolMessage(status="error")로 LLM에 돌아간다.
- 결과는 JSON 문자열 (ensure_ascii=False — 한국어 label 그대로).
"""

import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.prebuilt import InjectedState
from pydantic import Field

from app.agents.tools import analysis
from app.core.exceptions import StatsInputError
from app.schemas.investigation import Category6M, InvestigationContext
from app.schemas.stats import GroupSplit, RfTask

DEFAULT_CONTEXT_KEY = "context"

VariablesArg = Annotated[
    list[str] | None,
    Field(
        description="분석할 변수 이름(또는 화면 이름). 생략하면 원인 후보 변수 전체. "
        "이름은 list_variables 결과의 variable 값을 쓴다"
    ),
]
OutcomeArg = Annotated[str | None, Field(description="결과 변수. 생략하면 공정 수율(yield_pct)")]
AlphaArg = Annotated[float, Field(gt=0, lt=1, description="Holm 보정 후 유의수준")]


def _as_context(value: Any, context_key: str) -> InvestigationContext:
    if isinstance(value, InvestigationContext):
        return value
    if value is None:
        # 그래프 구성 오류 — LLM이 고칠 수 있는 문제가 아니므로 ToolException으로 감추지 않는다.
        raise RuntimeError(f"graph state has no '{context_key}' (InvestigationContext)")
    return InvestigationContext.model_validate(value)


async def _run(
    fn: Callable[..., Awaitable[dict[str, Any]]],
    ctx_value: Any,
    context_key: str,
    **kwargs: Any,
) -> str:
    ctx = _as_context(ctx_value, context_key)
    try:
        result = await fn(ctx, **kwargs)
    except StatsInputError as exc:
        raise ToolException(str(exc)) from exc
    return json.dumps(result, ensure_ascii=False)


def build_stats_tools(context_key: str = DEFAULT_CONTEXT_KEY) -> list[BaseTool]:
    """`state[context_key]`의 InvestigationContext를 읽는 통계 툴 6개."""
    Ctx = Annotated[Any, InjectedState(context_key)]  # noqa: N806 — 타입 별칭

    @tool
    async def list_variables(
        ctx: Ctx,
        category_6m: Annotated[
            Category6M | None, Field(description="6M 범주로 좁히기. 생략하면 전체")
        ] = None,
    ) -> str:
        """분석에 쓸 수 있는 변수 목록(이름, 화면 이름, 단위, 6M 범주, 값이 있는 배치 수)과
        조사 대상 배치, 비교 범위를 본다. 다른 통계 툴을 쓰기 전에 변수 이름을 여기서 확인한다."""
        return await _run(analysis.list_variables, ctx, context_key, category_6m=category_6m)

    @tool
    async def compare_to_usual(
        ctx: Ctx,
        variables: VariablesArg = None,
        top_k: Annotated[int, Field(ge=1, le=50, description="보여줄 줄 수")] = 10,
    ) -> str:
        """조사 대상 배치의 '이번 값'과 비교 배치 중앙값 '평소 값'을 나란히 본다.
        평소 분포에서 많이 벗어난(|z| 큰) 변수부터 나온다. 근거 자료 표·6M 칸 값에 쓴다."""
        return await _run(
            analysis.compare_to_usual, ctx, context_key, variables=variables, top_k=top_k
        )

    @tool
    async def detect_outliers(
        ctx: Ctx,
        variables: VariablesArg = None,
        z_threshold: Annotated[float, Field(gt=0, description="|z| 기준")] = 3.0,
        iqr_k: Annotated[float, Field(gt=0, description="IQR 배수 기준")] = 1.5,
        top_k: Annotated[int, Field(ge=1, le=50, description="보여줄 이상치 수")] = 10,
    ) -> str:
        """Z-score·IQR로 이상치를 찾는다. 조사 대상 배치가 있으면 그 배치가 비교 배치 분포에서
        벗어난 변수를, 없으면 전체 배치에서 튀는 값을 찾는다. 가설 후보를 고를 때 쓴다."""
        return await _run(
            analysis.detect_outliers,
            ctx,
            context_key,
            variables=variables,
            z_threshold=z_threshold,
            iqr_k=iqr_k,
            top_k=top_k,
        )

    @tool
    async def correlate_with_outcome(
        ctx: Ctx,
        variables: VariablesArg = None,
        outcome: OutcomeArg = None,
        alpha: AlphaArg = 0.05,
        top_k: Annotated[int, Field(ge=1, le=50, description="보여줄 변수 수")] = 10,
    ) -> str:
        """변수와 결과(기본: 공정 수율)의 Spearman 순위상관을 Holm 보정해 검정한다.
        '수율과의 관계 확인'에 쓴다. 상관은 인과가 아니다."""
        return await _run(
            analysis.correlate_with_outcome,
            ctx,
            context_key,
            variables=variables,
            outcome=outcome,
            alpha=alpha,
            top_k=top_k,
        )

    @tool
    async def compare_groups(
        ctx: Ctx,
        variables: VariablesArg = None,
        groups: Annotated[
            GroupSplit | None,
            Field(
                description="변수 값으로 사례/대조 그룹 나누기. 생략하면 조사 대상 배치 vs 나머지"
            ),
        ] = None,
        alpha: AlphaArg = 0.05,
        top_k: Annotated[int, Field(ge=1, le=50, description="보여줄 변수 수")] = 10,
    ) -> str:
        """두 그룹의 분포 차이를 Mann-Whitney U(Holm 보정)로 검정한다.
        예: 수율이 하한보다 낮은 배치 vs 나머지, 조치 후 배치 vs 조치 전 배치."""
        return await _run(
            analysis.compare_groups,
            ctx,
            context_key,
            variables=variables,
            groups=groups,
            alpha=alpha,
            top_k=top_k,
        )

    @tool
    async def rank_factors(
        ctx: Ctx,
        variables: VariablesArg = None,
        outcome: OutcomeArg = None,
        task: Annotated[
            RfTask, Field(description="regression: 연속 결과, classification: 0/1 결과")
        ] = RfTask.REGRESSION,
        top_k: Annotated[
            int, Field(ge=1, le=20, description="조사 대상 배치마다 보여줄 기여 변수 수")
        ] = 5,
    ) -> str:
        """RandomForest + SHAP으로 결과(기본: 공정 수율)에 영향을 준 변수 순위와, 조사 대상 배치의
        결과를 끌어내린/올린 변수를 본다. '영향을 준 인자'에 쓴다. 중요도는 인과가 아니다."""
        return await _run(
            analysis.rank_factors,
            ctx,
            context_key,
            variables=variables,
            outcome=outcome,
            task=task,
            top_k=top_k,
        )

    tools: list[BaseTool] = [
        list_variables,
        compare_to_usual,
        detect_outliers,
        correlate_with_outcome,
        compare_groups,
        rank_factors,
    ]
    for t in tools:
        t.handle_tool_error = True
    return tools
