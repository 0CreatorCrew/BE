"""모델 조합 비교 지표 (이슈 #71) — 서버 JSON 로그 + 시연 시나리오 결과 → metrics.json, 조합 판정.

순수 계산만 둔다 (`demo_scenario.py`가 지표를 만들고 `compare_models.py`가 비교한다).

네 기준과 값의 출처:
- 업무 난이도(품질): 시나리오 검사(RCA·CAPA·알림) PASS, 챗봇 질문 정답률
- 응답 속도: RCA 실행 시간, 챗봇 TTFT·완료 P95, 작업(`task:`)별 LLM 시간 — `agent run finished`
- 도구 호출 정확도: 툴 오류율(`tool_errors / tool_calls`), RCA 근거 인정률(`five why verified`),
  CAPA 초안 검증 거부 수(`capa draft rejected`), 구조화 출력 실패 수
- 비용: 실행별 `cost_usd` 합계 (서버 `MODEL_PRICING`)
"""

import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any

RUN_FINISHED = "agent run finished"
FIVE_WHY_VERIFIED = "five why verified"
CAPA_REJECTED = "capa draft rejected"
CHAT_CHECK_PREFIX = "챗봇"
FAILED_STATUSES = {"error", "cancelled"}

type Check = tuple[str, bool, str]


# ── 서버 로그 ──────────────────────────────────────────────────────────────


