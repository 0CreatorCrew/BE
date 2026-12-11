"""TC-01 (FR-01): 수율 일탈 판정 → 알림 → 5W1H 발생보고서 초안.

    uv run pytest report/test_tc01.py -s

① 배치 30건(정상 28 + 이상 717·851)에서 이상 2건을 모두 감지하고 오탐이 없다.
② API로 851을 등록하면 이탈을 판정해 공정 엔지니어·품질 담당자에게 1건씩 알리고 초안을 만든다.
③ 초안은 5W1H를 모두 채우고, 기록에 없는 원인·현장 확인 사실을 쓰지 않는다.
"""

import re
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient

from app.db import Database
from app.services.demo_source import TRACE_FILE, _at, _rows
from tests.db.test_seed import (
    SeedDb,
    _load_demo,
    _login,
    _ok,
    seed_database,  # noqa: F401 (fixture)
    seed_db,  # noqa: F401 (fixture)
)

pytestmark = pytest.mark.anyio

BATCHES = [str(b) for r in (range(704, 719), range(838, 853)) for b in r]
CLOSED, NEW, BASELINE = "717", "851", "850"
ABNORMAL = {CLOSED, NEW}
LOADED = (NEW, "852")
"""시연 API로 적재하는 배치 (나머지 28건은 dump.sql)."""

TIME = 'YYYY-MM-DD"T"HH24:MI'
NOW = f"SELECT to_char(now() AT TIME ZONE 'Asia/Seoul', '{TIME}')"
ALERTS = (
    "SELECT o.batch_no, p.role, n.notification_type"
    " FROM notification n JOIN manufacturing_order o USING (order_id)"
    " JOIN people p ON p.person_id = n.recipient_id"
    " WHERE n.notification_type IN ('수율 일탈', '수율 이상') ORDER BY 1, 2"
)
INCIDENT_BATCHES = (
    "SELECT o.batch_no FROM incident_report i JOIN manufacturing_order o USING (order_id)"
    " ORDER BY 1"
)

CAUSE_DEFERRED = "원인은 RCA에서 조사한다"
CAUSE = re.compile(
    r"원인|때문|로 인해|탓|기인|추정|가능성|의심|흡습|습도|수분|온도|부형제|마모|실수"
)
FIELD = re.compile(r"현장|육안|작업자|면담|목격|점검")
CLOCK = re.compile(r"\d{2}:\d{2}")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _hash(db: SeedDb) -> dict[str, str]:
    """851·852를 뺀 원천 데이터의 해시."""
    tables = [
        t
        for [t] in db.rows(
            "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public'"
            " AND column_name = 'order_id' AND (table_name LIKE 'br\\_%'"
            " OR table_name IN ('manufacturing_order', 'mo_step', 'batch_record'))"
        )
    ]
    sql = (
        "SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t::text), '')) FROM {} t"
        f" WHERE order_id NOT IN (SELECT order_id FROM manufacturing_order"
        f" WHERE batch_no IN {LOADED})"
    )
    return {t: db.rows(sql.format(t))[0][0] for t in tables}


def _record_facts(db: SeedDb) -> tuple[set[Decimal], set[str]]:
    """초안이 쓸 수 있는 수치·시각. 앱의 초안 코드가 아니라 원본 CSV와 DB 기록에서 직접 구한다."""
    rows = {
        b: [r for r in _rows(TRACE_FILE) if r["batch"] == b and r["record_type"] == "tableting"]
        for b in (BASELINE, NEW)
    }

    def num(row: dict[str, Any], column: str) -> Decimal:
        return Decimal(row[column] or 0)

    def summary(batch: str) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
        last = max(rows[batch], key=lambda r: num(r, "sample_seq"))
        size = num(last, "produced") + num(last, "waste")
        rejected = sum((num(r, "reject_qty_interval") for r in rows[batch]), Decimal(0))
        good = num(last, "produced") - rejected
        return size, good, rejected, good / size * 100, max(num(r, "ejection") for r in rows[batch])

    *_, base_yield, base_ejection = summary(BASELINE)
    size, good, rejected, actual, ejection = summary(NEW)
    over = [_at(r["timestamp"]) for r in rows[NEW] if num(r, "ejection") > base_ejection]
    in_window = sum(
        num(r, "reject_qty_interval")
        for r in rows[NEW]
        if min(over) <= _at(r["timestamp"]) <= max(over)
    )
    [[lower]] = db.rows(
        "SELECT s.yield_lower_limit FROM mo_step s JOIN manufacturing_order o USING (order_id)"
        f" WHERE o.batch_no = '{NEW}' AND s.step_no = 3"
    )
    # 시각은 적재 시각 기준으로 옮긴 값이라 DB에서 읽는다
    [clocks] = db.rows(
        "SELECT to_char(min(observed_at), 'HH24:MI'), to_char(max(observed_at), 'HH24:MI')"
        " FROM br_tableting_log JOIN manufacturing_order o USING (order_id)"
        f" WHERE o.batch_no = '{NEW}' AND ejection > {base_ejection}"
    )
    limit = Decimal(lower)
    numbers = {size, good, rejected, actual, limit, limit - actual, ejection}
    return numbers | {Decimal(BASELINE), base_yield, base_ejection, in_window}, set(clocks)


