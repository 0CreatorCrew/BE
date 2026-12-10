"""CAPA 분석 '문서 근거' 묶기 (`capa_service.document_evidence`) — DB 불필요."""

from app.models import CapaActionRevision
from app.services.capa_service import document_evidence

SOP = "타정 수율 일탈 대응 표준작업절차서"


def _revision(action_type: str, *evidence: dict) -> CapaActionRevision:
    return CapaActionRevision(
        rca_id=1,
        cause_no=1,
        action_type=action_type,
        stage="초안",
        seq=1,
        revision=1,
        status="검토 대기",
        evidence=list(evidence),
    )


def _doc(chunk_id: str, label: str = SOP, **extra: object) -> dict:
    return {"kind": "document", "label": label, "ref": chunk_id, "location": None, **extra}


def test_direct_citation_wins_over_reference() -> None:
    [item] = document_evidence(
        [
            _revision("시정조치", _doc("SOP-SOP-13", f"{SOP} (참고 사례)", source="sop")),
            _revision("예방조치", _doc("SOP-SOP-13", source="sop", excerpt="사례")),
        ]
    )
    assert (item.reference, item.document, item.excerpt) == (False, SOP, "사례")
    assert item.action_ids == ["CA-R1-01", "PA-R1-01"]


def test_db_evidence_and_unknown_sources_are_skipped() -> None:
    db_ref = {"kind": "db", "label": "배치 기록", "ref": "851", "location": None}
    assert document_evidence([_revision("시정조치", db_ref, _doc("X-1"))]) == []


def test_sop_comes_before_kgmp() -> None:
    items = document_evidence(
        [_revision("시정조치", _doc("KGMP-p1-s1", "KGMP"), _doc("SOP-SOP-1"))]
    )
    assert [(i.source, i.chunk_id) for i in items] == [("sop", "SOP-SOP-1"), ("kgmp", "KGMP-p1-s1")]
