"""모델 조합 비교 지표 (scripts/model_metrics.py) — 서버 로그 → metrics.json → 조합 판정."""

import json
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import START, MessagesState, StateGraph

from app.agents import Agent, AgentRegistry
from app.agents.model_routing import task_config
from app.core.config import Settings
from app.core.llm_models import ModelPrice, ModelTask, OpenAIModelName
from app.core.logging_config import JsonFormatter, LogContextFilter
from app.schemas.agent import EndUser
from app.services.agent_service import AgentService

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import model_metrics  # noqa: E402

pytestmark = pytest.mark.anyio

LUNA = OpenAIModelName.GPT_6_LUNA
T0 = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)


def _line(msg: str, at: datetime = T0, **fields: Any) -> str:
    return json.dumps({"ts": at.isoformat(), "level": "INFO", "msg": msg, **fields})


def _run(agent_id: str, **fields: Any) -> str:
    base = {
        "agent_id": agent_id,
        "status": "ok",
        "duration_ms": 1000.0,
        "llm_calls": 2,
        "input_tokens": 100,
        "output_tokens": 10,
        "tool_calls": 4,
        "tool_errors": 1,
        "cost_usd": 0.01,
        "models": "gpt-6-luna",
        "structured_errors": {},
        "tasks": {"rca.draft": {"calls": 1, "duration_ms": 500.0, "input_tokens": 50}},
    }
    return _line(model_metrics.RUN_FINISHED, **(base | fields))


def test_read_log_keeps_json_lines_in_time_window(tmp_path: Path) -> None:
    log = tmp_path / "server.log"
    log.write_text(
        "\n".join(
            [
                "INFO:     Uvicorn running on http://127.0.0.1:8000",  # JSON이 아님
                _run("rca", at=T0 - timedelta(minutes=1)),  # 시작 전
                _run("rca"),
                "{broken json",
                _run("chat", at=T0 + timedelta(minutes=5)),
                _run("chat", at=T0 + timedelta(hours=1)),  # 끝난 뒤
            ]
        ),
        encoding="utf-8",
    )

    records = model_metrics.read_log(log, since=T0, until=T0 + timedelta(minutes=10))

    assert [r["agent_id"] for r in records] == ["rca", "chat"]


def test_agent_metrics_sums_runs_and_tasks() -> None:
    records = [
        json.loads(_run("rca")),
        json.loads(_run("rca", duration_ms=3000.0, status="error", structured_errors={"x": 2})),
        json.loads(_run("chat", cost_usd=None, tool_calls=0, tool_errors=0, models="")),
    ]

    agents = model_metrics.agent_metrics(records)

    rca = agents["rca"]
    assert (rca["runs"], rca["failed_runs"], rca["duration_ms_median"]) == (2, 1, 2000.0)
    assert (rca["tool_calls"], rca["tool_errors"], rca["tool_error_rate"]) == (8, 2, 0.25)
    assert rca["cost_usd"] == 0.02
    assert rca["structured_errors"] == 2
    assert rca["tasks"]["rca.draft"] == {
        "calls": 2,
        "duration_ms": 1000.0,
        "input_tokens": 100,
        "output_tokens": 0,
    }
    assert rca["models"] == ["gpt-6-luna"]
    chat = agents["chat"]
    assert chat["cost_usd"] is None  # 단가 없는 실행이 섞이면 합계를 내지 않는다
    assert chat["tool_error_rate"] is None


def test_rca_evidence_and_capa_rejections() -> None:
    records = [
        {"msg": model_metrics.FIVE_WHY_VERIFIED, "cited": 4, "accepted": 3, "downgraded": 1},
        {"msg": model_metrics.FIVE_WHY_VERIFIED, "cited": 0, "accepted": 0, "downgraded": 0},
        {"msg": model_metrics.CAPA_REJECTED},
        {"msg": model_metrics.CAPA_REJECTED},
        {"msg": "other"},
    ]

    evidence = model_metrics.rca_evidence(records)

    assert (evidence["hypotheses"], evidence["acceptance_rate"]) == (2, 0.75)
    assert model_metrics.capa_rejections(records) == 2
    assert model_metrics.rca_evidence([])["acceptance_rate"] is None


def test_chat_metrics_and_scenario_quality() -> None:
    rows = [
        {
            "attempts": [
                {"wrong": [], "ttft_sec": 1.0, "total_sec": 5.0},
                {"wrong": ["'851' 없음"], "ttft_sec": None, "total_sec": 9.0},
            ]
        }
    ]
    checks = [("RCA R1 원인", True, ""), ("알림 8건", False, ""), ("챗봇 [loaded] pro", False, "")]

    chat = model_metrics.chat_metrics(rows)
    quality = model_metrics.scenario_quality(checks)

    assert chat == {"attempts": 2, "pass_rate": 0.5, "ttft_p95_sec": 1.0, "total_p95_sec": 9.0}
    assert model_metrics.chat_metrics([]) is None
    assert quality == {"passed": 1, "total": 2, "failed": ["알림 8건"]}  # 챗봇 검사는 따로


