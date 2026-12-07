"""통계 툴 실행 로그에 변수명·값이 남지 않는다 (stats 로그는 메타데이터만)."""

import logging

import pytest

from app.agents.tools import analysis
from app.schemas.investigation import InvestigationContext

pytestmark = pytest.mark.anyio


async def test_stats_tool_logs_have_no_variable_names_or_values(
    ctx: InvestigationContext, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    await analysis.compare_to_usual(ctx)
    await analysis.correlate_with_outcome(ctx)

    assert caplog.records, "stats analysis finished 로그가 있어야 한다"
    text = "\n".join(
        f"{r.getMessage()} {r.__dict__}" for r in caplog.records if r.name.startswith("app.")
    )
    for secret in ("setup_duration_min", "셋업 시간", "212.0", "api_water"):
        assert secret not in text
