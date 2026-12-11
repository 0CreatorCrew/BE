"""지난 사건 툴 거르기 — DB·LLM 없음."""

import pytest

from app.agents.tools.case_tools import find_cases, incident_status, similar_cases


def _case(batch: str, product: str, *, occurred: str, closed: bool, approved: bool) -> dict:
    return {
        "incident_no": f"INC-{batch}",
        "batch_no": batch,
        "product_code": product,
        "occurred_at": occurred,
        "status": "완료" if closed else "RCA 보고서 작성 중",
        "display_status": "완료" if closed else "RCA 보고서 검토 중",
        "closed": closed,
        "rca_approved": approved,
        "root_causes": [],
        "capa_actions": [],
    }


# 서비스가 넘기는 순서 = 발생 일시 최신순
CASES = [
    _case("851", "13", occurred="2026-12-10", closed=False, approved=False),
    _case("760", "13", occurred="2026-10-01", closed=False, approved=True),
    _case("717", "17", occurred="2026-08-26", closed=True, approved=True),
]


def test_filters_by_batch_and_product() -> None:
    assert [c["batch_no"] for c in find_cases(CASES, batch_nos=["Batch 717"])["cases"]] == ["717"]
    assert [c["batch_no"] for c in find_cases(CASES, product_code="17")["cases"]] == ["717"]


def test_named_batch_returns_its_case_even_in_progress() -> None:
    result = find_cases(CASES, batch_nos=["851"])
    assert result["selection"] == "batches"
    assert [c["batch_no"] for c in result["cases"]] == ["851"]


@pytest.mark.parametrize("past_only", [False, True])
def test_latest_is_most_recent_closed_case(past_only: bool) -> None:
    """'저번에 수율이 떨어졌을 때' = 종결된 가장 최근 사건. RCA가 승인된 760도 종결 전이라 뺀다."""
    result = find_cases(CASES, past_only=past_only)

    assert result["selection"] == "latest"
    assert [c["batch_no"] for c in result["cases"]] == ["717"]
    assert result["in_progress"] == []  # 진행 중인 사건은 '저번' 답에 섞이지 않는다


def test_latest_skips_batch_in_view() -> None:
    closed = [{**CASES[0], "closed": True, "rca_approved": True}, *CASES[1:]]

    assert [c["batch_no"] for c in find_cases(closed)["cases"]] == ["851", "717"]
    assert [c["batch_no"] for c in find_cases(closed, exclude_batches=["851"])["cases"]] == ["717"]


@pytest.mark.parametrize("batch_nos", [["851"], ["760"], ["851", "760"], ["999"]])
def test_past_only_ignores_open_batches(batch_nos: list[str]) -> None:
    """배치를 쓰지 않은 질문에 LLM이 보던 배치를 넘겨도 종결된 사건만 준다."""
    result = find_cases(CASES, batch_nos=batch_nos, past_only=True)

    assert result["selection"] == "latest"
    assert [c["batch_no"] for c in result["cases"]] == ["717"]


def test_past_only_keeps_closed_batch() -> None:
    """'그때 조치는?' — 앞에서 답한 717을 LLM이 넘기면 그 사건."""
    result = find_cases(CASES, batch_nos=["717"], past_only=True)
    assert (result["selection"], result["cases"][0]["batch_no"]) == ("batches", "717")
    assert result["in_progress"] == []


def test_product_without_closed_case_falls_back_to_other_product() -> None:
    """보던 851의 제품으로 좁혀도 '지난 사건이 없다'가 아니라 다른 제품의 717."""
    result = find_cases(CASES, product_code="13", past_only=True)

    assert (result["status"], result["other_product"]) == ("ok", True)
    assert [c["batch_no"] for c in result["cases"]] == ["717"]
    assert find_cases(CASES, product_code="17")["other_product"] is False


def test_no_closed_case_tells_open_ones() -> None:
    result = find_cases(CASES[:2])

    assert (result["status"], result["cases"]) == ("no_results", [])
    assert [c["batch_no"] for c in result["in_progress"]] == ["851", "760"]
    assert result["in_progress"][0] == {
        "incident_no": "INC-851",
        "batch_no": "851",
        "occurred_at": "2026-12-10",
        "display_status": "RCA 보고서 검토 중",
    }


def test_no_past_case_is_reported_not_invented() -> None:
    result = find_cases(CASES[:1])
    assert (result["status"], result["n_cases"], result["cases"]) == ("no_results", 0, [])
    assert [c["batch_no"] for c in result["in_progress"]] == ["851"]


def test_unknown_batch_is_reported_not_invented() -> None:
    result = find_cases(CASES, batch_nos=["999"])
    assert (result["status"], result["cases"], result["not_found"]) == ("no_results", [], ["999"])


def test_incident_status_of_a_batch_or_open_cases() -> None:
    assert [c["batch_no"] for c in incident_status(CASES, batch_nos=["851"])["cases"]] == ["851"]
    # 배치를 말하지 않으면 종결되지 않은 사건 전부
    assert [c["batch_no"] for c in incident_status(CASES)["cases"]] == ["851", "760"]
    assert incident_status(CASES[2:])["status"] == "no_results"


# ── 원인이 비슷한 사건 (이슈 #75) ───────────────────────────────────────────────

