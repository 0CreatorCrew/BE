"""search_regulation_docs — 실제 Qdrant Cloud + 실제 임베딩 (QDRANT_* 없으면 skip, 읽기 전용)."""

import pytest

from app.agents.tools.document_tools import DOCUMENT_TITLES, search_regulation_docs
from app.repositories.vector_search_repository import VectorSearchRepository

pytestmark = pytest.mark.anyio


async def test_search_regulation_docs_live(repository: VectorSearchRepository) -> None:
    result = await search_regulation_docs(
        repository, "공정 중 관리 기준과 예상 수율", kinds=["manufacture"], limit=3
    )

    assert result["source"] == "kgmp"
    assert 1 <= len(result["results"]) <= 3
    for hit in result["results"]:
        assert hit["document"] == DOCUMENT_TITLES["manifacture"]
        assert hit["location"].startswith("PDF ")
        assert hit["chunk_id"]
        assert hit["excerpt"]
        assert hit["evidence"]["ref"] == hit["chunk_id"]
