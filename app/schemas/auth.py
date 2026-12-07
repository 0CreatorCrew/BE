from pydantic import BaseModel, ConfigDict, Field, SecretStr


class LoginRequest(BaseModel):
    login_id: str = Field(min_length=1, max_length=100)
    password: SecretStr = Field(min_length=1)


class LoginStatus(BaseModel):
    authenticated: bool


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    person_id: int
    login_id: str
    person_name: str | None
    role: str | None
    department: str | None = Field(default=None, description="부서. 모르면 null")