MOISTURE, EJECTION, OPEN = (
    "ipc_powder_container_moisture",
    "ejection_max",
    "ipc_powder_container_open",
)
LABELS = {MOISTURE: "용기 투입 시 수분", EJECTION: "최대 배출력", OPEN: "용기 개방 시간"}


def _with_cause(case: dict, category_6m: str, **values: tuple[str, str]) -> dict:
    """근본원인 R1과 그 원인의 측정값(변수 → 이번 값·평소 값)을 더한 사건."""
    return {
        **case,
        "rca_result": "확정" if case["rca_approved"] else "초안(승인 전)",
        "root_causes": [{"cause": "R1", "category_6m": category_6m, "cause_desc": "흡습"}],
        "factors": [
            {
                "causes": ["R1"],
                "variable": name,
                "label": LABELS[name],
                "current_value": current,
                "usual_value": usual,
            }
            for name, (current, usual) in values.items()
        ],
    }


# 실제 데이터와 같은 모양: 851(자재)과 717(방법)은 6M도 제품도 다르고 투입 수분만 겹친다.
SIMILAR = [
    _with_cause(CASES[0], "자재", **{MOISTURE: ("3.382%", "3.068%"), OPEN: ("18.2분", "3분")}),
    {**CASES[1], "factors": []},
    _with_cause(CASES[2], "방법", **{EJECTION: ("295.7N", "155N"), MOISTURE: ("3.39%", "3.1%")}),
]


def test_similar_case_is_found_across_6m_and_product() -> None:
    result = similar_cases(SIMILAR, base_batch_no="851번")

    assert result["status"] == "ok"
    [case] = result["cases"]
    assert case["batch_no"] == "717"
    assert case["same_product"] is False
    assert case["matched_variables"] == [
        {
            "label": "용기 투입 시 수분",
            "current_value": "3.39%",
            "usual_value": "3.1%",
            "base_current_value": "3.382%",
            "base_usual_value": "3.068%",
        }
    ]
    assert result["draft_cases"] == []
    assert (result["base_case"]["batch_no"], result["base_case"]["rca_result"]) == (
        "851",
        "초안(승인 전)",
    )


def test_unapproved_case_is_returned_as_draft() -> None:
    """717을 기준으로 물으면 RCA 승인 전인 851은 확정 사건과 나눠 준다."""
    result = similar_cases(SIMILAR, base_batch_no="717")

    assert result["cases"] == []
    [draft] = result["draft_cases"]
    assert (draft["batch_no"], draft["rca_result"]) == ("851", "초안(승인 전)")
    assert result["base_case"]["root_causes"][0]["category_6m"] == "방법"


@pytest.mark.parametrize(
    "name", [MOISTURE, "용기 투입 시 수분", "분말 수분", "투입 시 분말 수분 상승"]
)
def test_similar_case_by_variable_without_base_batch(name: str) -> None:
    """배치를 말하지 않아도 지목한 원인으로 찾는다. 이름·화면 이름·별칭 모두 된다."""
    result = similar_cases(SIMILAR, variables=[name])

    assert [c["batch_no"] for c in result["cases"]] == ["717"]
    assert [c["batch_no"] for c in result["draft_cases"]] == ["851"]
    assert (result["base_case"], result["cases"][0]["same_product"]) == (None, None)


def test_variables_narrow_the_search() -> None:
    result = similar_cases(SIMILAR, base_batch_no="851", variables=[OPEN])
    assert (result["status"], result["reason"], result["cases"]) == ("no_results", "no_match", [])


def test_unknown_variable_falls_back_to_base_causes() -> None:
    """LLM이 원인이 아닌 지표(수율)를 넘겨도 기준 사건의 원인으로 찾는다."""
    result = similar_cases(SIMILAR, base_batch_no="851", variables=["yield_pct"])

    assert [c["batch_no"] for c in result["cases"]] == ["717"]
    assert result["unknown_variables"] == ["yield_pct"]


def test_more_overlap_comes_first_then_latest() -> None:
    both = {MOISTURE: ("3.4%", "3.1%"), OPEN: ("20분", "3분")}
    cases = [
        SIMILAR[0],
        _with_cause(CASES[1], "자재", **{MOISTURE: ("3.3%", "3.1%")}),
        SIMILAR[2],
        _with_cause({**CASES[2], "batch_no": "700"}, "방법", **both),
    ]

    result = similar_cases(cases, base_batch_no="851")

    assert [c["batch_no"] for c in result["cases"]] == ["700", "760", "717"]


def test_no_similar_case_says_why() -> None:
    def reason(cases: list[dict], batch: str | None) -> str:
        result = similar_cases(cases, base_batch_no=batch)
        assert (result["status"], result["cases"]) == ("no_results", [])
        return result["reason"]

    assert reason(SIMILAR[:2], "851") == "no_match"
    assert reason(CASES, "851") == "no_base_cause"  # RCA 전
    assert reason(SIMILAR, "999") == "no_base_case"
    assert reason(SIMILAR, None) == "no_base_case"


def test_unknown_variable_without_base_lists_names_to_retry() -> None:
    result = similar_cases(SIMILAR, variables=["분말 상태"])

    assert (result["status"], result["reason"]) == ("no_results", "unknown_variable")
    assert result["unknown_variables"] == ["분말 상태"]
    assert result["cause_variables"] == ["용기 개방 시간", "용기 투입 시 수분", "최대 배출력"]
