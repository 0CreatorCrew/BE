"""화면 표시값 ↔ 숫자·단위."""

import pytest

from app.agents.rca.screening import format_value, split_value
from app.core.batch_variables import FIXED_VARIABLES
from app.models import RcaDataSource
from app.services import rca_service
from app.services import report_workflow as wf
from tests.agents.tools.conftest import make_context


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("212분", (212, "분")),
        ("24,254정", (24254, "정")),
        ("205 로트", (205, "로트")),
        ("-1.178%p", (-1.178, "%p")),
        ("205", (205, None)),
        # 숫자 하나 + 단위 하나가 아니면 나누지 않는다
        ("기록 없음", (None, None)),
        ("48~52분", (None, None)),
        ("212분 (평소 48분)", (None, None)),
        ("212분(셋업)", (None, None)),
        ("2021-01-22", (None, None)),
        ("타정기 2", (None, None)),
        ("10/1", (None, None)),
        ("", (None, None)),
        (None, (None, None)),
    ],
)
def test_split_value(text: str | None, expected: tuple) -> None:
    assert split_value(text) == expected


@pytest.mark.parametrize("unit", sorted({v.unit for v in FIXED_VARIABLES.values() if v.unit}))
@pytest.mark.parametrize("value", [0.0, 1.0, 3.512, 24254.0, -0.25])
def test_split_value_reverses_format_value(value: float, unit: str) -> None:
    """숫자나 띄어쓰기가 든 단위(0/1, 천 정/시간)도 알고 있으면 되돌린다."""
    assert split_value(format_value(value, unit), [unit]) == (value, unit)


def test_factor_number_needs_the_same_unit() -> None:
    """저장된 문자열의 단위가 응답의 unit과 다르면 숫자를 내지 않는다."""

    def factor(current: str, usual: str):
        row = RcaDataSource(
            factor_order=1,
            category_6m="방법",
            data_item="셋업 시간",
            variable_name="setup_duration_min",
            current_value=current,
            usual_value=usual,
            related_causes="R1, R2",
        )
        [result] = rca_service.factors([row], make_context())
        return result

    same = factor("212분", "48분")
    assert (same.current_number, same.usual_number, same.unit) == (212, 48, "분")
    assert same.related_causes == ["R1", "R2"]
    other = factor("3.5시간", "기록 없음")
    assert (other.current_number, other.usual_number) == (None, None)
    assert other.current_value == "3.5시간"


def test_related_causes() -> None:
    assert wf.related_causes("R1,R2") == ["R1", "R2"]
    assert wf.related_causes("R1, R2,") == ["R1", "R2"]
    assert wf.related_causes("?") == ["?"]
    assert wf.related_causes(None) == []


@pytest.mark.anyio
async def test_without_lots_there_is_nothing_to_compare() -> None:
    ctx = make_context()
    ctx.focus.material_lots = []
    assert await rca_service.compare_similar_cases(ctx, []) == []
    assert rca_service.current_label("자재", ctx) == "이번"


def test_ipc_items_are_split_into_environment_method_and_material() -> None:
    """작업실 온습도·외기 습도 IPC는 환경, 용기 개방·대기는 방법, 투입 수분은 자재, 그 밖은 측정."""
    from app.core.batch_variables import ipc_variable

    assert ipc_variable("powder_room_temp", "작업실 온도", "°C").category_6m == "환경"
    assert ipc_variable("powder_outdoor_rh", "외기 상대습도", "%").category_6m == "환경"
    assert ipc_variable("powder_container_open", "용기 개방 시간", "분").category_6m == "방법"
    assert (
        ipc_variable("powder_trial_open_moisture", "시험 개방 대기 수분", "%").category_6m == "방법"
    )
    assert ipc_variable("powder_container_moisture", "용기 투입 시 수분", "%").category_6m == "자재"
    assert ipc_variable("weight_variation", "질량편차", "%").category_6m == "측정"