def _parse_ts(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def read_log(
    path: Path, since: datetime | None = None, until: datetime | None = None
) -> list[dict[str, Any]]:
    """`LOG_FORMAT=json` 서버 로그에서 [since, until] 동안의 줄. JSON이 아닌 줄은 건너뛴다."""
    records = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = _parse_ts(record.get("ts"))
        if since is not None and (ts is None or ts < since):
            continue
        if until is not None and ts is not None and ts > until:
            continue
        records.append(record)
    return records


def _sum_or_none(values: Iterable[float | None]) -> float | None:
    """하나라도 None이면 None (단가 없는 모델이 섞인 비용은 비교할 수 없다)."""
    total = 0.0
    for value in values:
        if value is None:
            return None
        total += value
    return round(total, 9)


def _rate(part: float, whole: float) -> float | None:
    return round(part / whole, 4) if whole else None


def agent_metrics(records: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """에이전트별 실행 합계 (`agent run finished`)."""
    runs: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        if record.get("msg") == RUN_FINISHED:
            runs.setdefault(str(record.get("agent_id") or "-"), []).append(record)

    result: dict[str, dict[str, Any]] = {}
    for agent_id, items in sorted(runs.items()):
        tasks: dict[str, dict[str, float]] = {}
        for item in items:
            for task, stats in (item.get("tasks") or {}).items():
                merged = tasks.setdefault(
                    task, {"calls": 0, "duration_ms": 0.0, "input_tokens": 0, "output_tokens": 0}
                )
                for key in merged:
                    merged[key] += stats.get(key, 0)
        tool_calls = sum(i.get("tool_calls", 0) for i in items)
        tool_errors = sum(i.get("tool_errors", 0) for i in items)
        durations = [i.get("duration_ms", 0.0) for i in items]
        result[agent_id] = {
            "runs": len(items),
            "failed_runs": sum(i.get("status") in FAILED_STATUSES for i in items),
            "duration_ms_total": round(sum(durations), 1),
            "duration_ms_median": round(median(durations), 1),
            "llm_calls": sum(i.get("llm_calls", 0) for i in items),
            "input_tokens": sum(i.get("input_tokens", 0) for i in items),
            "output_tokens": sum(i.get("output_tokens", 0) for i in items),
            "cost_usd": _sum_or_none(i.get("cost_usd") for i in items),
            "tool_calls": tool_calls,
            "tool_errors": tool_errors,
            "tool_error_rate": _rate(tool_errors, tool_calls),
            "structured_errors": sum(
                sum((i.get("structured_errors") or {}).values()) for i in items
            ),
            "models": sorted(
                {m for i in items for m in str(i.get("models") or "").split(",") if m}
            ),
            "tasks": {
                t: {**s, "duration_ms": round(s["duration_ms"], 1)}
                for t, s in sorted(tasks.items())
            },
        }
    return result


def rca_evidence(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """RCA 근거 인정률: LLM이 데이터·문서 근거로 인용한 것 중 실제 성공한 툴 호출을 가리킨 비율."""
    totals = {"hypotheses": 0, "cited": 0, "accepted": 0, "downgraded": 0, "confirmed_whys": 0}
    for record in records:
        if record.get("msg") == FIVE_WHY_VERIFIED:
            totals["hypotheses"] += 1
            for key in ("cited", "accepted", "downgraded", "confirmed_whys"):
                totals[key] += record.get(key, 0)
    return {**totals, "acceptance_rate": _rate(totals["accepted"], totals["cited"])}


def capa_rejections(records: Iterable[dict[str, Any]]) -> int:
    return sum(record.get("msg") == CAPA_REJECTED for record in records)


# ── 시나리오 결과 ─────────────────────────────────────────────────────────


def p95(values: Sequence[float]) -> float | None:
    """`chat_scenario.summary`와 같은 방식 (정렬 후 95% 위치)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]


def chat_metrics(rows: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """챗봇 질문 행(`chat_scenario.ask_stage`) → 정답률·TTFT·완료 P95. 묻지 않았으면 None."""
    attempts = [a for r in rows for a in r["attempts"]]
    if not attempts:
        return None
    return {
        "attempts": len(attempts),
        "pass_rate": _rate(sum(not a["wrong"] for a in attempts), len(attempts)),
        "ttft_p95_sec": p95([a["ttft_sec"] for a in attempts if a["ttft_sec"] is not None]),
        "total_p95_sec": p95([a["total_sec"] for a in attempts]),
    }


def scenario_quality(checks: Sequence[Check]) -> dict[str, Any]:
    """RCA·CAPA·알림 검사 (챗봇 질문 검사는 `chat_metrics`에서 따로)."""
    own = [(name, ok) for name, ok, _ in checks if not name.startswith(CHAT_CHECK_PREFIX)]
    return {
        "passed": sum(ok for _, ok in own),
        "total": len(own),
        "failed": [name for name, ok in own if not ok],
    }


def build(
    label: str,
    records: Sequence[dict[str, Any]],
    checks: Sequence[Check],
    chat_rows: Sequence[dict[str, Any]],
    rca_duration_sec: float | None,
) -> dict[str, Any]:
    """실행 1회의 metrics.json."""
    agents = agent_metrics(records)
    tool_calls = sum(a["tool_calls"] for a in agents.values())
    tool_errors = sum(a["tool_errors"] for a in agents.values())
    return {
        "label": label,
        "agents": agents,
        "rca_duration_sec": rca_duration_sec,
        "rca_evidence": rca_evidence(records),
        "capa_rejected": capa_rejections(records),
        "chat": chat_metrics(chat_rows),
        "scenario": scenario_quality(checks),
        "totals": {
            "cost_usd": _sum_or_none(a["cost_usd"] for a in agents.values()) if agents else None,
            "tool_calls": tool_calls,
            "tool_errors": tool_errors,
            "tool_error_rate": _rate(tool_errors, tool_calls),
            "structured_errors": sum(a["structured_errors"] for a in agents.values()),
        },
    }


def format_summary(metrics: dict[str, Any]) -> list[str]:
    lines = [f"모델 지표 [{metrics['label']}]"]
    for agent_id, a in metrics["agents"].items():
        cost = "-" if a["cost_usd"] is None else f"${a['cost_usd']:.4f}"
        lines.append(
            f"  {agent_id:5} 실행 {a['runs']}회 (실패 {a['failed_runs']}), "
            f"중앙값 {a['duration_ms_median'] / 1000:.1f}초, 토큰 {a['input_tokens']}/"
            f"{a['output_tokens']}, 비용 {cost}, 툴 오류 {a['tool_errors']}/{a['tool_calls']}, "
            f"구조화 실패 {a['structured_errors']}, 모델 {','.join(a['models']) or '-'}"
        )
        for task, s in a["tasks"].items():
            lines.append(
                f"        {task:26} 호출 {s['calls']:3}, {s['duration_ms'] / 1000:6.1f}초, "
                f"토큰 {s['input_tokens']}/{s['output_tokens']}"
            )
    evidence = metrics["rca_evidence"]
    lines.append(
        f"  RCA 근거 인정률 {evidence['acceptance_rate']} "
        f"({evidence['accepted']}/{evidence['cited']}, 내림 {evidence['downgraded']})"
        f", CAPA 초안 거부 {metrics['capa_rejected']}건"
    )
    if chat := metrics["chat"]:
        lines.append(
            f"  챗봇 정답률 {chat['pass_rate']}, TTFT P95 {chat['ttft_p95_sec']}초, "
            f"완료 P95 {chat['total_p95_sec']}초"
        )
    totals = metrics["totals"]
    lines.append(f"  합계 비용 {totals['cost_usd']}, 툴 오류율 {totals['tool_error_rate']}")
    return lines


# ── 조합 비교 ─────────────────────────────────────────────────────────────

SUMMARY_METRICS: dict[str, str] = {
    "scenario_pass": "시나리오 검사 PASS (모든 회차)",
    "chat_pass_rate": "챗봇 정답률",
    "tool_error_rate": "툴 오류율",
    "rca_acceptance_rate": "RCA 근거 인정률",
    "capa_rejected": "CAPA 초안 거부 (건)",
    "structured_errors": "구조화 출력 실패 (건)",
    "rca_duration_sec": "RCA 실행 시간 (초)",
    "chat_ttft_p95_sec": "챗봇 TTFT P95 (초)",
    "chat_total_p95_sec": "챗봇 완료 P95 (초)",
    "cost_usd": "실행당 추정 비용 (USD)",
}


def _median(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(median(present), 4) if present else None


def summarize(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """같은 조합(label)의 여러 회차 → 비교 값. 수치는 중앙값, PASS는 모든 회차."""
    chats = [r["chat"] for r in runs if r.get("chat")]
    return {
        "runs": len(runs),
        "scenario_pass": all(
            r["scenario"]["total"] and r["scenario"]["passed"] == r["scenario"]["total"]
            for r in runs
        ),
        "chat_pass_rate": _median(c["pass_rate"] for c in chats),
        "tool_error_rate": _median(r["totals"]["tool_error_rate"] for r in runs),
        "rca_acceptance_rate": _median(r["rca_evidence"]["acceptance_rate"] for r in runs),
        "capa_rejected": _median(r["capa_rejected"] for r in runs),
        "structured_errors": _median(r["totals"]["structured_errors"] for r in runs),
        "rca_duration_sec": _median(r["rca_duration_sec"] for r in runs),
        "chat_ttft_p95_sec": _median(c["ttft_p95_sec"] for c in chats),
        "chat_total_p95_sec": _median(c["total_p95_sec"] for c in chats),
        "cost_usd": _median(r["totals"]["cost_usd"] for r in runs),
    }


def _compare(
    name: str, base: float | None, other: float | None, *, higher_is_better: bool, strict=False
) -> tuple[str, str, str]:
    """(기준, 판정, 설명). 판정은 PASS·FAIL·N/A (기준이나 대상 값이 없음)."""
    if base is None or other is None:
        return name, "N/A", f"기준 {base}, 대상 {other}"
    if higher_is_better:
        ok = other > base if strict else other >= base
    else:
        ok = other < base if strict else other <= base
    sign = ">" if higher_is_better else "<"
    rule = f"{sign}{'' if strict else '='} 기준"
    return name, "PASS" if ok else "FAIL", f"{other} ({rule} {base})"


def judge(base: dict[str, Any], other: dict[str, Any]) -> list[tuple[str, str, str]]:
    """이슈 #71 완료 조건 — 기준 조합(base) 대비 후보 조합(other)."""
    results = [
        ("품질: 시나리오 검사 모든 회차 PASS", "PASS" if other["scenario_pass"] else "FAIL", ""),
        _compare(
            "품질: 챗봇 정답률",
            base["chat_pass_rate"],
            other["chat_pass_rate"],
            higher_is_better=True,
        ),
        _compare(
            "도구 정확도: 툴 오류율",
            base["tool_error_rate"],
            other["tool_error_rate"],
            higher_is_better=False,
        ),
        _compare(
            "도구 정확도: CAPA 초안 거부",
            base["capa_rejected"],
            other["capa_rejected"],
            higher_is_better=False,
        ),
        _compare(
            "도구 정확도: RCA 근거 인정률",
            base["rca_acceptance_rate"],
            other["rca_acceptance_rate"],
            higher_is_better=True,
        ),
        _compare(
            "속도: 챗봇 TTFT P95",
            base["chat_ttft_p95_sec"],
            other["chat_ttft_p95_sec"],
            higher_is_better=False,
        ),
        _compare(
            "속도: RCA 실행 시간",
            base["rca_duration_sec"],
            other["rca_duration_sec"],
            higher_is_better=False,
        ),
        _compare(
            "비용: 실행당 추정 비용",
            base["cost_usd"],
            other["cost_usd"],
            higher_is_better=False,
            strict=True,
        ),
    ]
    return results


def comparison_table(groups: dict[str, dict[str, Any]], base_label: str) -> list[str]:
    """markdown 표: 지표 × 조합 (기준 대비 변화율)."""
    labels = [base_label, *(label for label in groups if label != base_label)]
    lines = [
        "| 지표 | " + " | ".join(f"{label} ({groups[label]['runs']}회)" for label in labels) + " |",
        "|---|" + "---|" * len(labels),
    ]
    base = groups[base_label]
    for key, title in SUMMARY_METRICS.items():
        cells = []
        for label in labels:
            value = groups[label][key]
            cell = "-" if value is None else str(value)
            ref = base[key]
            if (
                label != base_label
                and isinstance(value, int | float)
                and not isinstance(value, bool)
                and isinstance(ref, int | float)
                and ref
            ):
                cell += f" ({(value - ref) / ref:+.0%})"
            cells.append(cell)
        lines.append(f"| {title} | " + " | ".join(cells) + " |")
    return lines
