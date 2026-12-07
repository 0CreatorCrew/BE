"""InvestigationContextService.build_context — 실제 PostgreSQL 18 (testcontainers)."""

from contextlib import aclosing
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import insert, update

from app.core.exceptions import BatchDataNotFoundError, IncidentNotFoundError
from app.db import Database
from app.models import (
    BatchRecord,
    BrIpcResult,
    BrMaterialUsage,
    BrStep,
    BrStepEquipment,
    BrTabletingSummary,
    Campaign,
    Equipment,
    IncidentReport,
    IpcItem,
    ManufacturingOrder,
    Material,
    MaterialLot,
    MaterialLotTestResult,
    MaterialTestItem,
    MoStep,
    Process,
    Product,
    ProductStandard,
)
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.schemas.investigation import BatchContextSet, InvestigationContext
from app.services.investigation_context_service import InvestigationContextService

pytestmark = pytest.mark.anyio

TABLETING = 3
N_BATCHES = 8  # B1..B8, B8이 이탈 배치(incident)
OTHER_PRODUCT_ORDER = 100


def _rows(model, rows: list[dict]):
    return insert(model.__table__), rows


async def _seed(db: Database) -> None:
    t0 = datetime(2021, 1, 1, 8, 0)
    orders = list(range(1, N_BATCHES + 1))
    statements = [
        _rows(
            Product,
            [
                {
                    "product_id": pid,
                    "product_name": f"제품 {code}",
                    "dosage_form": "정제",
                    "description": "흰색 정제",
                    "product_code": code,
                }
                for pid, code in ((1, "13"), (2, "17"))
            ],
        ),
        _rows(
            ProductStandard,
            [
                {
                    "ps_id": pid,
                    "product_id": pid,
                    "indications": "-",
                    "dosage_admin": "-",
                    "standard_batch_size": 1920000,
                    "batch_size_unit": "정",
                    "written_date": date(2020, 1, 1),
                }
                for pid in (1, 2)
            ],
        ),
        _rows(Process, [{"process_id": TABLETING, "process_name": "타정"}]),
        _rows(Equipment, [{"equipment_id": 1, "equipment_name": "타정기 2"}]),
        _rows(Campaign, [{"campaign_id": 1, "campaign_no": "C-1"}]),
        _rows(
            ManufacturingOrder,
            [
                {
                    "order_id": oid,
                    "ps_id": 1,
                    "batch_no": f"B{oid}",
                    "batch_size": 1920000,
                    "batch_size_unit": "정",
                    "campaign_id": 1,
                }
                for oid in orders
            ]
            + [
                {
                    "order_id": OTHER_PRODUCT_ORDER,
                    "ps_id": 2,
                    "batch_no": "X1",
                    "batch_size": 1,
                    "batch_size_unit": "정",
                    "campaign_id": 1,
                }
            ],
        ),
        _rows(
            MoStep,
            [
                {
                    "step_no": TABLETING,
                    "order_id": oid,
                    "yield_lower_limit": 97.684,
                    "process_id": 3,
                }
                for oid in [*orders, OTHER_PRODUCT_ORDER]
            ],
        ),
        _rows(
            BatchRecord,
            [{"record_id": oid, "order_id": oid} for oid in [*orders, OTHER_PRODUCT_ORDER]],
        ),
        _rows(
            BrStep,
            [
                {
                    "step_no": TABLETING,
                    "order_id": oid,
                    "yield_pct": 96.506 if oid == N_BATCHES else 99.0,
                    "startup_waste_count": 24254 if oid == N_BATCHES else 5700,
                    "work_start": t0 + timedelta(days=oid, hours=4),
                    "work_end": t0 + timedelta(days=oid, hours=20),
                    "yield_out_reason": "셋업 장기화" if oid == N_BATCHES else None,
                }
                for oid in [*orders, OTHER_PRODUCT_ORDER]
            ],
        ),
        # B1~B7은 타정기 2를 쓴 기록이 있고, B8은 설비 기록 없음
        _rows(
            BrStepEquipment,
            [
                {"equipment_id": 1, "step_no": TABLETING, "order_id": oid}
                for oid in orders
                if oid != N_BATCHES
            ],
        ),
        # B5는 타정 요약 없음 → 그 배치의 요약 변수는 결측
        _rows(
            BrTabletingSummary,
            [
                {
                    "step_no": TABLETING,
                    "order_id": oid,
                    "setup_duration_min": 212 if oid == N_BATCHES else 48,
                    "weekend_run": oid == 2,
                    "stop_reason": "펀치 교체" if oid == 1 else None,
                }
                for oid in orders
                if oid != 5
            ],
        ),
        _rows(
            Material,
            [
                {
                    "material_id": 1,
                    "material_name": "주성분",
                    "is_active_ingredient": True,
                },
                {
                    "material_id": 2,
                    "material_name": "유당",
                    "is_active_ingredient": False,
                },
            ],
        ),
        _rows(
            MaterialLot,
            [
                {"material_lot_no": lot, "material_id": mid}
                for lot, mid in (("204", 1), ("205", 1), ("L9", 2))
            ],
        ),
        _rows(
            BrMaterialUsage,
            [
                {
                    "record_id": oid,
                    "material_lot_no": "204" if oid <= 4 else "205",
                    "material_id": 1,
                }
                for oid in orders
            ]
            + [{"record_id": oid, "material_lot_no": "L9", "material_id": 2} for oid in orders],
        ),
        _rows(
            MaterialTestItem,
            [
                {
                    "mt_item_id": 1,
                    "item_code": "water",
                    "item_name": "수분",
                    "unit": "%",
                }
            ],
        ),
        _rows(
            MaterialLotTestResult,
            [
                {
                    "test_seq": 1,
                    "mt_item_id": 1,
                    "material_lot_no": "204",
                    "material_id": 1,
                    "measured_value": 3.0,
                },
                {
                    "test_seq": 1,
                    "mt_item_id": 1,
                    "material_lot_no": "205",
                    "material_id": 1,
                    "measured_value": 3.6,
                },
                # 부형제 시험값은 주성분 변수에 섞이지 않는다
                {
                    "test_seq": 1,
                    "mt_item_id": 1,
                    "material_lot_no": "L9",
                    "material_id": 2,
                    "measured_value": 9.9,
                },
            ],
        ),
        _rows(
            IpcItem,
            [
                {
                    "ipc_item_id": 1,
                    "item_name": "질량편차",
                    "unit": "%",
                    "process_id": TABLETING,
                    "item_code": "weight_var",
                }
            ],
        ),
        _rows(
            BrIpcResult,
            [
                {
                    "test_seq": seq,
                    "step_no": TABLETING,
                    "order_id": N_BATCHES,
                    "ipc_item_id": 1,
                    "measured_value": v,
                }
                for seq, v in ((1, 3.0), (2, 4.0))
            ],
        ),
        _rows(
            IncidentReport,
            [
                {
                    "incident_id": 1,
                    "incident_no": "INC-2021-0122-851",
                    "incident_type": "수율 일탈",
                    "occurred_from": t0,
                    "discovered_at": t0,
                    "compare_batch_count": 7,
                    "process_boundary": "-",
                    "yield_lower_limit": 97.684,
                    "occurrence_detail": "-",
                    "step_no": TABLETING,
                    "order_id": N_BATCHES,
                    "equipment_id": 1,
                }
            ],
        ),
    ]
    async for session in db.session():
        for stmt, rows in statements:
            await session.execute(stmt, rows)


