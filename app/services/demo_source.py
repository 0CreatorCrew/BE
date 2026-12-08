"""시연 배치 원본(`data/csv/13_powder_trace.csv`) 읽기. 순수 계산 (DB 없음).

`data/dump.sql`이 CSV로 배치 기록을 만드는 규칙과 같다 (`tests/db/test_demo.py`가 대조한다).
CSV의 값은 버리지 않는다. 숫자 칸이 없는 열도 IPC 상세(`result_text`)에 행 전체로 남는다.
"""

import csv
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby, pairwise
from pathlib import Path
from typing import Any

TRACE_FILE = Path(__file__).resolve().parents[2] / "data" / "csv" / "13_powder_trace.csv"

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
CONTAINER_ITEMS = {
    "powder_container_moisture": "feed_moisture_pct",
    "powder_container_open": "open_min",
    "powder_container_wait": "wait_min",
}
"""용기별 투입 IPC 항목 → CSV 열."""

MAIN_RUN_SAMPLES = 60
"""이만큼(10분) 이어진 첫 가동 구간부터 본생산이고, 그 전이 셋업이다."""


@dataclass(frozen=True)
class DemoTrace:
    """배치 하나의 타정 원본."""

    source: str
    """원본 파일 (손실·폐기 수량의 출처)."""
    lower_limit: Decimal
    first_at: datetime
    last_at: datetime
    batch_size: int
    chipped: int
    good_qty: int
    waste: int
    startup_waste: int
    """본생산을 시작하기 전까지의 폐기 수량."""
    setup: dict[str, Any]
    """br_tableting_summary의 셋업·정지 값."""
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

    @property
    def weekend_run(self) -> bool:
        """작업 기간에 토·일요일이 걸치는지."""
        return any(d.isoweekday() >= 6 for d in _days(self.first_at.date(), self.last_at.date()))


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
    main = _main_run_start(logs)
    ipc = [
        *_chipped_ipc(samples),
        _ipc("powder_production", 1, None, _at(production["timestamp"]), _detail(production)),
        *_container_ipc([*containers, *samples]),
        *_room_ipc(samples),
    ]
    if with_trial:
        ipc += _trial_ipc([t for t in trials if (t["code"], t["campaign"]) == _product(production)])
    return DemoTrace(
        source=f"data/csv/{path.name}",
        lower_limit=Decimal(production.get("approved_yield_lower_pct") or 0),
        first_at=min(r["observed_at"] for r in logs),
        last_at=max(r["observed_at"] for r in logs),
        batch_size=produced + waste,
        chipped=chipped,
        good_qty=produced - chipped,
        waste=waste,
        startup_waste=max((r["waste"] for r in logs[:main]), default=0),
        setup=_setup(logs, main),
        logs=logs,
        ipc=ipc,
    )


def _rows(path: Path) -> Iterator[Row]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file, delimiter=";"):
            yield {k: None if v == "N/A" else v for k, v in row.items()}


def _product(row: Row) -> tuple[str | None, str | None]:
    return row["code"], row["campaign"]


def _days(start: date, end: date) -> Iterator[date]:
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


def _at(value: str | None) -> datetime:
    return datetime.strptime(value or "", "%d%m%Y %H:%M")


def _number(value: str | None) -> Decimal | None:
    return None if value in (None, "", "NULL") else Decimal(value)


def _detail(row: Row) -> str:
    """IPC 상세 = CSV 행 그대로. PostgreSQL `jsonb::text`와 같은 모양(키는 길이 → 글자 순)."""
    ordered = sorted(row.items(), key=lambda kv: (len(kv[0].encode()), kv[0].encode()))
    return json.dumps(dict(ordered), ensure_ascii=False)


def _main_run_start(logs: list[dict[str, Any]]) -> int:
    """본생산 첫 기록의 위치."""
    start = 0
    for running, group in groupby(logs, key=_is_running):
        size = len(list(group))
        if running and size >= MAIN_RUN_SAMPLES:
            return start
        start += size
    raise ValueError("no main run in demo trace")


def _is_running(log: dict[str, Any]) -> bool:
    return bool(log["tbl_speed"])


