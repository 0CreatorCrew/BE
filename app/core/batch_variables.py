"""배치 비교에 쓰는 변수 카탈로그. 순수 데이터라 services·agents 어디서나 import한다.

- 고정 열(`br_step`, `br_tableting_summary`)은 아래 `FIXED_VARIABLES`에 화면 이름·단위·6M을 둔다.
- 원료 시험(`material_lot_test_result`)과 IPC(`br_ipc_result`) 항목은 DB 항목 마스터에서
  이름·단위를 받아 `material_variable()` / `ipc_variable()`로 만든다 (항목이 늘어도 코드 수정 없음).
- 6M 배정은 화면 예시를 따른다: 셋업·시운전 = 방법, 정지·압축력·배출력 = 설비,
  중량 편차·SREL = 측정, 주성분 로트 시험 = 자재, 작업 시작 시각·주말 운전 = 인력.
  IPC는 측정이고, 작업실 온습도·외기 습도(`ENVIRONMENT_IPC_ITEMS`)는 환경,
  용기 개방·대기 시간(`METHOD_IPC_ITEMS`)과 개방/밀폐 대기 비교시험(`TRIAL_IPC_PREFIX`)은 방법,
  혼합분말 투입 수분(`MATERIAL_IPC_ITEMS`)은 자재다
(분말 자체의 상태값이라 측정 관리 문제가 아니다).
- 화면·대화에서 다르게 부르는 이름은 `VARIABLE_ALIASES`에 둔다 (`variable_of_alias`).
"""

import re

from app.schemas.investigation import VariableInfo

OUTCOME = "yield_pct"


def _v(
    name: str,
    label: str,
    unit: str | None,
    category_6m: str | None,
    source_system: str = "MES",
    role: str = "factor",
) -> VariableInfo:
    return VariableInfo(
        name=name,
        label=label,
        unit=unit,
        category_6m=category_6m,
        source_system=source_system,
        role=role,
    )


# br_step (공정 기록) — 열 이름 = 변수 이름
STEP_VARIABLES: tuple[VariableInfo, ...] = (
    _v(OUTCOME, "공정 수율", "%", None, role="outcome"),
    _v("startup_waste_count", "셋업 폐기", "정", "방법"),
    _v("work_start_hour", "작업 시작 시각", "시", "인력"),
)

# br_tableting_summary (타정 기록 요약) — 열 이름 = 변수 이름
TABLETING_VARIABLES: tuple[VariableInfo, ...] = (
    _v("setup_duration_min", "셋업 시간", "분", "방법"),
    _v("trial_run_count", "시운전 횟수", "회", "방법"),
    _v("fom_change", "셋업 충전장치 속도 변경 횟수", "회", "방법"),
    _v("startup_tbl_fill_range", "셋업 충전 깊이 범위", "mm", "방법"),
    _v("startup_tbl_fill_mean", "셋업 평균 충전 깊이", "mm", "방법"),
    _v("startup_main_comp_force_mean", "셋업 평균 본압축력", "kN", "방법"),
    _v("tbl_speed_mean", "타정 속도", "천 정/시간", "방법"),
    _v("tbl_speed_change_normalized", "타정 속도 변경 횟수(정규화)", None, "방법"),
    _v("setup_stop_min", "셋업 중 정지", "분", "설비", "설비 이력"),
    _v("production_stop_min", "본생산 중 정지", "분", "설비", "설비 이력"),
    _v("tbl_speed_0_duration_normalized", "속도 0 누적 시간(정규화)", None, "설비", "설비 이력"),
    _v("fom_mean", "충전장치 회전속도", "rpm", "설비"),
    _v("main_comp_force_mean", "본압축력 평균", "kN", "설비"),
    _v("main_comp_force_sd", "본압축력 표준편차", "kN", "설비"),
    _v("main_comp_force_median", "본압축력 중앙값", "kN", "설비"),
    _v("pre_comp_force_mean", "예압축력 평균", "kN", "설비"),
    _v("tbl_fill_mean", "충전 깊이 평균", "mm", "설비"),
    _v("tbl_fill_sd", "충전 깊이 표준편차", "mm", "설비"),
    _v("stiffness_mean", "하부 펀치 강성 평균", "N", "설비"),
    _v("stiffness_max", "하부 펀치 강성 최댓값", "N", "설비"),
    _v("stiffness_min", "하부 펀치 강성 최솟값", "N", "설비"),
    _v("ejection_mean", "배출력 평균", "N", "설비"),
    _v("ejection_max", "최대 배출력", "N", "설비"),
    _v("ejection_min", "배출력 최솟값", "N", "설비"),
    _v("srel_startup_mean", "셋업 본압축력 RSD", "%", "측정"),
    _v("srel_production_mean", "본생산 본압축력 RSD 평균", "%", "측정"),
    _v("srel_production_max", "본생산 본압축력 RSD 최댓값", "%", "측정"),
    _v("cyl_height_mean", "정제 원통부 높이", "mm", "측정"),
    _v("total_waste_normalized", "총 배제 정제 수(정규화)", None, "측정"),
    _v("weekend_run", "주말 운전", "0/1", "인력"),
)