async def _build(db: Database, incident_id: int = 1, **kwargs) -> InvestigationContext:
    # 세션 제너레이터를 끝까지 돌려야 트랜잭션이 닫힌다 (루프 안에서 return 하지 않음)
    async with aclosing(db.session()) as sessions:
        async for session in sessions:
            service = InvestigationContextService(BatchAnalysisRepository(session))
            ctx = await service.build_context(incident_id, **kwargs)
    return ctx


async def test_build_context(database: Database) -> None:
    await _seed(database)

    ctx = await _build(database)

    focus = ctx.focus
    assert (focus.batch_no, focus.product_code, focus.process_name) == ("B8", "13", "타정")
    assert focus.equipment_name == "타정기 2"
    assert focus.shortfall_pct == Decimal("1.178")
    assert focus.material_lots == ["205"]

    table = ctx.table
    assert table.row_ids == [f"B{i}" for i in range(1, N_BATCHES + 1)]  # 다른 제품(X1) 제외
    assert table.focus_row_ids == ["B8"]
    assert ctx.scope.n_reference_batches == N_BATCHES - 1

    assert table.features["setup_duration_min"][4] is None  # B5: 타정 요약 없음
    assert table.features["setup_duration_min"][7] == 212.0
    assert table.features["weekend_run"][1] == 1.0
    assert table.features["work_start_hour"][0] == 12.0
    assert table.features["api_water"] == [3.0] * 4 + [3.6] * 4
    assert table.features["ipc_weight_var"] == [None] * 7 + [3.5]  # 재시험 평균
    # 값이 하나도 없는 고정 열은 넣지 않는다
    assert "stiffness_max" not in table.features

    assert ctx.variables["api_water"].category_6m == "자재"
    assert ctx.variables["ipc_weight_var"].label == "질량편차"
    assert table.units["setup_duration_min"] == "분"

    # 숫자가 아닌 기록은 records로
    assert set(ctx.records) == set(table.row_ids)
    b1, b5, b8 = ctx.records["B1"], ctx.records["B5"], ctx.records["B8"]
    assert b1.stop_reason == "펀치 교체"
    assert b1.equipment == ["타정기 2"]
    assert b1.material_lots == ["204"]  # 부형제 로트(L9)는 빠짐
    assert b5.stop_reason is None  # 타정 요약 없음 → 기록 없음
    assert b8.yield_out_reason == "셋업 장기화"
    assert b8.equipment == []
    assert b8.work_start == datetime(2021, 1, 9, 12, 0)


