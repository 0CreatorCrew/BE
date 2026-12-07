"""응답 시각의 시간대 (KST). DB 불필요."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import TypeAliasType, get_args

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel

from app.core.timezone import KST, to_kst, to_naive_kst
from app.main import app
from app.schemas.base import CustomModel
from app.schemas.chat import ChatStreamEvent
from app.schemas.notification import NotificationStreamEvent
from app.schemas.rca import RcaProgressEvent

STREAM_EVENTS = (ChatStreamEvent, NotificationStreamEvent, RcaProgressEvent)


class _Child(CustomModel):
    at: datetime


class _Sample(CustomModel):
    at: datetime
    maybe: datetime | None = None
    rate: Decimal = Decimal("96.506")
    children: list[_Child] = []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(2021, 1, 22, 4, 13), "2021-01-22T04:13:00+09:00"),
        (datetime(2021, 1, 21, 19, 13, tzinfo=UTC), "2021-01-22T04:13:00+09:00"),
        # 보고서 version은 마이크로초까지 비교한다
        (datetime(2021, 1, 22, 4, 13, 0, 123456), "2021-01-22T04:13:00.123456+09:00"),
    ],
)
def test_json_datetime_has_kst_offset(value: datetime, expected: str) -> None:
    sample = _Sample(at=value, children=[_Child(at=value)])

    assert sample.model_dump(mode="json") == {
        "at": expected,
        "maybe": None,
        "rate": "96.506",
        "children": [{"at": expected}],
    }
    assert sample.model_dump()["at"] == value  # 파이썬 값은 그대로


def test_kst_conversion_round_trip() -> None:
    naive = datetime(2021, 1, 22, 4, 13)
    assert to_kst(naive).tzinfo is KST
    assert to_naive_kst(to_kst(naive).astimezone(UTC)) == naive
    assert to_naive_kst(naive) == naive


def _leaves(annotation: object) -> Iterator[type]:
    """`list[X] | None`, `type` 별칭 등을 풀어 실제 타입만 꺼낸다."""
    if isinstance(annotation, TypeAliasType):
        yield from _leaves(annotation.__value__)
    elif args := get_args(annotation):
        for arg in args:
            yield from _leaves(arg)
    elif isinstance(annotation, type):
        yield annotation


def _reachable(models: list[object]) -> set[type[BaseModel]]:
    seen: set[type[BaseModel]] = set()
    stack = [leaf for m in models for leaf in _leaves(m)]
    while stack:
        model = stack.pop()
        if not issubclass(model, BaseModel) or model in seen:
            continue
        seen.add(model)
        for field in model.model_fields.values():
            stack.extend(_leaves(field.annotation))
    return seen


def test_every_response_model_with_datetime_is_custom_model() -> None:
    """시각 필드가 있는 응답 모델이 CustomModel이 아니면 시간대 없이 나간다."""
    routes = [c.original_route for c in iter_route_contexts(app.routes)]
    responses = [r.response_model for r in routes if isinstance(r, APIRoute)]
    models = _reachable([*responses, *STREAM_EVENTS])
    with_time = {
        m for m in models if any(datetime in _leaves(f.annotation) for f in m.model_fields.values())
    }

    assert len(with_time) > 10  # 탐색이 실제로 모델을 찾았는지
    assert {m.__name__ for m in with_time if not issubclass(m, CustomModel)} == set()
