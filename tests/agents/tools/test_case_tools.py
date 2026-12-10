"""지난 사건 툴 거르기 — DB·LLM 없음."""

from app.agents.tools.case_tools import find_cases, incident_status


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


def test_latest_skips_unconfirmed_and_excluded_cases() -> None:
    """'저번에 수율이 떨어졌을 때' = 지금 보는 배치를 뺀, 원인이 확정된 가장 최근 사건."""
    result = find_cases(CASES, exclude_batches=["760"])

    assert result["selection"] == "latest"
    assert [c["batch_no"] for c in result["cases"]] == ["717"]  # 851은 RCA 승인 전
    assert result["excluded_batches"] == ["760"]
    # 진행 중인 사건은 따로 알린다 (지금 일탈이 진행 중임을 덧붙이도록)
    assert [c["batch_no"] for c in result["in_progress"]] == ["851", "760"]
    assert result["in_progress"][0] == {
        "incident_no": "INC-851",
        "batch_no": "851",
        "occurred_at": "2026-12-10",
        "display_status": "RCA 보고서 검토 중",
    }


def test_latest_is_most_recent_confirmed_case() -> None:
    assert find_cases(CASES)["cases"][0]["batch_no"] == "760"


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