def _setup(logs: list[dict[str, Any]], main: int) -> dict[str, Any]:
    """셋업(본생산 전)과 정지. 정지 시간은 멈춘 때부터 다시 돌기 시작한 때까지다."""
    runs = [(k, next(g)) for k, g in groupby(logs, key=_is_running)]  # 구간의 첫 기록
    first = logs[main]["sample_seq"]
    stops = [
        (log["sample_seq"] < first, _minutes(log, following))
        for (running, log), (_, following) in pairwise(runs)
        if not running
    ]
    trial = [log for log in logs[:main] if _is_running(log)]
    foms = [log["fom"] for log in logs[:main] if log["fom"]]
    fills = [log["tbl_fill"] for log in trial]
    return {
        "setup_duration_min": _minutes(logs[0], logs[main]),
        "setup_stop_min": sum(m for in_setup, m in stops if in_setup),
        "production_stop_min": sum(m for in_setup, m in stops if not in_setup),
        "trial_run_count": sum(1 for running, log in runs if running and log["sample_seq"] < first),
        "fom_change": sum(a != b for a, b in pairwise(foms)),
        "srel_startup_mean": _mean([log["srel"] for log in trial]),
        "startup_main_comp_force_mean": _mean([log["main_comp"] for log in trial]),
        "startup_tbl_fill_mean": _mean(fills),
        "startup_tbl_fill_range": _rounded(max(fills) - min(fills)) if fills else None,
    }


def _minutes(start: dict[str, Any], end: dict[str, Any]) -> int:
    return int((end["observed_at"] - start["observed_at"]).total_seconds() // 60)


def _mean(values: list[Decimal]) -> Decimal | None:
    return _rounded(sum(values, Decimal(0)) / len(values)) if values else None


def _rounded(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.0001"), ROUND_HALF_UP)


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
    item_code: str, test_seq: int, value: Decimal | None, tested_at: datetime, detail: str
) -> dict[str, Any]:
    return {
        "item_code": item_code,
        "test_seq": test_seq,
        "measured_value": value,
        "tested_at": tested_at,
        "result_text": detail,
    }


def _chipped_ipc(samples: list[Row]) -> Iterator[dict[str, Any]]:
    """구간별 깨짐 수량 (관측마다 1건). 상세에 CSV 행 전체가 들어간다."""
    for row in samples:
        yield _ipc(
            CHIPPED_ITEM,
            int(row["sample_seq"] or 0),
            Decimal(row["chipping_reject_qty_interval"] or 0),
            _at(row["timestamp"]),
            _detail(row),
        )


def _container_ipc(rows: list[Row]) -> Iterator[dict[str, Any]]:
    """용기별 투입 수분·개방 시간·대기 시간 (측정 시각 순). 용기마다 먼저 나온 행을 쓴다."""
    containers: dict[str | None, Row] = {}
    for row in rows:
        containers.setdefault(row["container_id"], row)
    ordered = sorted(
        containers.values(), key=lambda r: (_at(r["moisture_sample_at"]), r["container_id"] or "")
    )
    for item_code, column in CONTAINER_ITEMS.items():
        for seq, row in enumerate(ordered, start=1):
            at = _at(row["moisture_sample_at"])
            yield _ipc(item_code, seq, _number(row[column]), at, _detail(row))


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
                detail = _detail({c: row[c] for c in ROOM_ITEMS.values()})
                yield _ipc(item_code, seq, value, at, detail)


def _trial_ipc(trials: list[Row]) -> Iterator[dict[str, Any]]:
    """개방·밀폐 비교시험."""
    for row in trials:
        chipped, examined = _number(row["trial_chipped"]), _number(row["trial_examined"])
        rate = None
        if chipped is not None and examined:
            rate = round(100 * chipped / examined, 3)
        for metric, value in (
            ("moisture", _number(row["feed_moisture_pct"])),
            ("peak_ejection", _number(row["trial_peak_ejection_n"])),
            ("chipped", chipped),
            ("examined", examined),
            ("chip_rate", rate),
        ):
            if value is not None:
                code = f"powder_trial_{row['handling']}_{metric}"
                yield _ipc(code, 1, value, _at(row["timestamp"]), _detail(row))
