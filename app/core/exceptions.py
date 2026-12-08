"""도메인 예외. services/agents는 이것만 raise하고 HTTP 변환은 app/api/errors.py에서.

메시지는 오류 응답의 `detail`로 화면에 나가므로 한국어로 쓴다.
"""

from collections.abc import Iterable
from typing import Literal


class AppError(Exception):
    pass


class AgentNotFoundError(AppError):
    def __init__(self, agent_id: str) -> None:
        super().__init__(f"에이전트를 찾을 수 없습니다: {agent_id}")
        self.agent_id = agent_id


class AgentNotReadyError(AppError):
    def __init__(self, agent_id: str) -> None:
        super().__init__(f"에이전트가 아직 준비되지 않았습니다: {agent_id}")
        self.agent_id = agent_id


class ModelNotAvailableError(AppError):
    def __init__(self, model: str) -> None:
        super().__init__(f"사용할 수 없는 모델입니다: {model}")
        self.model = model


class ReservedConfigKeyError(AppError):
    def __init__(self, keys: set[str]) -> None:
        super().__init__(f"agent_config에 쓸 수 없는 키가 있습니다: {', '.join(sorted(keys))}")
        self.keys = keys


class NotFoundError(AppError):
    pass


class ProductNotFoundError(NotFoundError):
    def __init__(self, product_id: int) -> None:
        super().__init__(f"제품을 찾을 수 없습니다 (제품 ID {product_id})")
        self.product_id = product_id


class ProductCodeNotFoundError(NotFoundError):
    def __init__(self, product_code: str) -> None:
        super().__init__(f"제품을 찾을 수 없습니다 (제품 코드 {product_code})")
        self.product_code = product_code


class BatchNotFoundError(NotFoundError):
    def __init__(self, batch_no: str) -> None:
        super().__init__(f"배치를 찾을 수 없습니다 (배치 번호 {batch_no})")
        self.batch_no = batch_no


class IncidentNotFoundError(NotFoundError):
    def __init__(self, incident_id: int) -> None:
        super().__init__(f"사건을 찾을 수 없습니다 (사건 ID {incident_id})")
        self.incident_id = incident_id


class RcaNotFoundError(NotFoundError):
    def __init__(self, incident_id: int, what: str = "RCA 결과") -> None:
        super().__init__(f"찾을 수 없습니다: {what} (사건 ID {incident_id})")
        self.incident_id = incident_id


class RcaConflictError(AppError):
    """지금 상태에서 RCA를 시작할 수 없음. 화면은 문구가 아니라 `code`로 원인을 구별한다.

    `code`: `rca_running`(실행 중), `rca_locked`(CAPA로 잠김),
    `rca_invalid_status`(발생보고서 상태가 아님).
    """

    def __init__(
        self, message: str, *, code: Literal["rca_running", "rca_locked", "rca_invalid_status"]
    ) -> None:
        super().__init__(message)
        self.code = code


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
    "capa_report_pending",
    "capa_not_approved",
    "capa_finalized",
]


class CapaConflictError(AppError):
    """지금 상태에서 CAPA 요청을 처리할 수 없음. 화면은 문구가 아니라 `code`로 원인을 구별한다.

    `capa_invalid_status`(사건 상태), `capa_running`(작성 중), `capa_nothing_to_write`(할 일 없음),
    `capa_actions_pending`(끝나지 않은 조치가 있음), `capa_report_pending`(CAPA 보고서 승인 전이라
    완료보고서를 승인할 수 없음), `capa_not_approved`(앞 단계 미승인),
    `capa_finalized`(CAPA 보고서가 이미 있음).
    """

    def __init__(self, message: str, *, code: CapaConflictCode) -> None:
        super().__init__(message)
        self.code = code


class CapaInputError(AppError):
    """CAPA 요청 입력이 부족하거나 맞지 않음 (없는 담당자, 없는 원인·조치 등)."""


