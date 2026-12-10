"""CAPA 초안·평가 계획·유효성 평가의 결정적 검증. LLM 출력을 그대로 믿지 않는다
(순수 함수, I/O 없음).

- 문서 근거: LLM이 인용한 `chunk_id`가 **이번 실행에서 성공한 문서 검색(`search_regulation`·
  `search_sop`) 결과**에 있을 때만 인정한다 (RCA `verify_chain`의 tool_call_id 규칙과 같은 원리).
  라벨·위치·출처(kgmp | sop)·원문 발췌는 검색 결과에서 서버가 붙인다 (`CapaEvidence`, CAPA 분석
  화면 '문서 근거'). `warning`이 달린 구절은 인용에서 제외한다.
- 참고 사례: SOP의 사례 구역(`section: "사례"` — 지난 일탈의 원인·CA·PA)은 이 배치의 사실이 아니라
  직접 근거(`chunk_ids`)로 쓸 수 없고 참고 사례(`reference_chunk_ids`, 라벨 `(참고 사례)`)로만 쓴다.
  참고 사례는 시정조치·예방조치 모두 쓸 수 있다.
- 수치: 입력(근거 원인·승인된 조치·인용 원문)에 없는 수치는 "Agent 제안 수치"로 표시한다.
  프롬프트만으로 "지어내지 말라"를 보장할 수 없어서(예: 입력에 없는 "개방 시간 10분 이내")
  서버가 한 번 더 본다. 표시 문구는 승인 뒤 `capa_action`에 그대로 복사돼도 사실이어야 하므로
  상태("승인 대기")를 말하지 않는다. 입력 쪽 숫자는 `R10`·`CA-R1-01`처럼 식별자에 붙은 것을 뺀다.
- 유효성 평가: 판정은 `EvalFacts`(결정적) 값을 그대로 쓴다. LLM 글의 수치는 비교 값·승인된
  조치·평가 계획에 있어야 하고, 없으면 같은 방식으로 표시한다.
- 인용·형식이 틀리면 `DraftRejected`를 올린다. `feedback`을 LLM에 돌려주어 다시 쓰게 한다.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AnyMessage

from app.agents.messages import tool_call_log
from app.schemas.capa_agent import (
    ActionContent,
    ActionDraft,
    CapaCause,
    CapaEvidence,
    CapaTask,
    EvalContent,
    EvalDraft,
    PlanContent,
    PlanDraft,
)

SEARCH_TOOLS = frozenset({"search_regulation", "search_sop"})
"""인용할 수 있는 결과를 내는 문서 검색 툴 (KGMP 고시, 사내 SOP)."""
DOCUMENT_SOURCES = frozenset({"kgmp", "sop"})
"""검색 결과의 `source` 중 `CapaEvidence.source`로 저장하는 값."""
CASE_SECTION = "사례"
"""SOP 검색 결과의 `section` 값 중 지난 일탈 사례. 참고 사례로만 인용한다."""
REFERENCE_SUFFIX = " (참고 사례)"
PROPOSAL_NOTE = "(※ Agent 제안 수치: {numbers} — 입력·근거에 없는 값)"

_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_KOREAN_UNITS = "%p|%|°C|℃|시간|분|초|일|주|개월|회|건|배치|정|개|배|이하|이상|미만|초과"
_ASCII_UNITS = "kg|mg|mm|rpm|kN|N|g|L"
_UNIT_NUMBER = re.compile(
    rf"(?<![0-9A-Za-z.,])({_NUMBER})(?:({_KOREAN_UNITS})|[ ]?({_ASCII_UNITS})(?![A-Za-z]))"
)
_ANY_NUMBER = re.compile(rf"(?<![0-9A-Za-z.,])({_NUMBER})")
_NOTE_PREFIX, _NOTE_SUFFIX = PROPOSAL_NOTE.split("{numbers}")
_PROPOSAL = re.compile(rf"{re.escape(_NOTE_PREFIX)}(.*?){re.escape(_NOTE_SUFFIX)}")


# ── 문서 근거 ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Sources:
    """이번 실행에서 문서 검색(`SEARCH_TOOLS`)이 돌려준 구절. chunk_id로 찾는다."""

    cited: dict[str, dict[str, Any]] = field(default_factory=dict)
    """인용할 수 있는 구절 (chunk_id → 검색 결과 항목 + 검색 결과의 `source`)."""
    excluded: dict[str, str] = field(default_factory=dict)
    """검색은 됐지만 인용에서 뺀 구절 (chunk_id → 사유). `warning`이 달린 구절."""
    search_failed: bool = False
    """검색 호출이 실패한 적이 있는가 (저장소 미설정·장애). 문서 근거 칸을 '확인 필요'로 남긴다."""


def collect_sources(messages: Sequence[AnyMessage]) -> Sources:
    """툴 루프 메시지에서 성공한 문서 검색(KGMP·SOP) 결과를 모은다."""
    cited: dict[str, dict[str, Any]] = {}
    excluded: dict[str, str] = {}
    failed = False
    for call in tool_call_log(messages).values():
        if call["name"] not in SEARCH_TOOLS:
            continue
        if call["error"]:
            failed = True
            continue
        found = _search_results(call["content"])
        if found is None:
            continue
        source, results = found
        for item in results:
            chunk_id = item.get("chunk_id")
            if not isinstance(chunk_id, str) or not chunk_id:
                continue
            warning = item.get("warning")
            if warning:
                excluded[chunk_id] = f"‘{warning}’ 경고가 있어 인용에서 제외했습니다."
                cited.pop(chunk_id, None)
            elif chunk_id not in excluded:
                cited[chunk_id] = {**item, "source": source}
    return Sources(cited=cited, excluded=excluded, search_failed=failed)


def _search_results(content: Any) -> tuple[str | None, list[dict[str, Any]]] | None:
    """검색 툴 결과 → (출처 `kgmp`·`sop`, 결과 항목). 성공한 검색 결과가 아니면 None."""
    if not isinstance(content, str):
        return None
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("status") not in ("ok", "no_results"):
        return None
    results = data.get("results") or []
    source = data.get("source")
    return (source if isinstance(source, str) else None), [
        r for r in results if isinstance(r, dict)
    ]


class DraftRejected(ValueError):
    """LLM 출력이 규칙에 맞지 않음. `feedback`을 다음 시도의 입력에 넣는다."""

    def __init__(
        self,
        task: CapaTask,
        field_name: str,
        invalid: Sequence[str],
        reason: str,
        allowed: Iterable[str] = (),
    ) -> None:
        self.feedback = {
            "원인 번호": task.cause_no,
            "조치 유형": task.action_type,
            "필드": field_name,
            "잘못 쓴 값": list(invalid),
            "허용 값": list(allowed),
            "사유": reason,
        }
        super().__init__(f"{task.action_type} 원인 {task.cause_no} · {field_name}: {reason}")


def _evidence(chunk_ids: Sequence[str], sources: Sources, *, reference: bool) -> list[CapaEvidence]:
    suffix = REFERENCE_SUFFIX if reference else ""
    refs: list[CapaEvidence] = []
    for chunk_id in dict.fromkeys(chunk_ids):
        hit = sources.cited[chunk_id]
        refs.append(
            CapaEvidence(
                kind="document",
                label=f"{hit.get('document') or 'KGMP'}{suffix}",
                ref=chunk_id,
                location=hit.get("location") or None,
                source=hit.get("source") if hit.get("source") in DOCUMENT_SOURCES else None,
                excerpt=hit.get("excerpt") or None,
            )
        )
    return refs


def _is_case(sources: Sources, chunk_id: str) -> bool:
    return sources.cited.get(chunk_id, {}).get("section") == CASE_SECTION


def _check_citations(
    task: CapaTask, field_name: str, chunk_ids: Sequence[str], sources: Sources
) -> None:
    invalid = [c for c in dict.fromkeys(chunk_ids) if c not in sources.cited]
    if not invalid:
        return
    reasons = [
        f"{c}: {sources.excluded.get(c, '이번 실행의 검색 결과에 없습니다.')}" for c in invalid
    ]
    raise DraftRejected(
        task,
        field_name,
        invalid,
        "인용할 수 없는 chunk_id — " + " / ".join(reasons),
        allowed=sources.cited,
    )


# ── 수치 ─────────────────────────────────────────────────────────────────────


_COUNT_KEYS = re.compile(
    r"^(n|n_.*|.*_n|rank|alpha|top_k|limit|batch|batches|.*_batch|.*_batches|batch_no|.*_id|.*_ids)$"
)


def tool_data_texts(messages: Sequence[AnyMessage]) -> list[str]:
    """성공한 조회·통계 툴(검색 제외)이 돌려준 **측정·기록 값**의 텍스트.

    조사 데이터의 수치를 입력으로 인정하는 데 쓴다. 표본 수(`n_*`)·순위·배치 번호·ID처럼
    측정값이 아닌 필드는 뺀다 — 그 숫자가 근거 없는 수치를 가려 주면 안 된다.
    검색 결과는 인용한 구절만 입력으로 치므로(`_allowed_values`) 여기서도 뺀다.
    """
    texts: list[str] = []
    for call in tool_call_log(messages).values():
        if call["name"] in SEARCH_TOOLS or call["error"] or not isinstance(call["content"], str):
            continue
        try:
            data = json.loads(call["content"])
        except ValueError:
            continue
        _collect_values(data, texts)
    return texts


def _collect_values(node: Any, out: list[str], key: str = "") -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            _collect_values(v, out, str(k))
    elif isinstance(node, list):
        for v in node:
            _collect_values(v, out, key)
    elif isinstance(node, bool) or node is None or _COUNT_KEYS.match(key):
        return
    elif isinstance(node, int | float | str):
        out.append(str(node))


def _values(texts: Iterable[str]) -> set[float]:
    return {float(m.replace(",", "")) for t in texts for m in _ANY_NUMBER.findall(t)}


def unsupported_numbers(text: str, allowed: set[float]) -> list[str]:
    """단위가 붙은 수치 중 입력·근거에 없는 값 (예: `10분`, `100%`). 처음 나온 순서."""
    found: list[str] = []
    for match in _UNIT_NUMBER.finditer(text):
        number, korean, ascii_unit = match.groups()
        if float(number.replace(",", "")) not in allowed:
            found.append(f"{number}{korean or ascii_unit}")
    return list(dict.fromkeys(found))


def flag_unsupported_numbers(text: str, allowed: set[float]) -> str:
    """입력에 없는 수치가 있으면 Agent 제안 수치라는 설명을 덧붙인다. 없으면 그대로."""
    numbers = unsupported_numbers(text, allowed)
    if not numbers:
        return text
    return f"{text} {PROPOSAL_NOTE.format(numbers=', '.join(numbers))}"


def _allowed_values(
    cause: CapaCause,
    sources: Sources,
    cited_ids: Iterable[str],
    context: Iterable[str],
    approved_action: Mapping[str, str] | None = None,
) -> set[float]:
    texts = [cause.cause_desc, cause.adoption_evidence, *context]
    for chunk_id in cited_ids:
        hit = sources.cited.get(chunk_id, {})
        texts.extend(str(hit.get(key) or "") for key in ("heading", "excerpt"))
        texts.extend(str(c) for c in hit.get("clause_path") or [])
    allowed = _values(texts)
    # 승인된 조치의 수치도 근거로 쓰되, 초안에서 Agent 제안 수치로 표시된 값은 뺀다.
    # 사람이 승인했다고 근거 없는 수치가 평가 계획에서 근거 있는 값처럼 보이면 안 된다.
    approved = list((approved_action or {}).values())
    proposed = _values(n for t in approved for n in _PROPOSAL.findall(t))
    return allowed | (_values(_PROPOSAL.sub("", t) for t in approved) - proposed)


# ── 초안·평가 계획 검증 ───────────────────────────────────────────────────────


def _check_no_case_as_direct(task: CapaTask, chunk_ids: Sequence[str], sources: Sources) -> None:
    """SOP 사례 구역을 직접 근거로 쓰지 않았는지. 사례는 지난 일탈이라 이 배치의 근거가 아니다."""
    cases = [c for c in dict.fromkeys(chunk_ids) if _is_case(sources, c)]
    if cases:
        raise DraftRejected(
            task,
            "chunk_ids",
            cases,
            "SOP 사례 구역은 지난 일탈의 기록이라 직접 근거로 쓸 수 없습니다. "
            "참고 사례라면 reference_chunk_ids에 넣고, 직접 근거는 SOP 절차나 KGMP 조항을 쓰세요.",
            allowed=[c for c in sources.cited if not _is_case(sources, c)],
        )


def _check_echo(task: CapaTask, cause_no: int, action_type: str) -> None:
    if cause_no != task.cause_no:
        raise DraftRejected(task, "cause_no", [str(cause_no)], "요청한 원인 번호와 다릅니다.")
    if action_type != task.action_type:
        raise DraftRejected(task, "action_type", [action_type], "요청한 조치 유형과 다릅니다.")


def verify_action(
    draft: ActionDraft,
    task: CapaTask,
    cause: CapaCause,
    sources: Sources,
    context: Sequence[str] = (),
) -> ActionContent:
    """초안 단계 출력 검증. `context`는 입력에 있던 그 밖의 텍스트(조사 데이터 요약 등)."""
    if task.stage != "초안":
        raise ValueError(f"verify_action은 초안 단계용입니다: {task.stage}")
    _check_echo(task, draft.cause_no, draft.action_type)
    _check_citations(task, "chunk_ids", draft.chunk_ids, sources)
    _check_citations(task, "reference_chunk_ids", draft.reference_chunk_ids, sources)
    _check_no_case_as_direct(task, draft.chunk_ids, sources)

    cited = [*draft.chunk_ids, *draft.reference_chunk_ids]
    allowed = _allowed_values(cause, sources, cited, context)
    containment = draft.containment_proposal.strip() if task.action_type == "시정조치" else ""
    return ActionContent(
        risk_desc=flag_unsupported_numbers(draft.risk_desc, allowed),
        action_desc=flag_unsupported_numbers(draft.action_desc, allowed),
        scope=flag_unsupported_numbers(draft.scope, allowed),
        containment_proposal=flag_unsupported_numbers(containment, allowed) or None,
        rationale=flag_unsupported_numbers(draft.rationale, allowed),
        evidence=[
            *_evidence(draft.chunk_ids, sources, reference=False),
            *_evidence(
                [c for c in draft.reference_chunk_ids if c not in draft.chunk_ids],
                sources,
                reference=True,
            ),
        ],
    )


def verify_plan(
    draft: PlanDraft,
    task: CapaTask,
    cause: CapaCause,
    sources: Sources,
    context: Sequence[str] = (),
) -> PlanContent:
    """평가 계획 단계 출력 검증. 승인된 조치(`task.approved_action`)의 수치는 입력으로 본다."""
    if task.stage != "평가 계획":
        raise ValueError(f"verify_plan은 평가 계획 단계용입니다: {task.stage}")
    _check_echo(task, draft.cause_no, draft.action_type)
    _check_citations(task, "chunk_ids", draft.chunk_ids, sources)
    _check_no_case_as_direct(task, draft.chunk_ids, sources)

    allowed = _allowed_values(cause, sources, draft.chunk_ids, context, task.approved_action)
    return PlanContent(
        eval_metric=flag_unsupported_numbers(draft.eval_metric, allowed),
        eval_scope=flag_unsupported_numbers(draft.eval_scope, allowed),
        eval_period=flag_unsupported_numbers(draft.eval_period, allowed),
        acceptance_criteria=flag_unsupported_numbers(draft.acceptance_criteria, allowed),
        rationale=flag_unsupported_numbers(draft.rationale, allowed),
        evidence=_evidence(draft.chunk_ids, sources, reference=False),
    )


def verify_evaluation(
    draft: EvalDraft,
    task: CapaTask,
    cause: CapaCause,
    sources: Sources,
    context: Sequence[str] = (),
) -> EvalContent:
    """유효성 평가 출력 검증. 판정·대상 배치는 `task.evaluation`(결정적)에서 가져온다.
    `context`에는 비교 문장(`prompts.evaluation_lines`)을 넣는다."""
    facts = task.evaluation
    if task.stage != "유효성 평가" or facts is None:
        raise ValueError(f"verify_evaluation은 유효성 평가 단계용입니다: {task.stage}")
    _check_echo(task, draft.cause_no, draft.action_type)
    _check_citations(task, "chunk_ids", draft.chunk_ids, sources)
    _check_no_case_as_direct(task, draft.chunk_ids, sources)

    approved = {**(task.approved_action or {}), **(task.approved_plan or {})}
    allowed = _allowed_values(cause, sources, draft.chunk_ids, context, approved)
    return EvalContent(
        eval_result=flag_unsupported_numbers(draft.eval_result, allowed),
        effectiveness=facts.effectiveness,
        judgment_basis=flag_unsupported_numbers(draft.judgment_basis, allowed),
        eval_batches=facts.batches,
        rationale=flag_unsupported_numbers(draft.rationale, allowed),
        evidence=_evidence(draft.chunk_ids, sources, reference=False),
    )