def _metrics(label: str, **overrides: Any) -> dict[str, Any]:
    values = {
        "cost_usd": 0.05,
        "tool_error_rate": 0.1,
        "acceptance_rate": 0.8,
        "capa_rejected": 2,
        "rca_duration_sec": 100.0,
        "ttft_p95_sec": 2.0,
        "pass_rate": 0.9,
        "passed": 5,
    } | overrides
    return {
        "label": label,
        "rca_duration_sec": values["rca_duration_sec"],
        "rca_evidence": {"acceptance_rate": values["acceptance_rate"]},
        "capa_rejected": values["capa_rejected"],
        "chat": {
            "pass_rate": values["pass_rate"],
            "ttft_p95_sec": values["ttft_p95_sec"],
            "total_p95_sec": 10.0,
        },
        "scenario": {"passed": values["passed"], "total": 5, "failed": []},
        "totals": {
            "cost_usd": values["cost_usd"],
            "tool_error_rate": values["tool_error_rate"],
            "structured_errors": 0,
        },
    }


def test_cheaper_combination_that_keeps_quality_passes_every_condition() -> None:
    base = model_metrics.summarize([_metrics("base"), _metrics("base", rca_duration_sec=120.0)])
    cheaper = model_metrics.summarize(
        [_metrics("light", cost_usd=0.02, ttft_p95_sec=1.5, rca_duration_sec=90.0)] * 3
    )

    assert (base["runs"], base["rca_duration_sec"]) == (2, 110.0)  # 회차 중앙값
    verdicts = {name: verdict for name, verdict, _ in model_metrics.judge(base, cheaper)}
    assert set(verdicts.values()) == {"PASS"}


def test_combination_failing_any_condition_is_rejected() -> None:
    base = model_metrics.summarize([_metrics("base")])
    worse = model_metrics.summarize(
        [_metrics("x", cost_usd=0.01, tool_error_rate=0.3, passed=4), _metrics("x", cost_usd=0.01)]
    )
    no_cost = model_metrics.summarize([_metrics("y", cost_usd=None)])

    verdicts = {name: verdict for name, verdict, _ in model_metrics.judge(base, worse)}
    assert verdicts["품질: 시나리오 검사 모든 회차 PASS"] == "FAIL"  # 한 회차라도 실패
    assert verdicts["도구 정확도: 툴 오류율"] == "FAIL"  # 중앙값 0.2 > 0.1
    assert verdicts["비용: 실행당 추정 비용"] == "PASS"
    same_cost = {n: v for n, v, _ in model_metrics.judge(base, base)}
    assert same_cost["비용: 실행당 추정 비용"] == "FAIL"  # 비용은 기준보다 낮아야 한다
    missing = {n: v for n, v, _ in model_metrics.judge(base, no_cost)}
    assert missing["비용: 실행당 추정 비용"] == "N/A"


def test_comparison_table_shows_change_from_base() -> None:
    groups = {
        "base": model_metrics.summarize([_metrics("base")]),
        "light": model_metrics.summarize([_metrics("light", cost_usd=0.025)]),
    }

    table = model_metrics.comparison_table(groups, "base")

    assert table[0] == "| 지표 | base (1회) | light (1회) |"
    cost_row = next(line for line in table if line.startswith("| 실행당 추정 비용"))
    assert cost_row == "| 실행당 추정 비용 (USD) | 0.05 | 0.025 (-50%) |"


async def test_metrics_read_the_log_the_server_writes(tmp_path: Path) -> None:
    """서버가 남기는 `agent run finished` JSON을 그대로 읽는다 (필드 이름이 어긋나지 않게)."""

    async def node(state: MessagesState, config: RunnableConfig) -> dict:
        model = GenericFakeChatModel(
            messages=iter(
                [
                    AIMessage(
                        content="ok",
                        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                        response_metadata={"model_name": "gpt-6-luna"},
                    )
                ]
            )
        )
        reply = await model.ainvoke(state["messages"], task_config(config, ModelTask.RCA_DRAFT))
        return {"messages": [reply]}

    builder = StateGraph(MessagesState)
    builder.add_node("node", node)
    builder.add_edge(START, "node")
    registry = AgentRegistry()
    registry.register("rca", Agent(description="rca", graph_like=builder.compile(), chat=False))
    settings = Settings(_env_file=None, MODEL_PRICING={LUNA: ModelPrice(input=0.1, output=0.5)})

    log_file = tmp_path / "server.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    handler.addFilter(LogContextFilter())  # 서버 핸들러와 같이 agent_id 등 context를 붙인다
    service_logger = logging.getLogger("app.services.agent_service")
    service_logger.addHandler(handler)
    try:
        await AgentService(registry, settings).run_state(
            "rca", {"messages": []}, end_user=EndUser(id="t", source="client")
        )
    finally:
        service_logger.removeHandler(handler)
        handler.close()

    metrics = model_metrics.build("default", model_metrics.read_log(log_file), [], [], 1.0)

    rca = metrics["agents"]["rca"]
    assert (rca["runs"], rca["llm_calls"], rca["input_tokens"]) == (1, 1, 10)
    assert rca["cost_usd"] == pytest.approx((10 * 0.1 + 5 * 0.5) / 1_000_000)
    assert rca["tasks"]["rca.draft"]["calls"] == 1
    assert rca["models"] == ["gpt-6-luna"]
    assert metrics["totals"]["cost_usd"] == rca["cost_usd"]