class ChatThreadNotFoundError(NotFoundError):
    """없는 대화이거나 다른 사용자의 대화 (존재 여부를 드러내지 않는다)."""

    def __init__(self, thread_id: object) -> None:
        super().__init__(f"대화를 찾을 수 없습니다: {thread_id}")
        self.thread_id = str(thread_id)


class ChatThreadBusyError(AppError):
    """같은 대화에서 앞 질문의 답을 아직 만드는 중 (한 대화에 질문은 하나씩)."""

    def __init__(self, thread_id: str) -> None:
        super().__init__("앞 질문에 답하는 중입니다. 답이 끝난 뒤 다시 질문해 주세요.")
        self.thread_id = thread_id


class NotificationNotFoundError(NotFoundError):
    """없는 알림이거나 다른 수신자의 알림 (존재 여부를 드러내지 않는다)."""

    def __init__(self, notification_id: int) -> None:
        super().__init__(f"알림을 찾을 수 없습니다 (알림 ID {notification_id})")
        self.notification_id = notification_id


class NotificationInputError(AppError):
    """알림을 만들 수 없는 입력 (없는 배치 공정, 없는 수신자)."""


class CampaignInputError(AppError):
    """과거 이력 조회 기간이 잘못됨 (시작일이 종료일보다 늦음)."""


class DemoBatchNotFoundError(NotFoundError):
    """시연 API로 다룰 수 없는 배치."""

    def __init__(self, batch_no: str, allowed: Iterable[str]) -> None:
        super().__init__(f"시연 배치가 아닙니다: {batch_no} (가능: {', '.join(allowed)})")


class DemoConflictError(AppError):
    """지금 할 수 없는 시연 요청 (이미 적재·수행됨, 앞 배치·앞 단계가 없음)."""


class RcaInputError(AppError):
    """RCA 시작 입력이 부족함 (조사자를 정할 수 없음 등)."""


class DatabaseNotConfiguredError(AppError):
    def __init__(self) -> None:
        super().__init__("데이터베이스가 설정되지 않았습니다 (POSTGRES_* 설정 없음)")


class VectorStoreNotConfiguredError(AppError):
    def __init__(self) -> None:
        super().__init__("문서 검색이 설정되지 않았습니다 (QDRANT_* 설정 없음)")


class VectorStoreUnavailableError(AppError):
    """Qdrant 접속 실패·타임아웃. 내부 메시지(호스트 등)는 노출하지 않는다."""

    def __init__(self) -> None:
        super().__init__("문서 검색에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.")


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
        super().__init__("분석할 배치 데이터가 없습니다.")


class AuthenticationError(AppError):
    """로그인이 필요하거나 자격 증명이 올바르지 않다."""


class PermissionDeniedError(AppError):
    """로그인은 했지만 이 일을 할 권한이 없다 (역할이 다르거나 이 배치의 담당자가 아님)."""


class ReportNotFoundError(NotFoundError):
    """보고서가 아직 없다 (발생보고서는 있지만 RCA·CAPA·완료보고서가 만들어지기 전 등)."""

    def __init__(self, incident_id: int, report: str) -> None:
        super().__init__(f"찾을 수 없습니다: {report} (사건 ID {incident_id})")
        self.incident_id = incident_id
        self.report = report


class ReportConflictError(AppError):
    """지금 상태에서 할 수 없는 저장·승인 (상태가 다름, 이미 승인됨)."""


class ReportIncompleteError(AppError):
    """승인에 필요한 칸이 비어 있다. `missing_fields`는 응답 본문에도 담긴다."""

    def __init__(self, missing_fields: list[str]) -> None:
        super().__init__(f"필수 칸이 비어 있습니다: {', '.join(missing_fields)}")
        self.missing_fields = missing_fields


class ReportInputError(AppError):
    """저장할 수 없는 입력 (잠긴 칸, 없는 사람·조치 ID, 허용되지 않는 값)."""
