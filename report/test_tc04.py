"""TC-04 (FR-04): 역할별 수율 대시보드와 보고서 관리 화면. LLM을 부르지 않는다.

    uv run pytest report/test_tc04.py -s

시연 데이터(dump.sql + 851·852)를 넣은 일회용 도커 DB를 공정 엔지니어·품질 담당자 계정으로 조회한다.
정답은 앱 코드에서 가져오지 않고 여기에 적는다.
화면 코드는 이 저장소에 없어 API의 값과 응답 시간을 본다.
여기서는 1명씩 차례로 잰다. 동시 50명 부하는 report/tc04.js(k6)로 잰다.
"""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from httpx import AsyncClient
from sqlalchemy import text

from app.db import Database
from app.main import app
from report.test_tc05 import p95
from tests.db.test_seed import (
    SeedDb,
    _load_demo,
    _login,
    seed_database,  # noqa: F401 (fixture)
    seed_db,  # noqa: F401 (fixture)
)

pytestmark = pytest.mark.anyio

OUT = Path(__file__).resolve().parents[1] / "scripts" / "out" / "tc04"
RUNS, LOADS = 3, 30
ACCOUNTS = {"pro": "공정 엔지니어", "qa": "품질 담당자"}
PENDING = {"pro": 1, "qa": 0}  # 851은 공정 엔지니어 확인 단계
LOWER = 95.0
# fmt: off
YIELDS = {  # 제품 → 배치 → 타정 수율(%)
    "17": {
        704: 97.700, 705: 98.217, 706: 97.468, 707: 98.359, 708: 98.188,
        709: 97.783, 710: 98.025, 711: 97.365, 712: 98.443, 713: 98.124,
        714: 98.050, 715: 97.748, 716: 98.400, 717: 94.217, 718: 98.300,
    },
    "13": {
        838: 97.842, 839: 98.127, 840: 97.812, 841: 97.608, 842: 97.911,
        843: 98.076, 844: 97.461, 845: 97.931, 846: 97.808, 847: 98.042,
        848: 98.248, 849: 98.002, 850: 98.400, 851: 94.002, 852: 98.300,
    },
}
PLANNED = range(853, 862)  # 제품 13의 예정 배치 (수율 기록 없음)
ACTIVE = {
    "17": {},
    "13": {850: "정상", 851: "조치 필요", 852: "정상", **dict.fromkeys(PLANNED, "예정")},
}
# 배치 → (제품, 진행 상태, 화면 상태, 보고서 5종 문구)
INCIDENTS = {
    717: ("17", "완료", "완료",
          ["공정 엔지니어 확인 완료", "승인 완료", "승인 완료", "평가 완료", "종결"]),
    851: ("13", "발생보고서 확인 중", "발생 보고서 검토 중",
          ["공정 엔지니어 확인 중", "작성 전", "작성 전", "작성 전", "작성 전"]),
}
# fmt: on


async def _snapshot(db: Database) -> dict[str, str]:
    """모든 테이블의 해시."""
    md5 = "SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t::text), '')) FROM {} t"
    async with db.transaction() as session:
        tables = await session.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        return {t: await session.scalar(text(md5.format(t))) for t in tables.all()}


@pytest.fixture
async def base_url(seed_database: Database):  # noqa: F811
    """실제 HTTP로 부른다 (시간 측정). lifespan은 꺼서 .env의 DB에 붙지 않는다."""
    srv = uvicorn.Server(uvicorn.Config(app, port=0, lifespan="off", log_config=None))
    task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.05)
    yield f"http://127.0.0.1:{srv.servers[0].sockets[0].getsockname()[1]}/api/v1"
    srv.should_exit = True
    await task


async def _get(web: AsyncClient, url: str, **params: Any) -> Any:
    response = await web.get(url, params=params)
    assert response.status_code == 200, (url, response.text)
    return response.json()


def _num(value: str | None) -> float | None:
    return None if value is None else float(value)


async def _dashboard(web: AsyncClient) -> list[Any]:
    return await asyncio.gather(*(_get(web, "/campaigns/active", product_code=p) for p in YIELDS))


async def _history(web: AsyncClient) -> list[Any]:
    return await asyncio.gather(
        *(_get(web, "/campaigns/history", product_code=p, period="all") for p in YIELDS)
    )


async def _reports(web: AsyncClient) -> list[Any]:
    return await asyncio.gather(_get(web, "/incidents", limit=100), _get(web, "/incidents/summary"))


async def _card(web: AsyncClient, no: int = 851) -> Any:
    return await _get(web, f"/batches/{no}/card")