async def test_build_context_reads_incident_department(database: Database) -> None:
    await _seed(database)
    assert (await _build(database)).focus.department is None

    async with database.transaction() as session:
        await session.execute(update(IncidentReport).values(department="타정 공정팀"))
    assert (await _build(database)).focus.department == "타정 공정팀"


async def test_build_context_limits_and_includes_batches(database: Database) -> None:
    await _seed(database)

    ctx = await _build(database, max_batches=3, include_order_ids=[1])

    # 최근 3배치(B6~B8) + 지정한 B1. focus는 항상 포함
    assert ctx.table.row_ids == ["B1", "B6", "B7", "B8"]
    assert ctx.table.focus_row_ids == ["B8"]


async def test_build_context_unknown_incident(database: Database) -> None:
    with pytest.raises(IncidentNotFoundError):
        await _build(database, incident_id=999)


# ── 배치 번호 컨텍스트 (물어보기) ───────────────────────────────────────────────


async def _build_batches(db: Database, batch_nos: list[str], **kwargs) -> InvestigationContext:
    async with aclosing(db.session()) as sessions:
        async for session in sessions:
            service = InvestigationContextService(BatchAnalysisRepository(session))
            ctx = await service.build_batch_context(batch_nos, **kwargs)
    return ctx


async def test_build_batch_context(database: Database) -> None:
    await _seed(database)

    ctx = await _build_batches(database, ["B7", "Batch B8".removeprefix("Batch "), "B7"])

    focus = ctx.focus
    assert focus.incident_id is None and focus.incident_no is None
    assert (focus.batch_no, focus.product_code, focus.process_name) == ("B7", "13", "타정")
    assert focus.yield_lower_limit == Decimal("97.684")  # 제조지시 공정 하한
    assert focus.equipment_name == "타정기 2"
    assert focus.shortfall_pct == Decimal(0)

    table = ctx.table
    assert table.row_ids == [f"B{i}" for i in range(1, N_BATCHES + 1)]
    assert table.focus_row_ids == ["B7", "B8"]  # 요청 순서, 중복 제거
    assert ctx.scope.n_reference_batches == N_BATCHES - 2
    assert table.features["yield_pct"][6:] == [99.0, 96.506]
    assert ctx.missing_batch_nos == []
    assert ctx.excluded_batches == {}


