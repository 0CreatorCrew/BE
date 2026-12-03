"""도메인 예외. services/agents는 이것만 raise하고 HTTP 변환은 app/api/errors.py에서."""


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
    """통계 분석 입력이 조건에 맞지 않음 (없는 변수, 분석 불가능한 표본 등)."""


class ContextLookupError(AppError):
    """에이전트 조회 툴 입력이 분석 컨텍스트와 맞지 않음 (표에 없는 배치, 빈 조건 등)."""
