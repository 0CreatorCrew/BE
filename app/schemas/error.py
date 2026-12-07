"""오류 응답 본문. 모든 API가 같은 모양을 쓴다 (`app/api/errors.py`)."""

from pydantic import BaseModel, Field


class FieldError(BaseModel):
    """입력 검증에 걸린 칸 하나. 입력값 자체는 담지 않는다 (비밀번호 등)."""

    loc: list[str | int] = Field(description="위치 (예: ['body', 'message'], ['query', 'limit'])")
    type: str = Field(description="오류 종류 (예: missing)")
    msg: str = Field(description="개발자용 설명 (영어)")


class ErrorResponse(BaseModel):
    """`detail`은 항상 화면에 보여 줄 수 있는 한국어 문장이다. 나머지는 해당할 때만 붙는다."""

    detail: str
    code: str | None = Field(
        default=None, description="같은 상태 코드의 원인을 구별하는 이름 (예: rca_running)"
    )
    errors: list[FieldError] | None = Field(
        default=None, description="입력 검증 실패(422)에서 문제가 된 칸"
    )
    missing_fields: list[str] | None = Field(
        default=None, description="승인에 필요한데 비어 있는 보고서 칸 (422)"
    )
