"""도메인 예외. services/agents는 이것만 raise하고 HTTP 변환은 app/api/errors.py에서."""

from typing import Literal


class AppError(Exception):
    pass


class AgentNotFoundError(AppError):
    def __init__(self, agent_id: str) -> None:
        super().__init__(f"Agent '{agent_id}' not found")
        self.agent_id = agent_id


class AgentNotReadyError(AppError):
    def __init__(self, agent_id: str) -> None:
        super().__init__(f"Agent '{agent_id}' is not loaded")
        self.agent_id = agent_id


class ModelNotAvailableError(AppError):
    def __init__(self, model: str) -> None:
        super().__init__(f"Model '{model}' is not available")
        self.model = model


class ReservedConfigKeyError(AppError):
    def __init__(self, keys: set[str]) -> None:
        super().__init__(f"agent_config contains reserved keys: {sorted(keys)}")
        self.keys = keys


class NotFoundError(AppError):
    pass


class ProductNotFoundError(NotFoundError):
    def __init__(self, product_id: int) -> None:
        super().__init__(f"Product {product_id} not found")
        self.product_id = product_id


class IncidentNotFoundError(NotFoundError):
    def __init__(self, incident_id: int) -> None:
        super().__init__(f"Incident {incident_id} not found")
        self.incident_id = incident_id


class RcaNotFoundError(NotFoundError):
    def __init__(self, incident_id: int, what: str = "RCA result") -> None:
        super().__init__(f"{what} for incident {incident_id} not found")
        self.incident_id = incident_id


class RcaConflictError(AppError):
    """지금 상태에서 RCA를 시작할 수 없음 (발생보고서 상태, 실행 중, CAPA로 잠김)."""


class CapaNotFoundError(NotFoundError):
    """없는 CAPA 조치·검토 이력 (발생보고서에 RCA나 채택 근본원인이 없는 경우 포함)."""

    def __init__(self, incident_id: int, what: str = "CAPA 검토 이력") -> None:
        super().__init__(f"찾을 수 없습니다: {what} (사건 ID {incident_id})")
        self.incident_id = incident_id


type CapaConflictCode = Literal[
    "capa_invalid_status",
    "capa_running",
    "capa_nothing_to_write",
    "capa_actions_pending",
    "capa_not_waiting",
    "capa_stale_revision",
    "capa_flow_mismatch",
    "capa_not_approved",
    "capa_finalized",
]


class CapaConflictError(AppError):
    """지금 상태에서 CAPA 요청을 처리할 수 없음. 화면은 문구가 아니라 `code`로 원인을 구별한다.

    `capa_invalid_status`(사건 상태), `capa_running`(작성 중), `capa_nothing_to_write`(할 일 없음),
    `capa_actions_pending`(조치 미완료), `capa_not_waiting`(검토 대기 아님),
    `capa_stale_revision`(다른 버전·이미 결정), `capa_flow_mismatch`(흐름과 이력이 어긋남),
    `capa_not_approved`(앞 단계 미승인), `capa_finalized`(CAPA 보고서가 이미 있음).
    """

    def __init__(self, message: str, *, code: CapaConflictCode) -> None:
        super().__init__(message)
        self.code = code


class CapaInputError(AppError):
    """CAPA 요청 입력이 부족하거나 맞지 않음 (없는 담당자, 없는 원인·조치 등)."""


class ChatThreadNotFoundError(NotFoundError):
    """없는 대화이거나 다른 사용자의 대화 (존재 여부를 드러내지 않는다)."""

    def __init__(self, thread_id: object) -> None:
        super().__init__(f"Chat thread {thread_id} not found")
        self.thread_id = str(thread_id)


class ChatThreadBusyError(AppError):
    """같은 대화에서 앞 질문의 답을 아직 만드는 중 (한 대화에 질문은 하나씩)."""

    def __init__(self, thread_id: str) -> None:
        super().__init__(f"Chat thread {thread_id} is still answering the previous message")
        self.thread_id = thread_id


class NotificationNotFoundError(NotFoundError):
    """없는 알림이거나 다른 수신자의 알림 (존재 여부를 드러내지 않는다)."""

    def __init__(self, notification_id: int) -> None:
        super().__init__(f"Notification {notification_id} not found")
        self.notification_id = notification_id


class NotificationInputError(AppError):
    """알림을 만들 수 없는 입력 (없는 배치 공정, 없는 수신자)."""


class RcaInputError(AppError):
    """RCA 시작 입력이 부족함 (조사자를 정할 수 없음 등)."""


class DatabaseNotConfiguredError(AppError):
    def __init__(self) -> None:
        super().__init__("Database is not configured (POSTGRES_* settings are missing)")


class VectorStoreNotConfiguredError(AppError):
    def __init__(self) -> None:
        super().__init__("Vector store is not configured (QDRANT_* settings are missing)")


class VectorStoreUnavailableError(AppError):
    """Qdrant 접속 실패·타임아웃. 내부 메시지(호스트 등)는 노출하지 않는다."""

    def __init__(self) -> None:
        super().__init__("Vector store unavailable")


class StatsInputError(AppError):
    """통계 분석 입력이 조건에 맞지 않음 (없는 변수, 분석 불가능한 표본 등).

    `code`는 에이전트 툴 오류를 구별하는 짧은 이름 (툴 결과에 `[code]`로 붙는다).
    """

    def __init__(self, message: str, *, code: str = "invalid_input") -> None:
        super().__init__(message)
        self.code = code


class ContextLookupError(AppError):
    """에이전트 조회 툴 입력이 분석 컨텍스트와 맞지 않음 (표에 없는 배치, 빈 조건 등).

    `code`: `batch_not_found`(DB에 없는 배치), `batch_out_of_scope`(있지만 표 범위 밖),
    `invalid_input`(그 밖의 인자 오류).
    """

    def __init__(self, message: str, *, code: str = "invalid_input") -> None:
        super().__init__(message)
        self.code = code


class BatchDataNotFoundError(NotFoundError):
    """배치 번호 컨텍스트를 만들 배치가 하나도 없음 (빈 DB 등)."""

    def __init__(self) -> None:
        super().__init__("No batch data to analyze")


class AuthenticationError(AppError):
    """로그인이 필요하거나 자격 증명이 올바르지 않다."""


class PermissionDeniedError(AppError):
    """로그인은 했지만 이 일을 할 권한이 없다 (역할이 다르거나 이 배치의 담당자가 아님)."""


class ReportNotFoundError(NotFoundError):
    """보고서가 아직 없다 (발생보고서는 있지만 RCA·CAPA·완료보고서가 만들어지기 전 등)."""

    def __init__(self, incident_id: int, report: str) -> None:
        super().__init__(f"{report} for incident {incident_id} not found")
        self.incident_id = incident_id
        self.report = report


class ReportConflictError(AppError):
    """지금 상태에서 할 수 없는 저장·승인 (상태가 다름, 이미 승인됨, 다른 사람이 먼저 저장함)."""


class ReportIncompleteError(AppError):
    """승인에 필요한 칸이 비어 있다. `missing_fields`는 응답 본문에도 담긴다."""

    def __init__(self, missing_fields: list[str]) -> None:
        super().__init__(f"Required fields are missing: {', '.join(missing_fields)}")
        self.missing_fields = missing_fields


class ReportInputError(AppError):
    """저장할 수 없는 입력 (잠긴 칸, 없는 사람·조치 ID, 허용되지 않는 값)."""
