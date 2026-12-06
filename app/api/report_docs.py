"""보고서 관리 라우터(incidents·rca 보고서·capa·completion) 공용 Swagger 오류 응답."""

from typing import Any

from fastapi import status

from app.schemas.incident import ErrorResponse

_DESCRIPTIONS = {
    status.HTTP_400_BAD_REQUEST: "허용되지 않은 모델",
    status.HTTP_401_UNAUTHORIZED: "로그인 필요",
    status.HTTP_403_FORBIDDEN: "이 배치를 맡은 그 역할(공정 엔지니어·품질 담당자)이 아님",
    status.HTTP_404_NOT_FOUND: "사건 또는 보고서 없음",
    status.HTTP_409_CONFLICT: "지금 상태에서 할 수 없음 (이미 승인됨 등) 또는 버전 불일치",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "입력 오류 또는 필수 칸 누락 (`missing_fields`)",
}

READ = (401, 404)
WRITE = (401, 403, 404, 409, 422)


def responses(codes: tuple[int, ...]) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse, "description": _DESCRIPTIONS[code]} for code in codes}
