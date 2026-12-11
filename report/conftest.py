"""tests/의 공용 fixture를 그대로 쓴다."""

from tests.conftest import anyio_backend, client, fake_registry  # noqa: F401
from tests.db.conftest import database, postgres_url  # noqa: F401
