from typing import Literal

from pydantic import BaseModel, Field

type DatabaseStatus = Literal["ok", "unavailable", "not_configured"]


class HealthResponse(BaseModel):
    status: Literal["ok"] = Field(description="프로세스 생존 여부. DB 상태와 무관하게 ok")
    app_name: str
    env: str
    version: str
    database: DatabaseStatus
