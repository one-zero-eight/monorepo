__all__ = ["SQLAlchemyStorage"]

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class SQLAlchemyStorage:
    def __init__(self, url: str) -> None:
        self.engine = create_async_engine(url)
        self.sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False)

    async def close_connection(self) -> None:
        await self.engine.dispose()