SCREENS = {"수율 대시보드": _dashboard, "배치 카드": _card, "과거 이력": _history,
           "보고서 관리": _reports}  # fmt: skip


async def test_tc04(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    base_url: str,
) -> None:
    seed_db.load()
    await _login(client, "pro")
    for no in ("851", "852"):
        await _load_demo(client, no)

    checks = ("대시보드", "보고서 관리", "처리 대기", "변경 0건")
    wrong: dict[tuple[str, str], list[str]] = {
        (role, check): [] for role in ACCOUNTS.values() for check in checks
    }
    seconds: dict[str, list[float]] = {}

    for run in range(1, RUNS + 1):
        for login_id, role in ACCOUNTS.items():

            def same(check: str, what: str, got: Any, want: Any, role=role, run=run) -> None:
                if got != want:
                    wrong[role, check].append(f"{run}회 {what}: {got!r} (정답 {want!r})")

            client.cookies.clear()
            await _login(client, login_id)
            cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
            before = await _snapshot(seed_database)
            async with AsyncClient(
                base_url=base_url, timeout=30, headers={"cookie": cookie}
            ) as web:
                # 1. 수율 대시보드(운영 중인 배치 + 카드)와 과거 이력(완료 배치 전부)
                for board in await _dashboard(web):
                    p = board["product_code"]
                    got = {
                        int(b["batch_no"]): (
                            _num(b["yield_pct"]), float(b["yield_lower_limit"]), b["state"]
                        )
                        for c in board["campaigns"] for b in c["batches"]
                    }  # fmt: skip
                    want = {n: (YIELDS[p].get(n), LOWER, s) for n, s in ACTIVE[p].items()}
                    same("대시보드", f"제품 {p} 운영 중", got, want)
                for past in await _history(web):
                    p = past["product_code"]
                    pairs = [
                        (int(b["batch_no"]), _num(b["yield_pct"]))
                        for c in past["campaigns"] for b in c["batches"]
                    ]  # fmt: skip
                    planned = dict.fromkeys(PLANNED) if p == "13" else {}
                    want = sorted({**YIELDS[p], **planned}.items())
                    same(
                        "대시보드",
                        f"제품 {p} 이력",
                        sorted(pairs),
                        sorted({**YIELDS[p], **planned}.items()),
                    )
                for p, batches in YIELDS.items():
                    for no, yield_pct in batches.items():
                        body = await _card(web, no)
                        status = body["incident"] and body["incident"]["status"]
                        got = (body["product_code"], float(body["current"]["yield_pct"]), status)
                        want = (p, yield_pct, INCIDENTS[no][1] if no in INCIDENTS else None)
                        same("대시보드", f"{no} 카드", got, want)

                # 2. 보고서 관리: 담당 사건과 보고서 상태
                listing, summary = await _reports(web)
                got = {
                    int(r["batch_no"]): (
                        r["product_code"], r["status"], r["display_status"],
                        [d["status_label"] for d in r["documents"]],
                    )
                    for r in listing["items"]
                }  # fmt: skip
                same("보고서 관리", "목록", got, INCIDENTS)
                same("보고서 관리", "건수", len(listing["items"]), len(INCIDENTS))

                # 3. 처리 대기: 상단 카드, 처리 대기 필터, 목록의 표시
                pending = await _get(web, "/incidents", limit=100, pending_only=True)
                for where, count in {
                    "카드": sum(c["pending"] for c in summary["cards"]),
                    "필터": pending["total"],
                    "표시": sum(r["pending"] for r in listing["items"]),
                }.items():
                    same("처리 대기", where, count, PENDING[login_id])

                # 4. 조회로 생긴 변경이 없다
                after = await _snapshot(seed_database)
                same("변경 0건", "바뀐 표", [t for t in before if before[t] != after[t]], [])

                # 응답 시간: 계정마다 화면별 30회 (마지막 회차에서)
                for screen, load in SCREENS.items() if run == RUNS else ():
                    for _ in range(LOADS):
                        started = time.perf_counter()
                        await load(web)
                        seconds.setdefault(f"{screen} · {role}", []).append(
                            time.perf_counter() - started
                        )

    passed = [k for k, v in wrong.items() if not v]
    p95s = {k: round(p95(v), 3) for k, v in seconds.items()}
    result = {
        "Pass^3": [len(passed), len(wrong)],
        "불일치": {" · ".join(k): v for k, v in wrong.items() if v},
        "API 응답 P95(초)": p95s,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    for key, value in result.items():
        print(f"[TC-04] {key}: {json.dumps(value, ensure_ascii=False)}")
    assert len(passed) == len(wrong), result["불일치"]
    assert max(p95s.values()) <= 3
