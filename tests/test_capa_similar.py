"""CAPA 분석 '유사 사례' 순위 (`capa_service.rank_similar_cases`) — DB 불필요."""

from app.services.capa_service import MAX_SIMILAR_CASES, rank_similar_cases


def _case(incident_id: int, *categories: str) -> dict:
    return {
        "incident_id": incident_id,
        "root_causes": [{"category_6m": c} for c in categories],
    }


def test_more_shared_6m_comes_first_then_given_order() -> None:
    cases = [_case(9, "설비"), _case(8, "방법"), _case(7, "방법", "환경", "방법"), _case(6, "방법")]

    ranked = rank_similar_cases({"방법", "환경"}, cases)

    assert [(c["incident_id"], matched) for c, matched in ranked] == [
        (7, ["방법", "환경"]),
        (8, ["방법"]),
        (6, ["방법"]),
        (9, []),  # 겹치는 6M이 없어도 최신 종결 사례로 남는다
    ]


def test_at_most_five_cases() -> None:
    cases = [_case(i, "방법") for i in range(10, 0, -1)]
    ranked = rank_similar_cases({"방법"}, cases)
    assert [c["incident_id"] for c, _ in ranked] == [10, 9, 8, 7, 6]
    assert len(ranked) == MAX_SIMILAR_CASES


def test_no_cases() -> None:
    assert rank_similar_cases({"방법"}, []) == []