async def test_build_batch_context_keeps_empty_columns(database: Database) -> None:
    """값이 하나도 없는 열도 남겨 '측정값 누락'을 '알 수 없는 변수'와 구별한다."""
    await _seed(database)

    ctx = await _build_batches(database, ["B8"])

    assert ctx.table.features["stiffness_max"] == [None] * N_BATCHES
    assert ctx.variables["stiffness_max"].label == "하부 펀치 강성 최댓값"
    assert ctx.table.features["setup_duration_min"][4] is None  # B5: 타정 요약 없음


async def test_build_batch_context_marks_missing_and_excluded(database: Database) -> None:
    await _seed(database)

    ctx = await _build_batches(database, ["999", "B8", "X1"])

    assert ctx.missing_batch_nos == ["999"]  # DB에 없음
    assert ctx.excluded_batches == {"X1": "다른 제품 (17 제품 17)"}  # 있지만 범위 밖
    assert ctx.table.focus_row_ids == ["B8"]
    assert "X1" not in ctx.table.row_ids


async def test_build_batch_context_without_targets_uses_latest_batch(database: Database) -> None:
    await _seed(database)

    ctx = await _build_batches(database, ["999"])

    # 대상이 없으면 가장 최근 배치(X1, 제품 17)의 범위, focus 행은 비운다
    assert ctx.missing_batch_nos == ["999"]
    assert ctx.scope.product_code == "17"
    assert ctx.table.focus_row_ids == []


async def test_build_batch_context_unknown_process(database: Database) -> None:
    await _seed(database)

    ctx = await _build_batches(database, ["B8"], process_name="코팅")

    # B8에는 코팅 기록이 없어 범위를 정할 수 없다 → 최근 배치 범위, B8은 범위 밖
    assert ctx.excluded_batches == {"B8": "코팅 공정 기록 없음"}
    assert ctx.table.focus_row_ids == []


async def test_build_batch_context_empty_database(database: Database) -> None:
    with pytest.raises(BatchDataNotFoundError):
        await _build_batches(database, ["B8"])


async def _build_sets(db: Database, batch_nos: list[str], **kwargs) -> BatchContextSet:
    async with aclosing(db.session()) as sessions:
        async for session in sessions:
            service = InvestigationContextService(BatchAnalysisRepository(session))
            result = await service.build_batch_contexts(batch_nos, **kwargs)
    return result


async def test_build_batch_contexts_groups_by_product(database: Database) -> None:
    await _seed(database)

    data = await _build_sets(database, ["B8", "X1", "999", "B7"])

    assert [c.scope.product_code for c in data.contexts] == ["13", "17"]
    ours, theirs = data.contexts
    assert ours.table.focus_row_ids == ["B8", "B7"]
    assert theirs.table.focus_row_ids == ["X1"]
    assert theirs.table.features["yield_pct"][theirs.table.row_ids.index("X1")] == 99.0
    assert data.missing_batch_nos == ["999"]
    assert data.excluded_batches == {}
    assert data.context_of("X1") is theirs and data.context_of("B8") is ours
    # 어느 컨텍스트로 조회해도 없는 배치를 구별할 수 있다
    assert ours.missing_batch_nos == theirs.missing_batch_nos == ["999"]


async def test_build_batch_contexts_limits_groups(database: Database) -> None:
    await _seed(database)

    data = await _build_sets(database, ["B8", "X1"], max_groups=1)

    assert [c.scope.product_code for c in data.contexts] == ["13"]
    assert data.excluded_batches == {"X1": "한 번에 다룰 수 있는 제품·공정 1개 초과"}


async def test_build_batch_contexts_without_batches(database: Database) -> None:
    """배치가 없으면(지식 질문) 빈 세트. 빈 DB에서도 오류가 아니다."""
    assert await _build_sets(database, []) == BatchContextSet()

    data = await _build_sets(database, ["B8"])  # 빈 DB

    assert data.contexts == [] and data.missing_batch_nos == ["B8"]
