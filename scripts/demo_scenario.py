"""라이브 시연 851을 발생부터 종결까지 API로 실행하고 결과를 검사한다 (실행 중인 로컬 서버 대상).

    DEMO_PRO_PASSWORD=… DEMO_QA_PASSWORD=… uv run python scripts/demo_scenario.py
    uv run python scripts/demo_scenario.py --base-url http://localhost:8000 --out /tmp/run1

- 공정 엔지니어(pro)·품질 담당자(qa) 세션을 따로 연다 (쿠키 분리, 로그인 전환 없음).
- 순서는 `tests/db/test_demo.py::_close_851`과 같다: 851 삭제·적재 → 발생 승인(RCA) → 발송
  → RCA 승인(CAPA) → CAPA 승인 → 조치 수행(CA·PA 한 번에, 조치 후 배치 852가 없으면 이 호출이 적재)
  → 852로 유효성 평가 → 평가 승인 → CAPA 보고서 승인 → 완료보고서 승인.
  852를 따로 적재하지 않는다 — 조치 수행 → 조치 후 배치 생산 → 유효성 평가 순서를 확인하기 위해서다.
- RCA·CAPA·유효성 평가는 실제 LLM으로 돈다 (수 분). 단계마다 응답을 `--out`에 JSON으로 남기고,
  끝에 프롬프트 목표(유보 문구, 비교시험 값 인용 등)를 PASS/FAIL로 출력한다.
  검사가 실패해도 실행은 멈추지 않는다.
- `--chat`: 단계마다(851 적재 → RCA 끝 → RCA 발송 → CAPA 진행 → 유효성 평가 초안 → 종결) 두 역할의
  챗봇 질문을 `--chat-runs`번씩 묻고 검사에 더한다 (`chat_scenario.py`, 질문 표는 이슈 #54).
  답은 `chat.json`에 남는다.
- `--server-log PATH --label NAME`: 모델 조합 비교(이슈 #71).
  서버를 `LOG_FORMAT=json`으로 띄워 stdout을 PATH에 남기면, 시나리오 동안의 실행 로그에서
  작업별 시간·토큰·추정 비용·툴 오류율·RCA 근거 인정률·CAPA 초안 거부 수를 모아
  `metrics.json`에 남긴다. 조합끼리는 `compare_models.py`로 비교한다.
- 비밀번호는 환경변수로만 받는다. localhost가 아니면 실행하지 않는다 (시연 API가 데이터를 지운다).
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import chat_scenario
import httpx
import model_metrics

API = "/api/v1"
BATCH, AFTER_BATCH = "851", "852"
POLL_SECONDS = 5.0
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

HEDGES = ("확정할 수", "직접 인과는 확인되지", "직접 인과가 확인되지", "확인되지 않았")
"""확인된 원인 고리에 붙으면 안 되는 유보 문구 (RCA `CONFIRMED_CHAIN_RULE`, CAPA `CAUSE_NOTE`)."""
TRIAL_VALUES = ("3.6", "3.1", "228", "153")
"""851 개방/밀폐 대기 비교시험 값 (수분 %, 최대 배출력 N)."""
EVALUATION_ALERT = "조치 수행·유효성 평가 완료"
"""조치 수행 뒤 유효성 평가가 끝나면 두 사람이 받는 알림 (`유효성 평가`의 화면 이름)."""
ENGINEER_ALERTS, QA_ALERTS = 8, 4
"""종결까지 받는 알림 수 (`tests/db/report_seed.ENGINEER_ALERTS`·`QA_ALERTS`)."""


class ScenarioError(RuntimeError):
    pass


class Scenario:
    def __init__(
        self, base_url: str, out: Path, timeouts: dict[str, float], chat_runs: int = 0
    ) -> None:
        self.chat_runs = chat_runs
        self.chat_rows: list[dict[str, Any]] = []
        self.base_url = base_url
        self.out = out
        self.timeouts = timeouts
        self.started = time.monotonic()
        self.timeline: list[dict[str, Any]] = []
        self.saved: dict[str, Any] = {}

    def log(self, who: str, step: str, detail: str = "") -> None:
        elapsed = round(time.monotonic() - self.started, 1)
        self.timeline.append({"elapsed_sec": elapsed, "who": who, "step": step, "detail": detail})
        print(f"[{elapsed:7.1f}s] {who:3} {step}{' — ' + detail if detail else ''}", flush=True)

    def save(self, name: str, body: Any) -> None:
        self.saved[name] = body
        (self.out / f"{name}.json").write_text(
            json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    async def call(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        expect: tuple[int, ...] = (200,),
    ) -> Any:
        response = await client.request(method, f"{API}{path}", json=body)
        if response.status_code not in expect:
            raise ScenarioError(f"{method} {path} → {response.status_code} {response.text[:500]}")
        return response.json() if response.content else None

    async def poll(
        self,
        name: str,
        fetch: Callable[[], Any],
        done: Callable[[Any], bool],
        failed: Callable[[Any], str | None] = lambda _: None,
    ) -> Any:
        deadline = time.monotonic() + self.timeouts[name]
        while True:
            value = await fetch()
            if done(value):
                return value
            if reason := failed(value):
                raise ScenarioError(f"{name} 실패: {reason}")
            if time.monotonic() > deadline:
                raise ScenarioError(f"{name} {self.timeouts[name]:.0f}초 안에 끝나지 않음")
            await asyncio.sleep(POLL_SECONDS)

    async def ask_chat(self, stage: str, pro: httpx.AsyncClient, qa: httpx.AsyncClient) -> None:
        """`--chat`이면 이 단계의 챗봇 질문을 묻는다."""
        if not self.chat_runs:
            return
        rows = await chat_scenario.ask_stage(stage, {"pro": pro, "qa": qa}, self.chat_runs)
        self.chat_rows.extend(rows)
        self.save("chat", self.chat_rows)
        passed = sum(r["passed"] == r["runs"] for r in rows)
        self.log("-", f"챗봇 질문 [{stage}]", f"{passed}/{len(rows)} 문항 통과")

    async def run(self, pro: httpx.AsyncClient, qa: httpx.AsyncClient) -> int:
        # 1. 시연 배치 초기화·적재 (851을 지우면 852도 지워진다)
        await self.call(pro, "DELETE", f"/demo/batches/{BATCH}", expect=(200, 404))
        loaded = await self.call(pro, "POST", f"/demo/batches/{BATCH}", expect=(201,))
        incident_id = loaded["incident_id"]
        self.save("load", loaded)
        self.log("pro", f"{BATCH} 적재", f"사건 {incident_id}, 수율 {loaded['yield_pct']}%")
        await self.ask_chat("loaded", pro, qa)

        # 2. 발생보고서 승인 → RCA
        await self.call(pro, "POST", f"/incidents/{incident_id}/approve", expect=(202,))
        self.log("pro", "발생보고서 승인 → RCA 시작")
        # RCA 보고서는 분석이 끝나 결과를 저장할 때 생긴다 (그 전에는 404)
        rca = await self.poll(
            "rca",
            lambda: self.call(pro, "GET", f"/rca/{incident_id}", expect=(200, 404)),
            lambda r: (r.get("run") or {}).get("status") == "done",
            lambda r: (
                (r.get("run") or {}).get("status")
                if (r.get("run") or {}).get("status") in ("failed", "cancelled")
                else None
            ),
        )
        self.save("rca", rca)
        self.log("pro", "RCA 완료", f"{rca['run'].get('duration_sec')}초")
        await self.ask_chat("rca_done", pro, qa)

        # 3. RCA 보고서 발송 → 4. 품질 담당자 승인 → CAPA Agent
        self.save("rca_report", await self.call(pro, "POST", f"/rca/{incident_id}/report/submit"))
        self.log("pro", "RCA 보고서 발송")
        await self.ask_chat("rca_submitted", pro, qa)
        await self.call(qa, "POST", f"/rca/{incident_id}/report/approve")
        self.log("qa", "RCA 보고서 승인 → CAPA 시작")
        capa = await self.poll(
            "capa",
            lambda: self._capa_report(qa, incident_id),
            lambda r: r is not None and r["sections"]["plan"]["filled"],
        )
        self.save("capa", capa)
        self.log("qa", "CAPA 보고서 초안", f"조치 {len(capa['sections']['plan']['actions'])}건")

        # 5. CAPA 승인 → 6. 조치 수행 (조치 후 배치 852 적재) → 7. 852로 유효성 평가 초안
        await self.call(qa, "POST", f"/capa/{incident_id}/approve")
        self.log("qa", "CAPA 승인 → CAPA 진행 중")
        await self.ask_chat("capa_running", pro, qa)
        # 조치 수행은 사건 단위: CA·PA를 한 번에 완료하고, 852가 없으면 이 호출이 적재한 뒤
        # 유효성 평가를 시작한다 (852를 따로 적재하지 않는다)
        done = await self.call(pro, "POST", f"/demo/capa/{incident_id}/actions")
        self.save("actions_performed", done)
        self.log(
            "pro",
            "조치 수행 (CA·PA)",
            f"{', '.join(done['actions'])}, 평가 시작={done['evaluation_started']}",
        )
        if after := done.get("loaded_batch"):
            self.log(
                "pro",
                f"{after['batch_no']} 적재 (조치 후 배치)",
                f"수율 {after['yield_pct']}%, {after['judgment']}",
            )
        effectiveness = await self.poll(
            "evaluation",
            lambda: self.call(qa, "GET", f"/capa/{incident_id}/effectiveness"),
            lambda r: not r["capa_running"] and r["missing_fields"] == ["review_opinion"],
        )
        self.save("effectiveness_draft", effectiveness)
        self.log("qa", "유효성 평가 초안", str(effectiveness["review"]["overall_judgment"]))
        await self.ask_chat("evaluated", pro, qa)

        # 8. 유효성 평가 승인 → CAPA 보고서 승인 → 완료보고서 종결
        capa_path = f"/capa/{incident_id}"
        opinion = {"review_opinion": "조치 후 배치 수율이 하한 이상으로 회복되어 유효로 판단함."}
        await self.call(qa, "PATCH", f"{capa_path}/effectiveness", opinion)
        self.save(
            "effectiveness", await self.call(qa, "POST", f"{capa_path}/effectiveness/approve")
        )
        self.log("qa", "유효성 평가 승인 → 완료보고서 작성 중")
        self.save("capa_final", await self.call(qa, "POST", f"{capa_path}/report/approve"))
        self.log("qa", "CAPA 보고서 승인")
        completion = f"/completion/{incident_id}"
        fields = {"final_disposition": "출하 승인", "qa_review_comment": "CAPA 유효, 사건 종결"}
        await self.call(qa, "PATCH", completion, fields)
        closed = await self.call(qa, "POST", f"{completion}/approve")
        self.save("completion", closed)
        self.log("qa", "완료보고서 승인", closed["status"])
        await self.ask_chat("closed", pro, qa)

        for who, client in (("pro", pro), ("qa", qa)):
            items = (await self.call(client, "GET", "/notifications?limit=100"))["items"]
            mine = [n for n in items if n["target"]["incident_id"] == incident_id]
            self.save(f"notifications_{who}", mine)
        return incident_id

    async def _capa_report(self, qa: httpx.AsyncClient, incident_id: int) -> Any:
        """CAPA 보고서는 CAPA Agent가 계획을 확정할 때 생긴다 (그 전에는 404 → None)."""
        response = await qa.get(f"{API}/capa/{incident_id}")
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ScenarioError(f"GET /capa/{incident_id} → {response.status_code}")
        return response.json()


# ── 검사 (응답 JSON만 본다) ─────────────────────────────────────────────


def _hedges(text: str) -> list[str]:
    return [h for h in HEDGES if h in text]


def checks(saved: dict[str, Any]) -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))

    rca = saved.get("rca")
    if rca:
        r1 = next((c for c in rca["cause_candidates"] if c["label"] == "R1"), None)
        hyps = {h["code"]: h for h in rca["hypotheses"]}
        codes = r1["hypothesis_codes"] if r1 else []
        cats = sorted({hyps[c]["category_6m"] for c in codes if c in hyps})
        add("RCA R1이 자재·방법(흡습) 원인", bool({"자재", "방법"} & set(cats)), f"R1 6M={cats}")
        text = " ".join([r1["subtitle"] if r1 else ""] + [hyps[c]["rationale"] for c in codes])
        found = _hedges(text)
        add("RCA R1 서술·채택 이유에 유보 문구 없음", not found, f"발견={found}")
        trial = [
            f"{f['hypothesis_code']}-Why{s['seq']}({s['confirmation']})"
            for f in rca["five_whys"]
            for s in f["steps"]
            if any(
                v.startswith("ipc_powder_trial_")
                for e in s.get("evidence", [])
                for v in e.get("variables") or []
            )
        ]
        add("RCA 5 Why가 비교시험 값 조회", bool(trial), ", ".join(trial) or "없음")

    capa = saved.get("capa")
    if capa:
        actions = {a["action_type"]: a for a in capa["sections"]["plan"]["actions"]}
        for action_type, a in actions.items():
            text = " ".join(a[k] for k in ("risk_desc", "action_desc", "scope"))
            add(f"CAPA {action_type} 유보 문구 없음", not _hedges(text), f"{_hedges(text)}")
            cited = [v for v in TRIAL_VALUES if v in text]
            add(f"CAPA {action_type} 비교시험 값 인용", len(cited) >= 2, f"인용={cited}")
            flags = [w for w in ("Agent 제안 수치", "치핑") if w in text]
            add(f"CAPA {action_type} 제안 수치·치핑 없음", not flags, f"{flags}")
        ca, pa = actions.get("시정조치"), actions.get("예방조치")
        add("CA ①②③ 현장 단계", bool(ca and "③" in ca["action_desc"]), "")
        add("PA 개방 3분 이내", bool(pa and "3분" in pa["action_desc"]), "")

    draft = saved.get("effectiveness_draft")
    if draft:
        after = [p["batch_no"] for p in draft["yield_chart"] if p["phase"] == "조치 후"]
        judgment = draft["review"]["overall_judgment"]
        # 종합 판정(OverallJudgment)은 '효과적'이다 (조치별 판정 '유효'와 다른 값)
        add("유효성 종합 판정 '효과적', 조치 후 852", judgment == "효과적" and after == ["852"],
            f"판정={judgment}, 조치 후={after}")  # fmt: skip

    closed = saved.get("completion")
    if closed:
        add("사건 종결", closed["status"] == "완료", closed["status"])
    performed = saved.get("actions_performed")
    if performed:
        codes = sorted(a[:2] for a in performed["actions"])
        add("조치 수행 한 번에 CA·PA 완료 + 평가 시작",
            codes == ["CA", "PA"] and performed["evaluation_started"],
            f"{performed['actions']}, 평가 시작={performed['evaluation_started']}")  # fmt: skip
        after = performed.get("loaded_batch") or {}
        add(f"조치 수행이 조치 후 배치 {AFTER_BATCH} 적재 (하한 이상)",
            after.get("batch_no") == AFTER_BATCH
            and float(after["yield_pct"]) >= float(after["yield_lower_limit"]),
            f"적재={after.get('batch_no')}, 수율={after.get('yield_pct')}, "
            f"판정={after.get('judgment')}")  # fmt: skip
    for who in ("pro", "qa"):
        items = saved.get(f"notifications_{who}")
        if items is not None:
            alerts = [n for n in items if n["type_label"] == EVALUATION_ALERT]
            add(f"{who} '{EVALUATION_ALERT}' 알림 1건", len(alerts) == 1,
                alerts[0]["summary"] if alerts else "없음")  # fmt: skip
    for who, expected in (("pro", ENGINEER_ALERTS), ("qa", QA_ALERTS)):
        items = saved.get(f"notifications_{who}")
        if items is not None:
            labels = [n["type_label"] for n in reversed(items)]
            add(f"{who} 알림 {expected}건", len(items) == expected, " → ".join(labels))
    return results


async def _login(client: httpx.AsyncClient, login_id: str, password: str) -> None:
    response = await client.post(
        f"{API}/auth/login", json={"login_id": login_id, "password": password}
    )
    if response.status_code != 204:
        raise ScenarioError(f"{login_id} 로그인 실패 ({response.status_code})")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--out", type=Path, default=None, help="기본: scripts/out/<시각>")
    parser.add_argument("--pro-id", default="pro")
    parser.add_argument("--qa-id", default="qa")
    parser.add_argument("--rca-timeout", type=float, default=600)
    parser.add_argument("--capa-timeout", type=float, default=600)
    parser.add_argument("--eval-timeout", type=float, default=300)
    parser.add_argument("--chat", action="store_true", help="단계별 챗봇 질문 평가")
    parser.add_argument("--chat-runs", type=int, default=3, help="질문마다 반복 횟수")
    parser.add_argument(
        "--server-log", type=Path, default=None, help="서버 JSON 로그 파일 (모델 지표 수집)"
    )
    parser.add_argument("--label", default="default", help="모델 조합 이름 (metrics.json)")
    args = parser.parse_args()

    if urlparse(args.base_url).hostname not in LOCAL_HOSTS:
        print("로컬 서버에서만 실행한다 (시연 API가 데이터를 지운다).", file=sys.stderr)
        return 2
    passwords = os.environ.get("DEMO_PRO_PASSWORD"), os.environ.get("DEMO_QA_PASSWORD")
    if not all(passwords):
        print("DEMO_PRO_PASSWORD·DEMO_QA_PASSWORD 환경변수가 필요하다.", file=sys.stderr)
        return 2

    out = args.out or Path(__file__).parent / "out" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    timeouts = {"rca": args.rca_timeout, "capa": args.capa_timeout, "evaluation": args.eval_timeout}
    scenario = Scenario(args.base_url, out, timeouts, args.chat_runs if args.chat else 0)

    status = 0
    started_at = datetime.now(UTC) - timedelta(seconds=1)
    async with (
        httpx.AsyncClient(base_url=args.base_url, timeout=120) as pro,
        httpx.AsyncClient(base_url=args.base_url, timeout=120) as qa,
    ):
        try:
            await _login(pro, args.pro_id, passwords[0])
            await _login(qa, args.qa_id, passwords[1])
            incident_id = await scenario.run(pro, qa)
            scenario.log("-", "종결", f"사건 {incident_id}")
        except (ScenarioError, httpx.HTTPError) as exc:
            scenario.log("-", "중단", str(exc))
            status = 1
    scenario.save("timeline", scenario.timeline)

    results = checks(scenario.saved) + chat_scenario.summary(scenario.chat_rows)
    scenario.save("checks", [{"check": n, "pass": ok, "detail": d} for n, ok, d in results])
    print("\n검사 결과")
    for name, ok, detail in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}{'  (' + detail + ')' if detail else ''}")
    if args.server_log:
        records = model_metrics.read_log(args.server_log, since=started_at, until=datetime.now(UTC))
        rca_run = (scenario.saved.get("rca") or {}).get("run") or {}
        metrics = model_metrics.build(
            args.label, records, results, scenario.chat_rows, rca_run.get("duration_sec")
        )
        scenario.save("metrics", metrics)
        print("\n" + "\n".join(model_metrics.format_summary(metrics)))
    print(f"\n산출물: {out}")
    return status or (0 if all(ok for _, ok, _ in results) else 3)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