def _unfounded(text: str, numbers: set[Decimal], clocks: set[str]) -> list[str]:
    """기록에 없는 수치·시각과, 원인이나 현장 확인을 말하는 표현."""
    found = [c for c in CLOCK.findall(text) if c not in clocks]
    for n in NUMBER.findall(CLOCK.sub("", text)):
        if Decimal(n.replace(",", "")) not in numbers:
            found.append(n)
    rest = text.replace(CAUSE_DEFERRED, "")
    return found + CAUSE.findall(rest) + FIELD.findall(rest)


async def test_tc01(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load()
    await _login(client, "pro")

    [[begin]] = seed_db.rows(NOW)
    loaded = await _load_demo(client, NEW)
    [[end]] = seed_db.rows(NOW)
    normal = await _load_demo(client, "852")

    # ① 판정
    cards = {b: (await _ok(client, "GET", f"/batches/{b}/card"))["current"] for b in BATCHES}
    flagged = {b for b, c in cards.items() if c["judgment"] != "범위 내"}
    alerts = seed_db.rows(ALERTS)
    incidents = [b for [b] in seed_db.rows(INCIDENT_BATCHES)]

    # ② 알림·초안
    incident_id = loaded["incident_id"]
    inbox = {}
    for login_id in ("qa", "pro"):
        await _login(client, login_id)
        items = (await _ok(client, "GET", "/notifications"))["items"]
        inbox[login_id] = [
            (i["type_label"], i["target"]["incident_id"])
            for i in items
            if i["target"]["batch_no"] == NEW
        ]
    report = await _ok(client, "GET", f"/incidents/{incident_id}/report")

    # ③ 초안 내용
    sections = report["sections"]
    basic, occurrence = sections["basic"], sections["occurrence"]
    basis, action = sections["yield_basis"], sections["initial_action"]
    [(started, ended, equipment, engineer)] = seed_db.rows(
        f"SELECT to_char(min(l.observed_at), '{TIME}'), to_char(max(l.observed_at), '{TIME}'),"
        " min(e.equipment_name), min(p.person_name)"
        " FROM br_tableting_log l JOIN manufacturing_order o USING (order_id)"
        " JOIN equipment e USING (equipment_id) JOIN people p ON p.person_id = o.engineer_id"
        f" WHERE o.batch_no = '{NEW}'"
    )
    detail = occurrence["occurrence_detail"]
    draft = {
        "What": basic["incident_type"] == "수율 일탈"
        and all(v in detail for v in ("94.002%", "하한 95%", "0.998%p")),
        "When": [basic["occurred_from"][:16], basic["occurred_to"][:16]] == [started, ended]
        and begin <= basic["discovered_at"][:16] <= end,
        "Where": [basic[k] for k in ("product_name", "batch_no", "process_name", "equipment_name")]
        == ["테스트 제품 13", NEW, "타정", equipment],
        "Who": basic["department"] == "타정 공정팀"
        and [p and p["person_name"] for p in (basic["reporter"], action["initial_action_person"])]
        == [engineer, engineer],
        "Why": CAUSE_DEFERRED in sections["quality_impact"]["initial_assessment"],
        "How": basis["judgment"] == "하한 미달"
        and Decimal(basis["yield_lower_limit"]) == 95
        and Decimal(basis["actual_yield_pct"]) == Decimal("94.002")
        and bool(occurrence["field_check_result"]),
    }
    unfilled = [k for k, v in sections.items() if not v["filled"]] + report["missing_fields"]
    texts = [
        detail,
        occurrence["field_check_result"],
        basis["process_boundary"],
        sections["quality_impact"]["initial_assessment"],
        action["initial_action"],
        action["disposition"],
        action["disposition_note"],
    ]
    numbers, clocks = _record_facts(seed_db)
    unfounded = [x for t in texts if t for x in _unfounded(t, numbers, clocks)]
    # 검사 자체가 잡아내는지 (지어낸 원인·현장 확인·수치)
    planted = ("작업실 습도 때문이다.", "현장 점검 결과 이상 없음.", "불량 1,234정", "23:59 발생")
    missed = [t for t in planted if not _unfounded(t, numbers, clocks - {"23:59"})]

    results = {
        "① 이상 2건 감지": (len(cards) == 30 and flagged >= ABNORMAL, f"{sorted(flagged)}"),
        "① 정상 28건 오탐 0": (
            flagged <= ABNORMAL
            and set(incidents) <= ABNORMAL
            and {a[0] for a in alerts} <= ABNORMAL
            and normal["incident_id"] is None
            and not normal["notified"],
            f"{len(flagged - ABNORMAL)}/28",
        ),
        "② 이탈 판정": (loaded["judgment"] == "하한 미달", loaded["judgment"]),
        "② 알림 각 1건": (
            sorted(a for a in alerts if a[0] == NEW)
            == [[NEW, role, "수율 일탈"] for role in ("공정 엔지니어", "품질 담당자")]
            and inbox == {who: [("수율 일탈", incident_id)] for who in ("qa", "pro")},
            f"{inbox}",
        ),
        "② 초안 생성": (
            incidents.count(NEW) == 1 and report["status"] == "발생보고서 확인 중",
            report["status"],
        ),
        "③ 5W1H": (all(draft.values()) and not unfilled, f"{draft} 빈 칸 {unfilled}"),
        "③ 지어낸 내용 없음": (not unfounded and not missed, f"{unfounded} 검사 누락 {missed}"),
    }
    print("\n[TC-01]")
    for name, (ok, note) in results.items():
        print(f"  {'O' if ok else 'X'} {name} {note}")
    assert not [name for name, (ok, _) in results.items() if not ok]
