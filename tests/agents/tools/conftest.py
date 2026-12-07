"""합성 InvestigationContext. 130배치 중 마지막 배치(851)가 이탈: 셋업이 길고 수율이 낮다."""

from datetime import datetime
from decimal import Decimal

import numpy as np
import pytest

from app.core.batch_variables import FIXED_VARIABLES, material_variable
from app.schemas.investigation import (
    BatchFacts,
    ComparisonScope,
    FocusBatch,
    InvestigationContext,
)
from app.schemas.stats import FeatureTable

FOCUS = "851"
N_ROWS = 130


def make_context(*, with_focus: bool = True, seed: int = 0) -> InvestigationContext:
    rng = np.random.default_rng(seed)
    setup = rng.normal(48, 8, N_ROWS)
    trial = rng.poisson(4, N_ROWS).astype(float)
    ejection = rng.normal(155, 6, N_ROWS)
    water = rng.normal(3.0, 0.1, N_ROWS)
    setup[-1], trial[-1], ejection[-1] = 212.0, 8.0, 230.0
    yield_pct = 99.0 - 0.012 * (setup - 48) - 0.05 * (trial - 4) + rng.normal(0, 0.15, N_ROWS)

    row_ids = [str(722 + i) for i in range(N_ROWS - 1)] + [FOCUS]
    features = {
        "yield_pct": yield_pct.tolist(),
        "setup_duration_min": setup.tolist(),
        "trial_run_count": trial.tolist(),
        "ejection_max": ejection.tolist(),
        "api_water": water.tolist(),
        # 값이 거의 없는 변수 → 통계에서 skip
        "setup_stop_min": [None] * (N_ROWS - 1) + [203.0],
    }
    variables = {
        name: FIXED_VARIABLES[name]
        for name in ("yield_pct", "setup_duration_min", "trial_run_count", "ejection_max")
    }
    variables["setup_stop_min"] = FIXED_VARIABLES["setup_stop_min"]
    variables["api_water"] = material_variable("water", "수분", "%")

    # 850·851은 주성분 로트 205 (화면의 유사 사례). 짝수 배치는 타정기 1, 나머지는 타정기 2.
    records = {
        batch: BatchFacts(
            batch_no=batch,
            equipment=["타정기 1" if int(batch) % 2 == 0 and batch != "850" else "타정기 2"],
            material_lots=["205" if batch in ("850", FOCUS) else "204"],
            stop_reason=None if batch == FOCUS else "점검",
            yield_out_reason="셋업 장기화" if batch == FOCUS else None,
        )
        for batch in row_ids
    }

    return InvestigationContext(
        focus=FocusBatch(
            incident_id=1,
            incident_no="INC-2021-0122-851",
            incident_type="수율 일탈",
            department="타정 공정팀",
            order_id=851,
            batch_no=FOCUS,
            product_id=1,
            product_code="13",
            product_name="제품 13",
            step_no=3,
            process_id=3,
            process_name="타정",
            equipment_name="타정기 2",
            work_start=datetime(2021, 1, 21, 12, 1),
            work_end=datetime(2021, 1, 22, 3, 57),
            yield_pct=Decimal("96.506"),
            yield_lower_limit=Decimal("97.684"),
            shortfall_pct=Decimal("1.178"),
            batch_size=Decimal("1920000"),
            batch_size_unit="정",
            material_lots=["205"],
        ),
        table=FeatureTable(
            row_ids=row_ids,
            features=features,
            units={n: v.unit for n, v in variables.items() if v.unit},
            focus_row_ids=[FOCUS] if with_focus else [],
        ),
        variables=variables,
        scope=ComparisonScope(
            product_code="13",
            process_name="타정",
            n_reference_batches=N_ROWS - 1 if with_focus else N_ROWS,
            batch_nos=row_ids,
        ),
        records=records,
    )


@pytest.fixture
def ctx() -> InvestigationContext:
    return make_context()
