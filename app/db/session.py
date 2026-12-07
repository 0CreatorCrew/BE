from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.exceptions import DatabaseNotConfiguredError
from app.core.timezone import KST_NAME

CONNECT_TIMEOUT_SECONDS = 5


class Database:
    """engine / sessionmaker 홀더. lifespan에서 connect / disconnect 한다."""

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._sessionmaker: async_sessionmaker[AsyncSession] | None = None

    @property
    def configured(self) -> bool:
        return self._sessionmaker is not None

    def connect(self, url: URL | str) -> None:
        # create_async_engine은 실제 접속을 하지 않으므로 DB가 꺼져 있어도 기동은 된다.
        self._engine = create_async_engine(
            url,
            pool_pre_ping=True,
            connect_args={
                # 호스트에 닿지 않을 때 /health 등이 무한 대기하지 않도록
                "connect_timeout": CONNECT_TIMEOUT_SECONDS,
                # CURRENT_TIMESTAMP 등 DB가 찍는 시각도 공장 기록과 같은 KST로 저장한다
                "options": f"-c timezone={KST_NAME}",
            },
        )
        self._sessionmaker = async_sessionmaker(self._engine, expire_on_commit=False)

    async def disconnect(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
        self._engine = None
        self._sessionmaker = None

    async def session(self) -> AsyncIterator[AsyncSession]:
        """요청 단위 트랜잭션. 정상 종료 시 commit, 예외 시 rollback."""
        async with self.transaction() as session:
            yield session

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """짧은 트랜잭션 하나. 요청 밖(백그라운드 실행)에서 단계마다 커밋해야 할 때 쓴다."""
        if self._sessionmaker is None:
            raise DatabaseNotConfiguredError()
        async with self._sessionmaker.begin() as session:
            yield session


database = Database()
