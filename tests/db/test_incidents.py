"""보고서 관리 목록·상단 카드·배치 라이프사이클 — 실제 PostgreSQL 18 (testcontainers)."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import insert, update

from app.db import Database
from app.models import IncidentReport, RcaAgentRun
from app.services import report_workflow as wf
from tests.db import report_seed as seed
from tests.db.accounts import login

pytestmark = pytest.mark.anyio

URL = "/api/v1/incidents"


async def _prepare(db: Database) -> None:
    """사건 4건: 1(B8, 확인 중) · 2(B7, RCA 검토 중) · 3(B6, 이상 추세, 완료) · 4(다른 담당자)."""
    await seed.prepare_incident(db)
    await seed.add_incident(db, 2, 7, incident_no="INC-2021-0121-850", status=wf.RCA_REVIEW)
    await seed.add_incident(
        db, 3, 6, incident_no="INC-2021-0120-849", status=wf.CLOSED, incident_type="수율 이상"
    )
    await seed.add_incident(
        db,
        4,
        5,
        incident_no="INC-2021-0119-848",
        engineer_id=seed.OTHER_ENGINEER,
        qa_id=seed.OTHER_QA,
    )
    await seed.add_rca(db, incident_id=2, rca_id=2, rca_no="RCA-2021-0121-850")
    # 갱신 순서: 2 → 1 → 3 (최근)
    async with db.transaction() as session:
        for incident_id, stamp in ((2, "2021-02-01"), (1, "2021-02-02"), (3, "2021-02-03")):
            await session.execute(
                update(IncidentReport)
                .where(IncidentReport.incident_id == incident_id)
                .values(updated_at=stamp)
            )


def _ids(body: dict) -> list[int]:
    return [item["incident_id"] for item in body["items"]]


async def test_list_shows_only_my_batches(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.ENGINEER)

    body = (await client.get(URL)).json()
    assert body["total"] == 3
    assert _ids(body) == [3, 1, 2]  # 최근 갱신 순

    first = next(i for i in body["items"] if i["incident_id"] == 1)
    assert first["batch_no"] == "B8"
    assert first["product_code"] == "13"
    assert first["process_name"] == "타정"
    assert first["incident_type_label"] == "수율 일탈"
    assert first["assignee"] == {
        "role": wf.ROLE_ENGINEER,
        "person_id": seed.ENGINEER,
        "person_name": f"사람{seed.ENGINEER}",
    }
    assert first["pending"] is True
    assert [d["status_label"] for d in first["documents"]] == [
        "공정 엔지니어 확인 중",
        "작성 전",
        "작성 전",
        "작성 전",
        "작성 전",
    ]

    reviewing = next(i for i in body["items"] if i["incident_id"] == 2)
    assert reviewing["assignee"]["role"] == wf.ROLE_QA
    assert reviewing["pending"] is False  # QA 차례
    rca_doc = reviewing["documents"][1]
    assert rca_doc == {
        "kind": "rca",
        "title": "RCA 보고서",
        "document_no": "RCA-2021-0121-850",
        "status_label": "품질 담당자 검토 중",
        "available": True,
    }
    closed = next(i for i in body["items"] if i["incident_id"] == 3)
    assert closed["incident_type_label"] == "이상 추세"

    # 배치를 맡지 않은 공정 엔지니어는 자기 사건(4)만
    await login(client, seed.OTHER_ENGINEER)
    assert _ids((await client.get(URL)).json()) == [4]


async def test_list_filters_search_sort_and_paging(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.QA)

    async def ids(**params: object) -> list[int]:
        response = await client.get(URL, params=params)
        assert response.status_code == 200, response.text
        return _ids(response.json())

    assert await ids(pending_only=True) == [2]  # QA 처리 대기: RCA 보고서 검토 중
    assert await ids(status=[wf.INCIDENT_REVIEW, wf.CLOSED]) == [3, 1]
    assert await ids(status=wf.INCIDENT_REVIEW, pending_only=True) == []  # 내 대기 상태 아님
    assert await ids(incident_type="수율 이상") == [3]
    assert await ids(product_code="13") == [3, 1, 2]
    assert await ids(product_code="17") == []
    assert await ids(q="rca-2021-0121") == [2]  # 문서 번호 (대소문자 무시)
    assert await ids(q="B8") == [1]  # 배치 번호
    assert await ids(q="%") == []  # LIKE 와일드카드는 글자 그대로
    assert await ids(sort="status", order="asc") == [1, 2, 3]
    assert await ids(sort="batch", order="asc") == [3, 2, 1]  # B6, B7, B8

    page = (await client.get(URL, params={"limit": 2, "offset": 2})).json()
    assert (page["total"], _ids(page)) == (3, [2])

    for params in ({"status": "없는 상태"}, {"incident_type": "기타"}, {"sort": "batch_no"}):
        assert (await client.get(URL, params=params)).status_code == 422


async def test_display_status_and_filter(client: AsyncClient, database: Database) -> None:
    """화면 상태 7개: 응답 값과 필터. 이름이 같은 저장 상태(`status`)와는 범위가 다르다."""
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == 1)
            .values(status=wf.RCA_WRITING, updated_at="2021-02-02")
        )
    await login(client, seed.QA)

    items = (await client.get(URL)).json()["items"]
    assert [(i["incident_id"], i["status"], i["display_status"]) for i in items] == [
        (3, wf.CLOSED, "완료"),
        (1, wf.RCA_WRITING, "RCA 보고서 검토 중"),
        (2, wf.RCA_REVIEW, "RCA 보고서 검토 중"),
    ]

    async def ids(**params: object) -> list[int]:
        response = await client.get(URL, params=params)
        assert response.status_code == 200, response.text
        assert response.json()["total"] == len(response.json()["items"])
        return _ids(response.json())

    reviewing = "RCA 보고서 검토 중"
    assert await ids(display_status=reviewing) == [1, 2]
    assert await ids(status=reviewing) == [2]  # 저장된 상태로는 품질 담당자 검토만
    assert await ids(display_status=[reviewing, "완료"]) == [3, 1, 2]
    assert await ids(display_status="CAPA 진행 중") == []
    # 상태 조건을 같이 주면 모두 만족하는 사건만
    assert await ids(display_status=reviewing, status=wf.RCA_WRITING) == [1]
    assert await ids(display_status=reviewing, pending_only=True) == [2]
    assert await ids(display_status="완료", status=wf.RCA_WRITING) == []

    # 저장된 상태에만 있는 이름은 화면 상태가 아니다
    for unknown in (wf.RCA_WRITING, "없는 상태"):
        response = await client.get(URL, params={"display_status": unknown})
        assert response.status_code == 422
        assert "display_status" in response.json()["detail"]


async def test_summary_cards_by_role(client: AsyncClient, database: Database) -> None:
    await _prepare(database)

    await login(client, seed.QA)
    qa = (await client.get(f"{URL}/summary")).json()
    assert qa["role"] == wf.ROLE_QA
    assert qa["total"] == 3
    assert [(c["key"], c["pending"], c["total"]) for c in qa["cards"]] == [
        ("rca_review", 1, 3),
        ("capa_writing", 0, 3),
        ("completion_writing", 0, 3),
    ]

    await login(client, seed.ENGINEER)
    engineer = (await client.get(f"{URL}/summary")).json()
    assert [(c["label"], c["pending"]) for c in engineer["cards"]] == [
        ("발생보고서 확인", 1),
        ("RCA 보고서 작성", 0),
    ]


async def test_lifecycle_with_capa_actions(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_RUNNING)
    await seed.add_rca(database)
    await seed.add_capa(database)
    await login(client, seed.QA)

    body = (await client.get(f"{URL}/{seed.INCIDENT}/lifecycle")).json()
    assert body["incident_no"] == seed.INCIDENT_NO
    assert [(s["name"], s["state"]) for s in body["stages"]] == [
        ("일탈 발생", "done"),
        ("RCA", "done"),
        ("CAPA", "current"),
        ("일탈 완료", "waiting"),
    ]
    assert [(a["action_id"], a["status"]) for a in body["capa_actions"]] == [
        ("CA-R1-01", "진행 중"),
        ("PA-R1-01", "미착수"),
    ]
    assert body["documents"][3]["status_label"] == "조치 수행 후 평가"

    assert (await client.get(f"{URL}/999/lifecycle")).status_code == 404


async def test_list_shows_latest_rca_run_once(client: AsyncClient, database: Database) -> None:
    """RCA를 여러 번 돌려도 사건은 한 행이고, 최신 실행의 상태를 보여 준다."""
    await seed.prepare_incident(database, status=wf.RCA_RUNNING)
    await login(client, seed.ENGINEER)
    for run_no, (run_status, label) in enumerate(
        [("failed", "RCA 분석 실패"), ("running", "RCA 분석 중")], start=1
    ):
        async with database.transaction() as session:
            await session.execute(
                insert(RcaAgentRun).values(
                    run_id=uuid.uuid4(),
                    incident_id=seed.INCIDENT,
                    run_no=run_no,
                    status=run_status,
                )
            )
        body = (await client.get(URL)).json()
        assert (body["total"], _ids(body)) == (1, [seed.INCIDENT])
        assert body["items"][0]["documents"][1]["status_label"] == label
