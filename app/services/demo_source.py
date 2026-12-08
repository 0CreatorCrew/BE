"""시연 배치 원본 읽기. 순수 계산 (DB 없음).

- 배치 기록(제조지시·공정 단계·타정 요약 등):
  `data/powder_trace/02_insert_851.sql`·`03_insert_852.sql` (SQL 그대로 실행)
- 타정 기록·IPC: `data/csv/13_powder_trace.csv`.
  1단계(`data/dump.sql`)가 같은 CSV를 SQL로 바꾸는 규칙과 같다 (`tests/db/test_demo.py`가 대조한다).
"""

import csv
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[2] / "data"
TRACE_FILE = DATA / "csv" / "13_powder_trace.csv"
BATCH_SQL = {
    "851": DATA / "powder_trace" / "02_insert_851.sql",
    "852": DATA / "powder_trace" / "03_insert_852.sql",
}
"""시연 배치 → 배치 기록 SQL (API 요청 때 실행)."""

type Row = dict[str, str | None]

LOG_COLUMNS = {
    "tbl_speed": "tbl_speed",
    "fom": "fom",
    "main_comp": "main_comp",
    "pre_comp": "pre_comp",
    "tbl_fill": "tbl_fill",
    "main_cyl_height": "cyl_main",
    "pre_cyl_height": "cyl_pre",
    "stiffness": "stiffness",
    "ejection": "ejection",
    "srel": "SREL",
}
"""br_tableting_log 열 → CSV 열."""

CHIPPED_ITEM = "powder_interval_chipped"
ROOM_ITEMS = {
    "powder_room_temp": "temp_c",
    "powder_room_rh": "rh_pct",
    "powder_outdoor_rh": "outdoor_rh_pct",
}
"""작업실 환경 IPC 항목 → CSV 열."""

NUMERIC_COLUMNS = frozenset(
    {
        "sample_seq",
        "chipping_reject_qty_interval",
        "open_min",
        "feed_moisture_pct",
        "trial_chipped",
        "trial_examined",
        "approved_yield_lower_pct",
    }
)
"""IPC 상세(JSON)에 문자열이 아니라 숫자로 남기는 열."""


@dataclass(frozen=True)
class DemoTrace:
    """배치 하나의 타정 원본."""

    first_at: datetime
    last_at: datetime
    batch_size: int
    chipped: int
    good_qty: int
    logs: list[dict[str, Any]]
    """br_tableting_log 값 (제조 ID·공정·설비 제외)."""
    ipc: list[dict[str, Any]]
    """br_ipc_result 값. 항목은 `item_code`로 적는다."""

    @property
    def yield_pct(self) -> Decimal:
        return (Decimal(100) * self.good_qty / self.batch_size).quantize(
            Decimal("0.001"), ROUND_HALF_UP
        )

    def chipped_between(self, start: datetime, end: datetime) -> int:
        """그 사이에 관측한 깨짐 수량."""
        return sum(
            int(r["measured_value"])
            for r in self.ipc
            if r["item_code"] == CHIPPED_ITEM and start <= r["tested_at"] <= end
        )


def read_batch_sql(batch_no: str) -> list[str]:
    """배치 기록 SQL을 문장 단위로. 파일은 `;`로 끝나는 INSERT만 담는다."""
    text = BATCH_SQL[batch_no].read_text(encoding="utf-8")
    body = "\n".join(line for line in text.splitlines() if not line.startswith("--"))
    return [s.strip().rstrip(";") for s in body.split(";\n") if s.strip()]


def read_trace(batch_no: str, *, with_trial: bool, path: Path = TRACE_FILE) -> DemoTrace:
    """`with_trial`: 개방·밀폐 비교시험(제조지시가 없는 시험 행)을 이 배치의 IPC로 넣는다."""
    samples: list[Row] = []
    containers: list[Row] = []
    trials: list[Row] = []
    production: Row | None = None
    for row in _rows(path):
        kind = row["record_type"]
        if kind == "trial":
            trials.append(row)
        elif row["batch"] != batch_no:
            continue
        elif kind == "tableting":
            samples.append(row)
        elif kind == "container_feed":
            containers.append(row)
        elif kind == "production":
            production = row
    if production is None or not samples:
        raise ValueError(f"no demo trace for batch {batch_no}")

    samples.sort(key=lambda r: int(r["sample_seq"] or 0))
    logs = [_log(row) for row in samples]
    produced, waste = logs[-1]["produced"], logs[-1]["waste"]
    chipped = sum(int(row["chipping_reject_qty_interval"] or 0) for row in samples)
    ipc = [*_chipped_ipc(samples), *_container_ipc(containers), *_room_ipc(samples)]
    if with_trial:
        ipc += _trial_ipc([t for t in trials if (t["code"], t["campaign"]) == _product(production)])
    return DemoTrace(
        first_at=min(r["observed_at"] for r in logs),
        last_at=max(r["observed_at"] for r in logs),
        batch_size=produced + waste,
        chipped=chipped,
        good_qty=produced - chipped,
        logs=logs,
        ipc=ipc,
    )


