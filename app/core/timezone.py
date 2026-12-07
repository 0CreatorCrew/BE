"""서비스 시간대 (KST).

DB 열은 시간대 없는 `TIMESTAMP`다. 공장 기록도, 서버가 찍는 시각(DB 연결의 세션 시간대,
`app/db/session.py`)도 모두 KST 벽시계 값으로 저장한다.
"""

from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")
"""한국은 서머타임이 없어 고정 오프셋을 쓴다 (컨테이너 이미지의 tzdata에 기대지 않는다)."""
KST_NAME = "Asia/Seoul"
"""PostgreSQL 세션 시간대 이름."""


def to_kst(value: datetime) -> datetime:
    """시간대가 붙은 KST. 시간대가 없으면 KST 값으로 본다."""
    return value.replace(tzinfo=KST) if value.tzinfo is None else value.astimezone(KST)


def to_naive_kst(value: datetime) -> datetime:
    """DB에 넣을 시간대 없는 KST. 시간대가 있으면 KST로 바꾼 뒤 뗀다."""
    return to_kst(value).replace(tzinfo=None)
