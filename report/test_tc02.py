"""TC-02 (FR-02): 일탈 배치 717·851의 RCA — 채택 원인의 근거와 RCA 보고서 초안.

    uv run pytest report/test_tc02.py -s                 # 6종 데이터만 (LLM 안 씀)
    RUN_LLM_TC=1 uv run pytest report/test_tc02.py -s    # + RCA·CAPA 초안·Judge 2회씩 (과금)

(본문) RCA가 6종 데이터(DATA_KINDS)를 모두 받아 조사 배치와 비교 배치를 견준다.
  시연 데이터에는 원료 시험이 없어, 임시 DB에 합성값(모든 로트가 같은 적합값)을 넣는다.
① 채택 원인마다 분석 근거와 근거 문서가 각 1건 이상, 시나리오마다 관련 배치(유사 사례)가 1건 이상.
  근거 문서는 Agent가 그 원인에 실제로 인용한 문서만 센다: 5 Why의 KGMP 조항·원인 논문, 또는
  RCA 승인 뒤 같은 원인(R1 …)의 CAPA 초안이 인용한 사내 SOP·KGMP (지난 사례 인용은 뺀다).
  5 Why는 배치 기록·통계로 원인을 확인하고 문서 인용은 선택이라, 원인별 문서는 주로 CAPA에서 나온다.
② 보고서 초안에 6M별 가설과 판정, 가설별 5 Why 결과(못 한 가설은 이유), 근본원인,
  조사 범위와 한계가 있다.
시간·토큰(RCA만)·5 Why의 문서 인용 수·Judge 심사는 참고로만 출력한다 (합격 여부와 무관).

717은 종결 사건이라 임시 DB에서 이전 RCA·CAPA·완료보고서를 지우고 다시 분석한다 (정답이 새지 않게).
실행 결과는 scripts/out/tc02-rca/{배치}.json에 남긴다 (gitignore).
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import BaseModel, Field

from app.agents import agent_registry
from app.core.batch_variables import IPC_PREFIX, MATERIAL_PREFIX, TABLETING_COLUMNS
from app.core.config import get_settings
from app.core.embeddings import get_embedder
from app.core.llm import get_model
from app.core.llm_models import OpenAIModelName
from app.db import Database
from app.db.vector import vector_database
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.schemas.investigation import InvestigationContext, VariableInfo
from app.schemas.rca_agent import CATEGORY_ORDER
from app.services.capa_agent_service import capa_runs
from app.services.investigation_context_service import InvestigationContextService
from app.services.rca_service import rca_runs
from tests.db.test_seed import (
    SeedDb,
    _load_demo,
    _login,
    _ok,
    seed_database,  # noqa: F401 (fixture)
    seed_db,  # noqa: F401 (fixture)
)

pytestmark = pytest.mark.anyio
llm = pytest.mark.skipif(not os.getenv("RUN_LLM_TC"), reason="RUN_LLM_TC=1일 때만 (과금)")

OUT = Path(__file__).resolve().parents[1] / "scripts" / "out" / "tc02-rca"
DOCUMENT_TOOLS = {"search_regulation", "search_literature"}
"""근거 문서를 찾는 툴 (KGMP 조항, 원인 논문)."""
REOPEN = (
    "TRUNCATE rca_report, completion_report CASCADE;"
    " UPDATE incident_report SET status = 'RCA 진행 중' WHERE incident_no = 'INC-SIM-17-717'"
)
DATA_KINDS = ("배치 기록", "타정 기록", "설비 이력", "IPC", "환경 기록", "원료 시험")
MATERIAL_TESTS = """
INSERT INTO material_test_item (item_code, item_name, unit)
VALUES ('assay', '함량', '%'), ('total_impurities', '총 불순물', '%');
INSERT INTO material_lot_test_result
    (test_seq, mt_item_id, material_lot_no, material_id, spec, measured_value, judgement)
SELECT 1, i.mt_item_id, l.material_lot_no, l.material_id, v.spec, v.measured, '적합'
FROM material_lot l CROSS JOIN material_test_item i
JOIN (VALUES ('assay', '98.0~102.0', 99.8), ('total_impurities', '0.5 이하', 0.05))
    v (code, spec, measured) ON v.code = i.item_code