FIXED_VARIABLES: dict[str, VariableInfo] = {
    v.name: v for v in (*STEP_VARIABLES, *TABLETING_VARIABLES)
}

TABLETING_COLUMNS: tuple[str, ...] = tuple(v.name for v in TABLETING_VARIABLES)

MATERIAL_PREFIX = "api_"
IPC_PREFIX = "ipc_"


def material_variable(item_code: str, item_name: str, unit: str | None) -> VariableInfo:
    """주성분 로트 시험 항목 (예: water → api_water, '주성분 수분')."""
    return _v(f"{MATERIAL_PREFIX}{item_code}", f"주성분 {item_name}", unit, "자재", "LIMS")


ENVIRONMENT_IPC_ITEMS = frozenset({"powder_room_temp", "powder_room_rh", "powder_outdoor_rh"})
"""IPC로 적재된 환경 기록 (작업실 온도·상대습도, 외기 상대습도). 6M = 환경.
ponytail: 항목 코드 목록. 환경 항목이 늘면 ipc_item에 분류 칸을 두는 쪽으로 옮긴다."""


METHOD_IPC_ITEMS = frozenset({"powder_container_open", "powder_container_wait"})
"""IPC로 적재된 작업 방법 기록 (용기 개방 시간·대기 시간). 6M = 방법."""


TRIAL_IPC_PREFIX = "powder_trial_"
"""같은 분말을 개방/밀폐로 대기시켜 수분·배출력을 견준 비교시험 (예: powder_trial_open_moisture).
작업 방법(개방 대기)의 효과를 이 배치에서 직접 잰 값이라 6M = 방법.
일탈 배치에만 있어 평소 값은 없다."""


MATERIAL_IPC_ITEMS = frozenset({"powder_container_moisture"})
"""IPC로 적재된 혼합분말 상태값 (용기 투입 시 수분). 6M = 자재.
흡습한 분말이라는 자재 상태이지 측정·채취 방법의 문제가 아니다."""


def ipc_variable(item_code: str, item_name: str, unit: str | None) -> VariableInfo:
    """공정 중 시험(IPC) 항목 (예: 질량편차). 환경·작업 방법·분말 상태 기록은 6M 환경·방법·자재."""
    category = "측정"
    if item_code in ENVIRONMENT_IPC_ITEMS:
        category = "환경"
    elif item_code in METHOD_IPC_ITEMS or item_code.startswith(TRIAL_IPC_PREFIX):
        category = "방법"
    elif item_code in MATERIAL_IPC_ITEMS:
        category = "자재"
    return _v(f"{IPC_PREFIX}{item_code}", item_name, unit, category, "LIMS")


VARIABLE_ALIASES: dict[str, tuple[str, ...]] = {
    f"{IPC_PREFIX}powder_container_moisture": (
        "분말 수분",
        "혼합분말 수분",
        "투입 수분",
        "투입 시 수분",
        "투입 시 분말 수분",
        "투입 시 혼합분말 수분",
    ),
}
"""변수 → 화면 이름과 다르게 부르는 말. RCA 화면의 원인은 '투입 시 분말 수분 상승'인데 변수의
화면 이름은 '용기 투입 시 수분'이라, 별칭이 없으면 '분말 수분'이 없는 지표가 된다 (이슈 #75).
원료 시험의 '주성분 수분'(`api_*`)은 다른 측정이므로 넣지 않는다."""


_CHANGE_WORDS = re.compile(r"(?:이|가|의)?(?:상승|증가|하락|감소|저하|변화)$")


def variable_key(name: str) -> str:
    """부르는 말을 견주는 열쇠. 공백과 끝의 변화 표현을 뺀다 ('투입 시 분말 수분 상승' →
    '투입시분말수분'). 원인은 '수분 상승'처럼 말하지만 지표 이름은 '수분'이다."""
    return _CHANGE_WORDS.sub("", "".join(name.split()))


_VARIABLE_BY_ALIAS: dict[str, str] = {
    variable_key(alias): variable for variable, names in VARIABLE_ALIASES.items() for alias in names
}


def variable_of_alias(name: str) -> str | None:
    """부르는 말 → 변수 이름. `variable_key`가 같을 때만 (비슷한 이름을 짐작하지 않는다)."""
    return _VARIABLE_BY_ALIAS.get(variable_key(name))
