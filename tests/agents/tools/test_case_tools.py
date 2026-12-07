"""지난 사건 툴 거르기 — DB·LLM 없음."""

from app.agents.tools.case_tools import find_cases

CASES = [
    {"batch_no": "851", "product_code": "13", "root_causes": [], "capa_actions": []},
    {"batch_no": "717", "product_code": "17", "root_causes": [], "capa_actions": []},
]


def test_filters_by_batch_and_product() -> None:
    assert [c["batch_no"] for c in find_cases(CASES, batch_nos=["Batch 717"])["cases"]] == ["717"]
    assert [c["batch_no"] for c in find_cases(CASES, product_code="13")["cases"]] == ["851"]
    assert find_cases(CASES)["n_cases"] == 2


def test_unknown_batch_is_reported_not_invented() -> None:
    result = find_cases(CASES, batch_nos=["999"])
    assert result == {"status": "no_results", "n_cases": 0, "cases": [], "not_found": ["999"]}