def _rows(path: Path) -> Iterator[Row]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file, delimiter=";"):
            yield {k: None if v == "N/A" else v for k, v in row.items()}


def _product(row: Row) -> tuple[str | None, str | None]:
    return row["code"], row["campaign"]


def _at(value: str | None) -> datetime:
    return datetime.strptime(value or "", "%d%m%Y %H:%M")


def _number(value: str | None) -> Decimal | None:
    return None if value in (None, "", "NULL") else Decimal(value)


def _detail(row: Row, columns: list[str]) -> str:
    """IPC 상세. PostgreSQL `jsonb::text`와 같은 모양(키는 길이 → 글자 순, 숫자는 원문 그대로)."""
    parts = []
    for name in sorted(columns, key=lambda c: (len(c.encode()), c.encode())):
        value = row[name]
        if value is None or name not in NUMERIC_COLUMNS:
            value = json.dumps(value, ensure_ascii=False)
        parts.append(f'"{name}": {value}')
    return "{" + ", ".join(parts) + "}"


def _log(row: Row) -> dict[str, Any]:
    return {
        "sample_seq": int(row["sample_seq"] or 0),
        "observed_at": _at(row["timestamp"]),
        "observed_at_precision": "minute",
        "produced": int(row["produced"] or 0),
        "waste": int(row["waste"] or 0),
        **{column: _number(row[source]) for column, source in LOG_COLUMNS.items()},
    }


def _ipc(
    item_code: str, test_seq: int, value: Decimal, tested_at: datetime, detail: str
) -> dict[str, Any]:
    return {
        "item_code": item_code,
        "test_seq": test_seq,
        "measured_value": value,
        "tested_at": tested_at,
        "result_text": detail,
    }


SAMPLE_DETAIL = [
    "temp_c",
    "rh_pct",
    "outdoor_rh_pct",
    "initial_moisture_pct",
    "feed_moisture_pct",
]


def _chipped_ipc(samples: list[Row]) -> Iterator[dict[str, Any]]:
    """구간별 깨짐 수량 (관측마다 1건)."""
    for row in samples:
        yield _ipc(
            CHIPPED_ITEM,
            int(row["sample_seq"] or 0),
            Decimal(row["chipping_reject_qty_interval"] or 0),
            _at(row["timestamp"]),
            _detail(row, SAMPLE_DETAIL),
        )


def _container_ipc(containers: list[Row]) -> Iterator[dict[str, Any]]:
    """용기별 투입 수분 (측정 시각 순)."""
    ordered = sorted(
        containers, key=lambda r: (_at(r["moisture_sample_at"]), r["container_id"] or "")
    )
    for seq, row in enumerate(ordered, start=1):
        yield _ipc(
            "powder_container_moisture",
            seq,
            Decimal(row["feed_moisture_pct"] or 0),
            _at(row["moisture_sample_at"]),
            _detail(row, [c for c in row if c != "timestamp"]),
        )


def _room_ipc(samples: list[Row]) -> Iterator[dict[str, Any]]:
    """작업실 온·습도, 외기 습도 (같은 분의 첫 관측 하나)."""
    first_of_minute: dict[datetime, Row] = {}
    for row in samples:
        first_of_minute.setdefault(_at(row["timestamp"]), row)
    for item_code, column in ROOM_ITEMS.items():
        seq = 0
        for at, row in sorted(first_of_minute.items()):
            value = _number(row[column])
            if value is not None:
                seq += 1
                yield _ipc(item_code, seq, value, at, _detail(row, SAMPLE_DETAIL))


def _trial_ipc(trials: list[Row]) -> Iterator[dict[str, Any]]:
    """개방·밀폐 비교시험."""
    for row in trials:
        chipped, examined = _number(row["trial_chipped"]), _number(row["trial_examined"])
        rate = None
        if chipped is not None and examined:
            rate = round(100 * chipped / examined, 3)
        detail = _detail(
            {**row, "trial_batch": row["batch"]},
            ["comparison_id", "handling", "open_min", "trial_batch"],
        )
        for metric, value in (
            ("moisture", _number(row["feed_moisture_pct"])),
            ("peak_ejection", _number(row["trial_peak_ejection_n"])),
            ("chipped", chipped),
            ("examined", examined),
            ("chip_rate", rate),
        ):
            if value is not None:
                code = f"powder_trial_{row['handling']}_{metric}"
                yield _ipc(code, 1, value, _at(row["timestamp"]), detail)