"""
"""합성 원료 시험값. 로트마다 같은 적합값이라 정답 원인을 알려 주지도, 흐리지도 않는다."""


class Verdict(BaseModel):
    reason: str = Field(description="판단 이유 한두 문장. 틀린 곳이 있으면 그 문장을 인용한다")
    ok: bool


class Rubric(BaseModel):
    five_why: Verdict = Field(
        description="채택된 원인의 5 Why가 수율 미달에서 시작해 앞 답이 다음 질문의 원인으로 "
        "이어진다. 인과가 끊기거나 거꾸로면 false. 더 못 밝힌 이유를 적고 멈춘 것은 괜찮다"
    )
    six_m: Verdict = Field(
        description="자재·방법·측정·설비·인력·환경 6개를 모두 검토했고 칸마다 가설과 판정이 있다. "
        "데이터가 없으면 미확인으로 밝힌 것도 검토로 본다"
    )
    consistency: Verdict = Field(
        description="채택한 원인과 판정이 제시한 근거 수치의 크기·방향과 모순되지 않는다"
    )
    sources: Verdict = Field(
        description="채택된 원인의 확인 근거마다 출처(조회한 기록·통계 또는 문서)가 적혀 있다"
    )


JUDGE = (
    "너는 제약 품질 부서의 RCA 보고서 심사자다. 아래 RCA 결과를 항목별로 엄격하게 심사한다. "
    "주어진 내용만 보고 판단하고, 어느 항목이든 명확한 위반이 있을 때만 ok=false로 한다."
)


@pytest.fixture(scope="module")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module", autouse=True)
async def _one_loop(anyio_backend: str):
    """모듈 전체가 이벤트 루프 하나를 쓴다 (캐시된 LLM 클라이언트가 닫힌 루프에 묶이지 않게)."""
    yield


class RunLog(logging.Handler):
    """`agent run finished` 로그 (참고용 토큰·호출 수)."""

    def __init__(self) -> None:
        super().__init__()
        self.run: dict[str, Any] = {}

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage() == "agent run finished":
            keys = ("status", "input_tokens", "output_tokens", "llm_calls", "tool_calls")
            self.run = {k: getattr(record, k, None) for k in keys}


@pytest.fixture
async def run_log():
    settings = get_settings()
    vector_database.connect(
        settings.QDRANT_URL,
        settings.QDRANT_API_KEY.get_secret_value(),
        timeout=settings.QDRANT_TIMEOUT_SECONDS,
    )
    get_embedder()
    agent_registry.attach_memory(InMemorySaver(), InMemoryStore())  # CAPA 흐름용
    handler = RunLog()
    log = logging.getLogger("app.services.agent_service")
    log.addHandler(handler)
    yield handler
    log.removeHandler(handler)
    await vector_database.disconnect()


def _data_kind(v: VariableInfo) -> str:
    if v.name.startswith(MATERIAL_PREFIX):
        return "원료 시험"
    if v.name.startswith(IPC_PREFIX):
        return "환경 기록" if v.category_6m == "환경" else "IPC"
    if v.source_system == "설비 이력":
        return "설비 이력"
    return "타정 기록" if v.name in TABLETING_COLUMNS else "배치 기록"


def _check_data(ctx: InvestigationContext) -> dict[str, tuple[bool, Any]]:
    """RCA 입력에 6종 데이터가 있다. 조사 배치와 비교 배치 값이 모두 있는 변수만 센다."""
    found: dict[str, list[str]] = {kind: [] for kind in DATA_KINDS}
    focus = ctx.table.row_ids.index(ctx.focus.batch_no)
    for name, values in ctx.table.features.items():
        others = values[:focus] + values[focus + 1 :]
        if values[focus] is not None and any(v is not None for v in others):
            found[_data_kind(ctx.variables[name])].append(ctx.variables[name].label)
    missing = [kind for kind, labels in found.items() if not labels]
    counts = {kind: len(labels) for kind, labels in found.items()}
    return {"6종 데이터": (not missing, f"변수 수 {counts} 빠진 데이터 {missing}")}


async def _rca_input(database: Database, incident_id: int) -> InvestigationContext:
    """RCA가 그래프에 넣는 것과 같은 컨텍스트 (RcaService._execute)."""
    async with database.transaction() as session:
        service = InvestigationContextService(BatchAnalysisRepository(session))
        return await service.build_context(incident_id)


def _check_causes(
    result: dict[str, Any], labels: list[str], capa_documents: list[dict[str, Any]]
) -> dict[str, tuple[bool, Any]]:
    """① 채택 원인(R1, R2 …)마다 분석 근거·근거 문서, 사건의 유사 사례."""
    analysis: dict[str, list[str]] = {label: [] for label in labels}
    documents: dict[str, list[str]] = {label: [] for label in labels}
    for card in result["five_whys"]:
        label = card["cause_label"]  # 같은 원인으로 묶인 가설은 같은 R 번호
        if label not in analysis:
            continue
        for step in card["steps"]:
            for e in step["evidence"]:
                if not e["ref"]:
                    continue
                if e["kind"] == "document" and e["tool"] in DOCUMENT_TOOLS:
                    where = f"{e['ref']['label']} {e['ref']['location'] or ''}".strip()
                    documents[label].append(f"[5 Why] {where}")
                elif e["kind"] in ("stat", "record"):  # 추정 Why에 붙은 근거도 센다
                    analysis[label].append(e["summary"])
    for d in capa_documents:
        if d["reference"]:  # 지난 일탈 사례는 이 원인의 근거가 아니다
            continue
        for label in {a.split("-")[1] for a in d["action_ids"]} & set(labels):  # CA-R1-01 → R1
            where = f"{d['document']} {d['location'] or ''}".strip()
            documents[label].append(f"[CAPA {d['source']}] {where}")
    for f in result["factors"]:  # 근거 자료 화면의 인자 (이번 값·평소 값)
        for label in set(f["related_causes"]) & set(labels):
            if f["current_value"] and f["usual_value"]:
                analysis[label].append(f"{f['label']} {f['current_value']} / {f['usual_value']}")
    # 유사 사례는 원인이 아니라 사건 단위로 나온다. 값이 실제로 비교된 배치만 센다
    similar = [
        f"{c['batch_no']} ({c['reason']})"
        for c in result["similar_cases"]
        if any(r["focus_value"] is not None and r["case_value"] is not None for r in c["rows"])
    ]
    return {
        "① 채택된 원인": (bool(labels), labels),
        "① 원인별 분석 근거": (bool(labels) and all(analysis.values()), analysis),
        "① 시나리오별 유사 사례": (bool(similar), similar),
        "① 원인별 근거 문서(5Why·CAPA 인용)": (bool(labels) and all(documents.values()), documents),
    }


def _check_report(sections: dict[str, Any]) -> dict[str, tuple[bool, Any]]:
    """② RCA 보고서 초안의 필수 내용."""
    by_category = {
        c["category_6m"]: [h for h in c["hypotheses"] if h["statement"] and h["review_status"]]
        for c in sections["fishbone"]["categories"]
    }
    no_hypothesis = [c for c in CATEGORY_ORDER if not by_category.get(c)]
    chains = {c["hypothesis_code"]: c["whys"] for c in sections["five_why"]["chains"]}
    no_why = []
    for h in (h for items in by_category.values() for h in items):
        whys = chains.get(h["code"], [])
        answered = bool(whys) and all(w["question"] and w["answer"] for w in whys)
        # 5 Why를 못 한 가설은 판정하지 못한 이유가 결과다
        unknown = h["review_status"] in ("보류", "미확인") and h["rationale"]
        if not (answered or unknown):
            no_why.append(h["code"])
    causes = sections["root_causes"]["items"]
    scope = sections["basic"]["investigation_scope"]["value"] or ""
    limitations = sections["undetermined"]["limitations"]["value"] or ""
    return {
        "② 6M별 가설과 판정": (not no_hypothesis, f"빠진 6M {no_hypothesis}"),
        "② 가설별 5Why": (
            bool(chains) and not no_why,
            f"{ {k: len(v) for k, v in chains.items()} } 빠진 가설 {no_why}",
        ),
        "② 근본원인": (
            bool(causes)
            and all(c["cause_desc"]["value"] and c["adoption_evidence"]["value"] for c in causes),
            [f"{c['label']} {c['cause_desc']['value']}" for c in causes],
        ),
        "② 조사 범위": (bool(scope.strip()), scope),
        "② 조사 한계": (bool(limitations.strip()), limitations),
    }


async def _capa_documents(client: AsyncClient, incident_id: int, rca_id: int) -> list[dict]:
    """RCA를 발송·승인해 CAPA 초안까지 쓰고, 초안이 인용한 문서를 돌려준다 (못 쓰면 빈 목록)."""
    await _ok(client, "POST", f"/rca/{incident_id}/report/submit")
    await _login(client, "qa")
    await _ok(client, "POST", f"/rca/{incident_id}/report/approve")  # 승인하면 CAPA가 시작된다
    await capa_runs.wait(rca_id)
    capa = await client.get(f"/api/v1/capa/{incident_id}")
    return capa.json()["document_evidence"] if capa.status_code == 200 else []


async def _judge(result: dict[str, Any]) -> dict[str, Any]:
    """참고용 심사. 실패해도 테스트는 계속한다."""
    body = {k: v for k, v in result.items() if k not in ("steps", "run", "similar_cases")}
    body["factors"] = [{k: v for k, v in f.items() if k != "series"} for f in result["factors"]]
    model = get_model(OpenAIModelName.GPT_61_TERRA).with_structured_output(Rubric)
    try:
        rubric = await model.ainvoke(
            [("system", JUDGE), ("user", json.dumps(body, ensure_ascii=False))]
        )
        return rubric.model_dump()
    except Exception as exc:  # 참고용이라 LLM 오류로 합격 여부가 바뀌지 않게 한다
        return {"error": {"ok": False, "reason": type(exc).__name__}}


INCIDENT_717 = "SELECT incident_id FROM incident_report WHERE incident_no = 'INC-SIM-17-717'"


@pytest.mark.parametrize("batch", ["717", "851"])
async def test_six_data_kinds(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    batch: str,
) -> None:
    """원료 시험이 없으면 6종 미달로 잡고, 넣으면 RCA 입력에 6종이 모두 들어간다 (LLM 안 씀)."""
    seed_db.load()
    if batch == "851":
        await _login(client, "pro")
        incident_id = (await _load_demo(client, batch))["incident_id"]
    else:
        incident_id = int(seed_db.rows(INCIDENT_717)[0][0])
    [before] = _check_data(await _rca_input(seed_database, incident_id)).values()
    seed_db.rows(MATERIAL_TESTS)
    [after] = _check_data(await _rca_input(seed_database, incident_id)).values()
    print(f"\n[TC-02 {batch} 6종 데이터] {after[1]}")
    assert not before[0] and before[1].endswith("빠진 데이터 ['원료 시험']")
    assert after[0]


@llm
@pytest.mark.parametrize("batch", ["717", "851"])
async def test_tc02(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    run_log: RunLog,
    batch: str,
) -> None:
    seed_db.load()
    seed_db.rows(MATERIAL_TESTS)
    await _login(client, "pro")
    started = time.perf_counter()
    if batch == "851":
        incident_id = (await _load_demo(client, batch))["incident_id"]
        await _ok(client, "POST", f"/incidents/{incident_id}/approve")  # 승인하면 RCA가 시작된다
    else:
        seed_db.rows(REOPEN)
        incident_id = int(seed_db.rows(INCIDENT_717)[0][0])
        await _ok(client, "POST", f"/rca/{incident_id}", {})
    await rca_runs.wait(incident_id)
    seconds = time.perf_counter() - started

    result = await _ok(client, "GET", f"/rca/{incident_id}")
    report = await _ok(client, "GET", f"/rca/{incident_id}/report")
    sections = report["sections"]
    labels = [c["label"] for c in sections["root_causes"]["items"]]
    log = run_log.run  # 뒤에 도는 CAPA 실행이 덮어쓰기 전의 RCA 기록
    capa_documents = await _capa_documents(client, incident_id, result["rca_id"]) if labels else []
    results = {
        "RCA 완료": (
            result["run"]["status"] == "done",
            f"{result['run']['status']}, {report['status']}",
        ),
        **_check_data(await _rca_input(seed_database, incident_id)),
        **_check_causes(result, labels, capa_documents),
        **_check_report(sections),
    }
    judge = await _judge(result)

    OUT.mkdir(parents=True, exist_ok=True)
    saved = {"results": results, "judge": judge, "log": log}
    saved["capa_documents"] = capa_documents
    saved |= {"seconds": round(seconds, 1), "result": result, "report": report}
    (OUT / f"{batch}.json").write_text(json.dumps(saved, ensure_ascii=False, indent=1))

    print(f"\n[TC-02 {batch}]")
    for name, (ok, note) in results.items():
        print(f"  {'O' if ok else 'X'} {name} {note}")
    documents = results["① 원인별 근거 문서(5Why·CAPA 인용)"][1]
    cited = {k: sum(d.startswith("[5 Why]") for d in v) for k, v in documents.items()}
    print(f"  (참고) 5 Why 문서 인용 {cited}")
    print(f"  (참고) RCA {seconds:.0f}초, {log}")
    for name, verdict in judge.items():
        print(f"  (참고) Judge {name} {'O' if verdict['ok'] else 'X'} {verdict['reason']}")
    failed = [name for name, (ok, _) in results.items() if not ok]
    assert not failed
