"""응답 DTO 공용 base model."""

from datetime import datetime

from pydantic import BaseModel, SerializerFunctionWrapHandler, field_serializer

from app.core.timezone import to_kst


class CustomModel(BaseModel):
    """시각 필드가 있는 응답 모델의 base. JSON 시각은 항상 KST 오프셋(`+09:00`)을 붙인다.

    마이크로초를 버리지 않는다. 보고서 `version`은 클라이언트가 그대로 돌려보내 비교하는 값이다.
    """

    @field_serializer("*", mode="wrap", when_used="json", check_fields=False)
    def _serialize_datetime(self, value: object, handler: SerializerFunctionWrapHandler):
        if isinstance(value, datetime):
            return to_kst(value).isoformat()
        return handler(value)
