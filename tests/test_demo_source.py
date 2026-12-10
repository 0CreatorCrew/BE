"""시연 trace의 일시 이동 (DB 불필요)."""

import json
from datetime import datetime, timedelta

from app.services.demo_source import (
    DATE_COLUMNS,
    DATE_FORMAT,
    TRIAL_PREFIX,
    _at,
    read_trace,
    shift_trace,
)

END_AT = datetime(2026, 12, 11, 15, 7)


def test_shift_trace_moves_every_time_to_end_at() -> None:
    trace = read_trace("851", with_trial=True)
    original = [row["result_text"] for row in trace.ipc]
    moved = shift_trace(trace, END_AT)
    delta = END_AT - trace.last_at

    assert moved.last_at == END_AT
    assert moved.first_at == trace.first_at + delta
    # 값과 간격은 그대로
    assert (moved.yield_pct, moved.setup, moved.batch_size) == (
        trace.yield_pct,
        trace.setup,
        trace.batch_size,
    )
    assert [qty for _, qty in moved.rejected_samples] == [qty for _, qty in trace.rejected_samples]
    assert [log["observed_at"] for log in moved.logs] == [
        log["observed_at"] + delta for log in trace.logs
    ]
    assert max(log["observed_at"] for log in moved.logs) == END_AT
    # 원래 trace는 바뀌지 않는다
    assert trace.last_at != END_AT and [row["result_text"] for row in trace.ipc] == original


def test_shift_trace_keeps_ipc_detail_in_step() -> None:
    trace = read_trace("851", with_trial=True)
    moved = shift_trace(trace, END_AT)
    delta = END_AT - trace.last_at
    trials = 0
    for before, after in zip(trace.ipc, moved.ipc, strict=True):
        assert after["tested_at"] <= END_AT
        by = after["tested_at"] - before["tested_at"]
        if after["item_code"].startswith(TRIAL_PREFIX):
            trials += 1
            # 시험 시각(시:분)은 그대로, 날짜만 적재 시각 이전으로
            assert by % timedelta(days=1) == delta % timedelta(days=1)
            assert END_AT - after["tested_at"] < timedelta(days=1)
        else:
            assert by == delta
        old, new = json.loads(before["result_text"]), json.loads(after["result_text"])
        assert old.keys() == new.keys()
        for column in old:
            if column in DATE_COLUMNS and old[column]:
                assert _at(new[column]) == _at(old[column]) + by
                assert new[column] == (_at(old[column]) + by).strftime(DATE_FORMAT)
            else:
                assert new[column] == old[column]
    assert trials > 0
